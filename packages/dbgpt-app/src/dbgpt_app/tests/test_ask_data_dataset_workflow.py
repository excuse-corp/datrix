import pytest
import asyncio
import csv
import json
from types import SimpleNamespace

from dbgpt_app.openapi.api_v1 import react_session_state as rss
from dbgpt_app.openapi.api_v1.agentic_data_api import (
    _should_directly_finalize_ask_data,
)
from dbgpt_app.openapi.api_v1.react_finalization import (
    build_react_final_answer_request,
)
from dbgpt_app.openapi.api_v1.tools.ask_data import (
    DIRECT_FINALIZE_MAX_ROWS,
    SAMPLE_ROWS_FOR_AGENT,
    SAMPLE_ROWS_FOR_FINALIZATION,
    SAMPLE_ROWS_FOR_FINALIZATION_WITH_CODE,
    _build_main_agent_result,
    _materialize_ask_data_datasets,
    _prepare_agent_observation_evidence,
    compute_deterministic_ask_data_summary,
    evidence_needs_code_analysis,
)
from dbgpt_app.openapi.api_v1.tools.code_interpreter import make_code_interpreter


def _sample_rows(count: int):
    rows = []
    for i in range(count):
        rows.append(
            {
                "project_name": f"项目{i + 1}",
                "project_phase": "验收阶段" if i % 2 == 0 else "申报阶段",
                "project_contract_amount": f"{(i + 1) * 100}.00",
                "contract_paid_amount": None if i == 0 else f"{(i + 1) * 50}.00",
                "project_manager": "吉群" if i % 3 == 0 else "古勇",
            }
        )
    return rows


def _make_evidence(
    *,
    row_count: int = 20,
    truncated: bool = False,
    sql: str = "SELECT project_name, project_phase, project_contract_amount, contract_paid_amount, project_manager FROM vw_projects",
    columns=None,
):
    rows = _sample_rows(row_count)
    payload = {
        "status": "succeeded",
        "query_id": "qry_test_12345678",
        "call_id": "call_test_1",
        "answer": "重复的口径摘要",
        "results": [
            {
                "task_id": "task-1",
                "scene_id": "scene_projects",
                "snapshot_id": "snap_1",
                "status": "succeeded",
                "sql": sql,
                "row_count": row_count,
                "truncated": truncated,
                "sql_explanation": {"summary": "数据来自信息化项目数据查询。"},
                "columns": columns
                or [
                    {"key": "project_name", "type": "dimension", "label": "项目名称"},
                    {"key": "project_phase", "type": "dimension", "label": "项目阶段"},
                    {"key": "project_contract_amount", "type": "metric", "label": "合同金额"},
                    {"key": "contract_paid_amount", "type": "metric", "label": "已付金额"},
                    {"key": "project_manager", "type": "dimension", "label": "负责人"},
                ],
                "field_lineage": [{"result_keys": ["project_name"], "source": "vw_projects"}],
                "rows": rows,
            }
        ],
        "errors": [],
        "warnings": [],
    }
    return _build_main_agent_result(payload, "信息技术中心的项目情况")


def test_direct_finalize_threshold_and_truncation_rules():
    action_out = SimpleNamespace(action="ask_data_query", is_exe_success=True)

    small = _make_evidence(row_count=DIRECT_FINALIZE_MAX_ROWS)
    assert not evidence_needs_code_analysis(small)
    assert _should_directly_finalize_ask_data(
        action_out,
        requested_call_id="call_1",
        evidence=small,
        cancelled=False,
        has_open_tasks=False,
        has_active_skill=False,
        has_pending_query=False,
    )

    large = _make_evidence(row_count=DIRECT_FINALIZE_MAX_ROWS + 1)
    assert evidence_needs_code_analysis(large)
    assert not _should_directly_finalize_ask_data(
        action_out,
        requested_call_id="call_1",
        evidence=large,
        cancelled=False,
        has_open_tasks=False,
        has_active_skill=False,
        has_pending_query=False,
    )

    aggregated = _make_evidence(
        row_count=15,
        sql="SELECT project_phase, COUNT(*) AS cnt, SUM(project_contract_amount) AS amt FROM vw_projects GROUP BY project_phase",
    )
    assert aggregated["scenes"][0]["is_aggregated"] is True
    assert not evidence_needs_code_analysis(aggregated)
    assert _should_directly_finalize_ask_data(
        action_out,
        requested_call_id="call_1",
        evidence=aggregated,
        cancelled=False,
        has_open_tasks=False,
        has_active_skill=False,
        has_pending_query=False,
    )

    truncated_small = _make_evidence(row_count=5, truncated=True)
    assert evidence_needs_code_analysis(truncated_small)
    assert not _should_directly_finalize_ask_data(
        action_out,
        requested_call_id="call_1",
        evidence=truncated_small,
        cancelled=False,
        has_open_tasks=False,
        has_active_skill=False,
        has_pending_query=False,
    )


def test_materialize_csv_and_code_interpreter_preloaded_vars(tmp_path, monkeypatch):
    import dbgpt.configs.model_config as model_config

    monkeypatch.setattr(model_config, "PILOT_PATH", str(tmp_path))

    evidence = _make_evidence(row_count=25)
    datasets = _materialize_ask_data_datasets(evidence, "conv-phase1-test")
    assert len(datasets) == 1
    ds = datasets[0]
    csv_path = ds["file_path"]
    assert ds["row_count"] == 25
    assert ds["truncated"] is False

    # Verify UTF-8-SIG CSV content
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = list(csv.DictReader(handle))
    assert len(reader) == 25
    assert reader[0]["project_name"] == "项目1"

    # Verify agent observation view samples rows and instructs code_interpreter
    obs_view = _prepare_agent_observation_evidence(evidence)
    assert obs_view["requires_code_analysis"] is True
    assert len(obs_view["scenes"][0]["rows"]) == SAMPLE_ROWS_FOR_AGENT
    assert obs_view["scenes"][0]["rows_omitted"] == 25 - SAMPLE_ROWS_FOR_AGENT
    assert obs_view["scenes"][0]["sample_only"] is True
    assert "code_interpreter" in obs_view["next_action"]
    # Original evidence keeps all 25 rows
    assert len(evidence["scenes"][0]["rows"]) == 25

    # Verify code_interpreter receives ASK_DATA_FILES & LATEST_ASK_DATA_FILE and allows >2000 stdout
    ci_tool = make_code_interpreter(
        {"conv_id": "conv-phase1-test", "ask_data_datasets": datasets}
    )
    code = (
        "df = pd.read_csv(LATEST_ASK_DATA_FILE)\n"
        "print('ROWS:', len(df), 'SUM:', int(df['project_contract_amount'].sum()))\n"
        "print('PAD:' + 'x' * 3500)\n"
    )
    raw_res = asyncio.run(ci_tool(code))
    chunks = json.loads(raw_res)["chunks"]
    text_out = next(c["content"] for c in chunks if c["output_type"] == "text")
    assert "ROWS: 25 SUM: 32500" in text_out
    assert "Output truncated" not in text_out


def test_session_state_persists_and_renders_ask_data_datasets(tmp_path, monkeypatch):
    import dbgpt.configs.model_config as model_config

    monkeypatch.setattr(model_config, "PILOT_PATH", str(tmp_path))

    evidence = _make_evidence(row_count=15)
    datasets = _materialize_ask_data_datasets(evidence, "conv-session-ds")

    state = rss._default_state("conv-session-ds")
    rss.update_react_session_after_turn(
        state,
        {"turn_id": "t1", "ask_data_datasets": datasets},
        history_steps=[],
        final_content="已分析 15 个项目。",
        status="completed",
    )

    existing = rss.get_existing_ask_data_datasets(state)
    assert len(existing) == 1
    assert existing[0]["file_path"] == datasets[0]["file_path"]

    fake_ctx = SimpleNamespace(
        recent_history_text="",
        summary="",
        as_react_context=lambda: "",
    )
    rendered = rss.render_react_session_context(state, fake_ctx)
    assert "### Available AskData Datasets" in rendered
    assert datasets[0]["file_path"] in rendered
    assert "rows=15" in rendered
    assert "truncated=False" in rendered


def test_deterministic_fallback_summary_exact_and_skips_truncated():
    evidence = _make_evidence(row_count=12, truncated=False)
    stats = compute_deterministic_ask_data_summary([evidence])
    assert len(stats) == 1
    s0 = stats[0]
    assert s0["row_count"] == 12
    # 100 + 200 + ... + 1200 = 7800
    assert s0["numeric_columns"]["project_contract_amount"]["sum"] == "7800"
    # Row 0 contract_paid_amount is None; rows 1..11 are 100, 150, ..., 600 => sum = 3850, non_null = 11, null = 1
    paid = s0["numeric_columns"]["contract_paid_amount"]
    assert paid["non_null_count"] == 11
    assert paid["null_count"] == 1
    assert paid["sum"] == "3850"
    assert s0["categorical_columns"]["project_phase"]["distinct_count"] == 2

    truncated = _make_evidence(row_count=20, truncated=True)
    assert compute_deterministic_ask_data_summary([truncated]) == []


def test_finalization_keeps_xhigh_samples_large_rows_and_keeps_code_evidence():
    evidence = _make_evidence(row_count=57, truncated=False)
    fallback_stats = compute_deterministic_ask_data_summary([evidence])
    request = build_react_final_answer_request(
        model="Qwen3.8-flash-next-fp8",
        user_request="信息技术中心的项目情况",
        answer_draft="初步结论",
        history_steps=[
            {
                "action": "ask_data_stage",
                "status": "done",
                "outputs": [{"output_type": "text", "content": "stage noise"}],
            },
            {
                "action": "code_interpreter",
                "title": "code_interpreter",
                "status": "done",
                "outputs": [
                    {"output_type": "code", "content": "print(1)"},
                    {"output_type": "text", "content": "合同总额：165300元"},
                ],
            },
        ],
        ask_data_evidence=[evidence],
        fallback_computed_stats=fallback_stats,
    )

    assert request.reasoning_effort == "xhigh"
    assert request.max_new_tokens == 20000
    payload = json.loads(request.messages[-1].content)
    scene = payload["ask_data_results"][0]["scenes"][0]
    assert len(scene["rows"]) == SAMPLE_ROWS_FOR_FINALIZATION_WITH_CODE
    assert scene["rows_omitted"] == 57 - SAMPLE_ROWS_FOR_FINALIZATION_WITH_CODE
    assert scene["sample_only"] is True
    assert "field_lineage" not in scene
    assert "answer" not in payload["ask_data_results"][0]
    assert payload["completed_tool_evidence"] == [
        {
            "step": "code_interpreter",
            "outputs": [{"type": "text", "content": "合同总额：165300元"}],
        }
    ]
    assert payload["computed_summary_stats"] == fallback_stats
    assert "do NOT re-sum" in request.messages[0].content

    # Retry effort override works
    retry_req = build_react_final_answer_request(
        model="Qwen3.8-flash-next-fp8",
        user_request="信息技术中心的项目情况",
        answer_draft=None,
        history_steps=[],
        ask_data_evidence=[evidence],
        reasoning_effort="medium",
    )
    assert retry_req.reasoning_effort == "medium"


def test_csv_preview_endpoint_paginates_and_enforces_sandbox(tmp_path, monkeypatch):
    import dbgpt.configs.model_config as model_config
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from dbgpt_app.openapi.api_v1.agentic_data_api import (
        _read_csv_preview_page,
        router as agentic_router,
    )

    monkeypatch.setattr(model_config, "PILOT_PATH", str(tmp_path))
    monkeypatch.setattr(model_config, "ROOT_PATH", str(tmp_path))

    evidence = _make_evidence(row_count=57)
    datasets = _materialize_ask_data_datasets(evidence, "conv-preview-1")
    csv_path = datasets[0]["file_path"]

    # Direct helper pagination check
    page1 = _read_csv_preview_page(csv_path, page=1, page_size=20)
    assert page1["total_rows"] == 57
    assert len(page1["rows"]) == 20
    assert page1["rows"][0]["project_name"] == "项目1"
    page3 = _read_csv_preview_page(csv_path, page=3, page_size=20)
    assert len(page3["rows"]) == 17
    assert page3["rows"][0]["project_name"] == "项目41"

    # HTTP endpoint check
    app = FastAPI()
    app.include_router(agentic_router, prefix="/api")
    client = TestClient(app)

    resp = client.get(
        "/api/v1/agent/files/preview",
        params={"file_path": csv_path, "page": 2, "page_size": 25},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_rows"] == 57
    assert body["page"] == 2
    assert len(body["rows"]) == 25
    assert body["rows"][0]["project_name"] == "项目26"
    assert "project_contract_amount" in body["columns"]

    # Reject outside pilot/tmp
    outside = tmp_path / "secret.csv"
    outside.write_text("a,b\n1,2\n", encoding="utf-8")
    resp_forbidden = client.get(
        "/api/v1/agent/files/preview",
        params={"file_path": str(outside)},
    )
    assert resp_forbidden.status_code == 403

    # Reject non-csv inside pilot/tmp
    txt_file = tmp_path / "tmp" / "conv-preview-1" / "notes.txt"
    txt_file.write_text("hello", encoding="utf-8")
    resp_non_csv = client.get(
        "/api/v1/agent/files/preview",
        params={"file_path": str(txt_file)},
    )
    assert resp_non_csv.status_code == 400


def test_expired_csv_cleanup_and_conversation_cleanup(tmp_path, monkeypatch):
    import os
    import time

    tmp_dir = tmp_path / "pilot" / "tmp"
    state_dir = tmp_path / "pilot" / "meta_data" / "react_agent_state"
    old_sess = tmp_dir / "conv-old"
    new_sess = tmp_dir / "conv-new"
    old_sess.mkdir(parents=True)
    new_sess.mkdir(parents=True)
    state_dir.mkdir(parents=True)

    old_csv = old_sess / "ask_data_old_1.csv"
    new_csv = new_sess / "ask_data_new_1.csv"
    old_csv.write_text("a\n1\n", encoding="utf-8")
    new_csv.write_text("a\n2\n", encoding="utf-8")
    ten_days_ago = time.time() - 10 * 86400
    os.utime(old_csv, (ten_days_ago, ten_days_ago))

    monkeypatch.setattr(
        rss,
        "resolve_root_path",
        lambda rel: str((tmp_path / rel).resolve()),
    )

    removed = rss.cleanup_expired_ask_data_datasets(max_age_days=7)
    assert removed == 1
    assert not old_csv.exists()
    assert not old_sess.exists()
    assert new_csv.exists()

    # Conversation delete cleanup removes both temp dir and state json
    state_json = state_dir / "conv-new.json"
    state_json.write_text("{}", encoding="utf-8")
    rss.cleanup_conversation_temp_files("conv-new")
    assert not new_sess.exists()
    assert not state_json.exists()


def test_chatgpt_stream_propagates_finish_reason_and_trailing_usage():
    from dbgpt.model.proxy.llms.chatgpt import OpenAILLMClient

    class FakeUsage:
        def model_dump(self):
            return {"prompt_tokens": 100, "completion_tokens": 8000, "total_tokens": 8100}

    class FakeStream:
        def __init__(self, items):
            self._items = list(items)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self._items:
                raise StopAsyncIteration
            return self._items.pop(0)

    seen_payloads = []

    class FakeCompletions:
        async def create(self, **kwargs):
            seen_payloads.append(dict(kwargs))
            if len(seen_payloads) == 1 and "stream_options" in kwargs:
                # Simulate normal stream with finish_reason="length" + trailing usage chunk
                return FakeStream(
                    [
                        SimpleNamespace(
                            choices=[
                                SimpleNamespace(
                                    delta=SimpleNamespace(reasoning_content="thinking...", content=""),
                                    finish_reason=None,
                                )
                            ],
                            usage=None,
                        ),
                        SimpleNamespace(
                            choices=[
                                SimpleNamespace(
                                    delta=SimpleNamespace(reasoning_content="", content=""),
                                    finish_reason="length",
                                )
                            ],
                            usage=None,
                        ),
                        SimpleNamespace(choices=[], usage=FakeUsage()),
                    ]
                )
            raise RuntimeError("unexpected")

    client = OpenAILLMClient(api_key="test", api_base="http://localhost:8000/v1")
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))

    async def collect():
        outputs = []
        async for out in client.generate_stream_v1(
            [{"role": "user", "content": "hi"}], {"stream": True, "model": "Qwen3.8-27B-FP8"}
        ):
            outputs.append(out)
        return outputs

    outputs = asyncio.run(collect())
    assert seen_payloads[0]["stream_options"] == {"include_usage": True}
    assert outputs[-1].finish_reason == "length"
    assert outputs[-1].usage == {
        "prompt_tokens": 100,
        "completion_tokens": 8000,
        "total_tokens": 8100,
    }


def test_unbounded_detail_sql_detection_and_explain_block_gate(monkeypatch):
    from sqlalchemy import create_engine, text as sa_text
    import pytest

    from dbgpt_app.scene.ask_data.query.compiler import CompiledQuery
    from dbgpt_app.scene.ask_data.query.executor import (
        DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD,
        QueryTimeoutError,
        QueryTooBroadError,
        SafeSceneQueryExecutor,
        _is_db_timeout_exception,
        _is_unbounded_detail_sql,
    )
    from dbgpt_app.tests.scene.ask_data.test_query import _snapshot

    assert DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD == 10_000
    assert _is_unbounded_detail_sql("SELECT * FROM vw_contracts") is True
    assert _is_unbounded_detail_sql("SELECT * FROM vw_contracts LIMIT 100") is False
    assert _is_unbounded_detail_sql("SELECT * FROM vw_contracts LIMIT 50000") is True
    assert _is_unbounded_detail_sql("SELECT TOP 50 * FROM vw_contracts") is False
    assert _is_unbounded_detail_sql(
        "SELECT department_id, COUNT(*), SUM(contract_amount) FROM vw_contracts GROUP BY department_id"
    ) is False
    assert _is_unbounded_detail_sql("SELECT COUNT(*) FROM vw_contracts") is False
    assert _is_db_timeout_exception(RuntimeError("canceling statement due to statement timeout")) is True

    # Setup in-memory SQLite table
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa_text("CREATE TABLE vw_contracts (department_id TEXT, contract_amount INTEGER)"))
        for i in range(25):
            conn.execute(sa_text("INSERT INTO vw_contracts VALUES (:d, :a)"), {"d": f"D{i % 3}", "a": i * 10})

    base_snap = _snapshot()
    snapshot = base_snap.model_copy(
        update={
            "runtime_config": {
                **base_snap.runtime_config,
                "view": "vw_contracts",
            },
            "routing_projection": {"name": "合同台账查询"},
        }
    )

    # 1) When EXPLAIN estimates > 10,000 rows on unbounded detail SQL -> blocks BEFORE executing
    executor = SafeSceneQueryExecutor()
    monkeypatch.setattr(executor, "_estimate_query_rows", lambda *_a, **_kw: 52_000)
    compiled_detail = CompiledQuery("SELECT department_id, contract_amount FROM vw_contracts", {}, [], "llm-sql-1", "h1")
    with pytest.raises(QueryTooBroadError) as exc_info:
        executor.execute(engine, compiled_detail, snapshot, enforce_row_limit=False)
    err = exc_info.value
    assert err.code == "QUERY_TOO_BROAD"
    assert err.estimated_rows == 52_000
    assert err.threshold == 10_000
    assert len(err.suggestions) == 3
    assert "合同台账查询" in err.user_message

    # 2) Aggregated SQL is NOT blocked even if estimator would return high number
    compiled_agg = CompiledQuery(
        "SELECT department_id, SUM(contract_amount) AS total FROM vw_contracts GROUP BY department_id",
        {},
        [],
        "llm-sql-1",
        "h2",
    )
    keys, rows, truncated, _dur = executor.execute(engine, compiled_agg, snapshot, enforce_row_limit=False)
    assert len(rows) == 3
    assert truncated is False

    # 3) Explicit LIMIT <= 10,000 is NOT blocked
    compiled_lim = CompiledQuery(
        "SELECT department_id, contract_amount FROM vw_contracts LIMIT 5",
        {},
        [],
        "llm-sql-1",
        "h3",
    )
    _keys, lim_rows, _trunc, _dur = executor.execute(engine, compiled_lim, snapshot, enforce_row_limit=False)
    assert len(lim_rows) == 5

    # 4) Defense 3 hard row cap when enforce_row_limit=False
    import dbgpt_app.scene.ask_data.query.executor as exec_mod
    monkeypatch.setattr(executor, "_estimate_query_rows", lambda *_a, **_kw: None)
    monkeypatch.setattr(exec_mod, "DEFAULT_SQL_HARD_ROW_LIMIT", 10)
    _keys, capped_rows, is_trunc, _dur = executor.execute(
        engine, compiled_detail, snapshot, enforce_row_limit=False
    )
    assert len(capped_rows) == 10
    assert is_trunc is True

    # 5) PG EXPLAIN JSON parser test
    class FakeConn:
        def execute(self, *_a, **_kw):
            return SimpleNamespace(fetchone=lambda: ([{"Plan": {"Plan Rows": 18500.4}}],))

    real_exec = SafeSceneQueryExecutor()
    assert real_exec._estimate_query_rows(FakeConn(), "postgresql", compiled_detail) == 18500
    assert QueryTimeoutError(timeout_seconds=15).code == "QUERY_TIMEOUT"


@pytest.mark.asyncio
async def test_ask_data_tool_formats_query_too_broad_guidance(monkeypatch):
    from dbgpt_app.openapi.api_v1.tools import ask_data as ask_data_tools
    from dbgpt_app.scene.ask_data.api import scenes
    from dbgpt_app.scene.ask_data.security import AskDataPrincipal

    events = []

    async def capture(event_type, payload):
        events.append((event_type, payload))

    plan = SimpleNamespace(action="execute", tasks=[])

    async def fake_route(*_a, **_kw):
        return plan

    async def fake_build_sqls(*_a, **_kw):
        return {}

    class FakeRunService:
        async def execute(self, **_kw):
            return object(), object()

    monkeypatch.setattr(ask_data_tools, "_route_ask_data_plan", fake_route)
    monkeypatch.setattr(ask_data_tools, "_build_scene_sqls", fake_build_sqls)
    monkeypatch.setattr(scenes, "_require_plan_scene_access", lambda *_a: None)
    monkeypatch.setattr(scenes, "get_run_service", lambda: FakeRunService())
    monkeypatch.setattr(
        scenes,
        "_query_response",
        lambda *_a: {
            "status": "failed",
            "query_id": "qry_broad_1",
            "results": [],
            "errors": [
                {
                    "code": "QUERY_TOO_BROAD",
                    "message": "本次查询预计涉及约 80,000 条明细记录，超过单次明细安全上限（10,000 行）。",
                    "estimated_rows": 80000,
                    "threshold": 10000,
                    "suggestions": ["改查汇总统计", "缩小筛选范围", "仅查看前 100 条样例"],
                }
            ],
        },
    )

    query_tool, _ = ask_data_tools.make_ask_data_tools(
        {"conv_id": "conv-broad", "turn_id": "t1"},
        capture,
        AskDataPrincipal(user_id="user-1"),
        scene_query_agent=object(),
    )
    raw = await getattr(query_tool, "_tool").async_execute(question="全校所有明细")
    body = json.loads(json.loads(raw)["chunks"][0]["content"])
    assert body["status"] == "blocked_query_too_broad"
    assert body["code"] == "QUERY_TOO_BROAD"
    assert body["estimated_rows"] == 80000
    assert body["threshold"] == 10000
    assert "禁止原样重试" in body["next_action"]
    query_done = [p for et, p in events if et == "ask_data.stage" and p.get("stage") == "query" and p.get("status") == "failed"]
    assert query_done and query_done[-1]["title"] == "查询数据量过大，已保护性阻断"


def test_payload_redundancy_cleanup_in_stage1_and_finalization(tmp_path, monkeypatch):
    import dbgpt.configs.model_config as model_config

    monkeypatch.setattr(model_config, "PILOT_PATH", str(tmp_path))

    # Build two queries on same scene: first returns 0 rows, second returns 30 rows with rich data_caliber
    caliber_full = {
        "summary": "数据来自信息化项目数据查询；只统计：dept=A；需要注意：业务规则A；业务规则B。",
        "source": "vw_projects",
        "source_label": "信息化项目数据查询",
        "filters": ["dept=A"],
        "business_rules": ["业务规则A", "业务规则B"],
    }
    ev_zero = _make_evidence(row_count=0)
    ev_zero["call_id"] = "call_0"
    ev_zero["scenes"][0]["data_caliber"] = dict(caliber_full)

    ev_full = _make_evidence(row_count=30)
    ev_full["call_id"] = "call_1"
    ev_full["scenes"][0]["data_caliber"] = {
        **caliber_full,
        "summary": "数据来自信息化项目数据查询；只统计：line_dept=B；需要注意：业务规则A；业务规则B。",
        "filters": ["line_dept=B"],
    }
    datasets = _materialize_ask_data_datasets(ev_full, "conv-dedup")
    # Session dataset metadata keeps full columns & caliber for cross-turn reuse
    assert datasets[0]["columns"]
    assert datasets[0]["data_caliber_summary"]
    # Scene-attached dataset_file is slim (no duplicate columns / caliber)
    assert "columns" not in ev_full["scenes"][0]["dataset_file"]
    assert "data_caliber_summary" not in ev_full["scenes"][0]["dataset_file"]

    # Stage 1 observation drops field_lineage, duplicate answer, business_rules, and final-only guidance
    obs = _prepare_agent_observation_evidence(ev_full)
    assert "answer" not in obs
    assert "analysis_guidance_for_final_answer" not in obs
    assert "field_lineage" not in obs["scenes"][0]
    assert "business_rules" not in obs["scenes"][0]["data_caliber"]

    # Stage 3 finalization deduplicates 0-row scene boilerplate & strips server file_path from dataset_file
    req = build_react_final_answer_request(
        model="Qwen3.8-27B-FP8",
        user_request="项目情况",
        answer_draft="初稿",
        history_steps=[
            {
                "action": "code_interpreter",
                "title": "code_interpreter",
                "status": "done",
                "outputs": [{"output_type": "text", "content": "总数: 30"}],
            }
        ],
        ask_data_evidence=[ev_zero, ev_full],
    )
    payload = json.loads(req.messages[-1].content)
    s0 = payload["ask_data_results"][0]["scenes"][0]
    s1 = payload["ask_data_results"][1]["scenes"][0]
    assert "通用业务规则见同场景结果" in s0["data_caliber"]["summary"]
    assert "business_rules" not in s0["data_caliber"]
    assert "业务规则A" in s1["data_caliber"]["summary"]
    assert "business_rules" not in s1["data_caliber"]
    assert "file_path" not in s1["dataset_file"]
    assert s1["dataset_file"]["row_count"] == 30
    assert len(s1["rows"]) == SAMPLE_ROWS_FOR_FINALIZATION_WITH_CODE
