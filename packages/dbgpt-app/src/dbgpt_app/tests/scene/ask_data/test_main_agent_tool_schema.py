import json
from types import SimpleNamespace

import pytest

from dbgpt.agent.resource.tool.pack import ToolPack
from dbgpt_app.openapi.api_v1.tools import ask_data as ask_data_tools
from dbgpt_app.openapi.api_v1.tools.ask_data import (
    _ask_data_idempotency_key,
    _route_ask_data_plan,
    make_ask_data_tools,
)
from dbgpt_app.scene.ask_data.api import scenes
from dbgpt_app.scene.ask_data.security import AskDataPrincipal
from dbgpt_app.scene.ask_data.snapshot import InMemorySnapshotService
from dbgpt_app.scene.ask_data.testsupport import build_test_snapshot


async def _noop_stream_callback(_event_type, _payload):
    return None


def test_ask_data_query_public_schema_exposes_optional_direct_reply():
    ask_data_query, _ = make_ask_data_tools(
        {},
        _noop_stream_callback,
        AskDataPrincipal(user_id="user-1"),
    )

    args = getattr(ask_data_query, "_tool").args
    assert list(args) == ["question", "reply_after_query"]
    assert args["question"].required
    assert not args["reply_after_query"].required


def test_ask_data_query_accepts_legacy_query_action_input():
    ask_data_query, _ = make_ask_data_tools(
        {},
        _noop_stream_callback,
        AskDataPrincipal(user_id="user-1"),
    )
    tool_pack = ToolPack([ask_data_query])

    parsed = tool_pack.parse_execute_args(
        resource_name="ask_data_query",
        input_str='{"query": "任博寒有哪些信息化项目"}',
    )

    assert parsed == ((), {"question": "任博寒有哪些信息化项目"})
    assert tool_pack.parse_execute_args(
        resource_name="ask_data_query",
        input_str='{"question": "项目情况", "reply_after_query": true}',
    ) == ((), {"question": "项目情况", "reply_after_query": True})


@pytest.mark.asyncio
async def test_ask_data_route_uses_llm_scene_selector(monkeypatch):
    snapshot_service = InMemorySnapshotService()
    snapshot = build_test_snapshot("contracts", "r1").model_copy(
        update={
            "routing_projection": {
                "name": "Contracts",
                "description": "Contracts analysis",
                "keywords": ["contracts"],
            }
        }
    )
    snapshot_service.save_ready(snapshot)
    snapshot_service.activate(snapshot.snapshot_id)
    monkeypatch.setattr(scenes, "_snapshot_service", snapshot_service)
    monkeypatch.setattr(scenes, "_router_agent", None)
    monkeypatch.setattr(scenes, "_authorizer", None)

    class FakeSceneQueryAgent:
        def __init__(self):
            self.calls = []

        async def select_scenes(self, snapshots, question, **kwargs):
            self.calls.append((snapshots, question, kwargs))
            return ["contracts"]

    scene_query_agent = FakeSceneQueryAgent()

    plan = await _route_ask_data_plan(
        "show contracts by department",
        principal=AskDataPrincipal(user_id="user-1"),
        scene_query_agent=scene_query_agent,
        max_scenes=10,
    )

    assert plan.action == "execute"
    assert [task.scene_id for task in plan.tasks] == ["contracts"]
    assert len(scene_query_agent.calls) == 1
    assert scene_query_agent.calls[0][1] == "show contracts by department"


@pytest.mark.asyncio
async def test_ask_data_route_rejects_when_llm_selector_is_unavailable():
    plan = await _route_ask_data_plan(
        "show contracts by department",
        principal=AskDataPrincipal(user_id="user-1"),
        scene_query_agent=None,
        max_scenes=10,
    )

    assert plan.action == "reject"
    assert plan.reason_code == "SCENE_ROUTER_UNAVAILABLE"


@pytest.mark.asyncio
async def test_rejected_scene_route_emits_failed_routing_stage(monkeypatch):
    plan = SimpleNamespace(
        action="reject",
        reason_code="SCENE_ROUTER_UNAVAILABLE",
        message="Scene router failed: 场景路由 Agent 暂时不可用。",
        tasks=[],
    )
    events = []

    async def stream_callback(event_type, payload):
        events.append((event_type, payload))

    async def fake_route(*_args, **_kwargs):
        return plan

    async def fake_build_scene_sqls(*_args, **_kwargs):
        return {}

    class FakeRunService:
        async def execute(self, **_kwargs):
            return object(), object()

    monkeypatch.setattr(ask_data_tools, "_route_ask_data_plan", fake_route)
    monkeypatch.setattr(ask_data_tools, "_build_scene_sqls", fake_build_scene_sqls)
    monkeypatch.setattr(scenes, "_require_plan_scene_access", lambda *_args: None)
    monkeypatch.setattr(scenes, "get_run_service", lambda: FakeRunService())
    monkeypatch.setattr(
        scenes,
        "_query_response",
        lambda *_args: {
            "status": "failed",
            "errors": [{"code": plan.reason_code, "message": plan.message}],
        },
    )

    query_tool, _ = make_ask_data_tools(
        {},
        stream_callback,
        AskDataPrincipal(user_id="user-1"),
        scene_query_agent=object(),
    )
    await getattr(query_tool, "_tool").async_execute(
        question="任博寒项目情况"
    )

    routing_events = [
        payload
        for event_type, payload in events
        if event_type == "ask_data.stage" and payload["stage"] == "routing"
    ]
    assert [event["status"] for event in routing_events] == ["running", "failed"]
    assert routing_events[-1]["error"]["code"] == "SCENE_ROUTER_UNAVAILABLE"
    assert routing_events[-1]["detail"] == plan.message


@pytest.mark.asyncio
async def test_build_scene_sqls_emits_a_failed_terminal_for_the_started_node(monkeypatch):
    snapshot_service = InMemorySnapshotService()
    snapshot = build_test_snapshot("contracts", "r1")
    snapshot_service.save_ready(snapshot)
    snapshot_service.activate(snapshot.snapshot_id)
    monkeypatch.setattr(scenes, "_snapshot_service", snapshot_service)

    class FakeSceneQueryAgent:
        async def build_sql(self, *_args, **_kwargs):
            raise ValueError("SQL generation failed")

    events = []

    async def stream_callback(event_type, payload):
        events.append((event_type, payload))

    plan = SimpleNamespace(
        action="execute",
        tasks=[
            SimpleNamespace(
                task_id="task-contracts",
                scene_id="contracts",
                question="show contracts",
            )
        ],
    )

    with pytest.raises(ValueError, match="SQL generation failed"):
        await ask_data_tools._build_scene_sqls(
            plan,
            FakeSceneQueryAgent(),
            stream_callback=stream_callback,
            call_id="call-test",
        )

    stage_events = [payload for event_type, payload in events if event_type == "ask_data.stage"]
    assert [event["status"] for event in stage_events] == ["running", "failed"]
    assert stage_events[0]["node_id"] == stage_events[1]["node_id"]
    assert stage_events[1]["stage"] == "sql_gen"
    assert stage_events[1]["error"]["message"] == "SQL generation failed"
    assert isinstance(stage_events[1]["duration_ms"], int)


@pytest.mark.asyncio
async def test_ask_data_query_reuses_success_in_same_turn_before_sql(monkeypatch):
    calls = {"route": 0, "build_sql": 0, "execute": 0}
    events = []
    plan = SimpleNamespace(
        action="execute",
        tasks=[SimpleNamespace(task_id="task-projects", scene_id="projects")],
    )

    async def stream_callback(event_type, payload):
        events.append((event_type, payload))

    async def fake_route(*_args, **_kwargs):
        calls["route"] += 1
        return plan

    async def fake_build_sqls(*_args, **_kwargs):
        calls["build_sql"] += 1
        return {"task-projects": "SELECT project_name FROM projects"}

    class FakeRunService:
        async def execute(self, **kwargs):
            calls["execute"] += 1
            calls["idempotency_key"] = kwargs["idempotency_key"]
            task_callback = kwargs.get("on_task_event")
            if task_callback:
                await task_callback(
                    {
                        "task_id": "task-projects",
                        "scene_id": "projects",
                        "status": "running",
                        "started_at": "2026-10-21T08:30:00Z",
                        "ended_at": None,
                        "duration_ms": None,
                    }
                )
                await task_callback(
                    {
                        "task_id": "task-projects",
                        "scene_id": "projects",
                        "status": "done",
                        "started_at": "2026-10-21T08:30:00Z",
                        "ended_at": "2026-10-21T08:30:00.042Z",
                        "duration_ms": 42,
                        "result": {"row_count": 1, "truncated": False},
                    }
                )
            return object(), SimpleNamespace(
                results=[
                    {
                        "task_id": "task-projects",
                        "scene_id": "projects",
                        "row_count": 1,
                        "duration_ms": 42,
                    }
                ],
                errors=[],
            )

    monkeypatch.setattr(ask_data_tools, "_route_ask_data_plan", fake_route)
    monkeypatch.setattr(ask_data_tools, "_build_scene_sqls", fake_build_sqls)
    monkeypatch.setattr(
        ask_data_tools,
        "_active_ontology_analysis_context",
        lambda *_args, **_kwargs: "",
    )
    monkeypatch.setattr(scenes, "_require_plan_scene_access", lambda *_args: None)
    monkeypatch.setattr(scenes, "get_run_service", lambda: FakeRunService())
    monkeypatch.setattr(
        scenes,
        "_query_response",
        lambda *_args: {
            "status": "succeeded",
            "query_id": "qry_projects",
            "answer": "查询完成",
            "results": [
                {
                    "task_id": "task-projects",
                    "scene_id": "projects",
                    "status": "succeeded",
                    "row_count": 1,
                    "duration_ms": 42,
                    "columns": [{"key": "project_name"}],
                    "rows": [{"project_name": "项目A"}],
                    "sql_explanation": {
                        "summary": "按项目名称返回明细行。",
                        "source": "vw_projects",
                    },
                }
            ],
            "errors": [],
        },
    )

    react_state = {"conv_id": "conv-1", "turn_id": "turn-1"}
    query_tool, _ = make_ask_data_tools(
        react_state,
        stream_callback,
        AskDataPrincipal(user_id="user-1"),
        scene_query_agent=object(),
    )
    tool = getattr(query_tool, "_tool")

    first = await tool.async_execute(question=" 人工智能部门   有哪些项目 ")
    second = await tool.async_execute(question="人工智能部门 有哪些项目")

    first_payload = json.loads(json.loads(first)["chunks"][0]["content"])
    second_payload = json.loads(json.loads(second)["chunks"][0]["content"])
    assert calls["route"] == 1
    assert calls["build_sql"] == 1
    assert calls["execute"] == 1
    assert first_payload["query_complete"] is True
    assert first_payload["scenes"][0]["data_caliber"]["source"] == "vw_projects"
    assert first_payload["analysis_guidance_for_final_answer"]
    assert second_payload["reused"] is True
    assert second_payload["call_id"] == first_payload["call_id"]
    assert calls["idempotency_key"] == _ask_data_idempotency_key(
        react_state, "user-1", "人工智能部门 有哪些项目"
    )
    stage_call_ids = {
        payload["call_id"]
        for event_type, payload in events
        if event_type == "ask_data.stage"
    }
    assert stage_call_ids == {first_payload["call_id"]}
    assert [event_type for event_type, _ in events].count("ask_data.reused") == 1
    stage_events = [
        payload
        for event_type, payload in events
        if event_type == "ask_data.stage"
    ]
    for stage in ("query", "routing", "sql_exec", "formatting"):
        stage_pair = [event for event in stage_events if event["stage"] == stage]
        assert [event["status"] for event in stage_pair] == ["running", "done"]
        assert len({event["node_id"] for event in stage_pair}) == 1
        assert isinstance(stage_pair[-1]["duration_ms"], int)
    sql_exec = next(event for event in stage_events if event["stage"] == "sql_exec" and event["status"] == "done")
    assert sql_exec["duration_ms"] == 42
    routing_done = next(
        event
        for event in stage_events
        if event["stage"] == "routing" and event["status"] == "done"
    )
    assert routing_done["detail"] == "已选择场景：projects"
    assert not any(event["stage"] == "planning" for event in stage_events)


@pytest.mark.asyncio
async def test_ask_data_query_different_question_executes_again(monkeypatch):
    calls = {"execute": 0}
    plan = SimpleNamespace(action="execute", tasks=[])

    async def fake_route(*_args, **_kwargs):
        return plan

    async def fake_build_sqls(*_args, **_kwargs):
        return {}

    class FakeRunService:
        async def execute(self, **_kwargs):
            calls["execute"] += 1
            return object(), object()

    monkeypatch.setattr(ask_data_tools, "_route_ask_data_plan", fake_route)
    monkeypatch.setattr(ask_data_tools, "_build_scene_sqls", fake_build_sqls)
    monkeypatch.setattr(
        ask_data_tools,
        "_active_ontology_analysis_context",
        lambda *_args, **_kwargs: "",
    )
    monkeypatch.setattr(scenes, "_require_plan_scene_access", lambda *_args: None)
    monkeypatch.setattr(scenes, "get_run_service", lambda: FakeRunService())
    monkeypatch.setattr(
        scenes,
        "_query_response",
        lambda *_args: {
            "status": "succeeded",
            "query_id": f"qry_{calls['execute']}",
            "results": [],
            "errors": [],
        },
    )

    query_tool, _ = make_ask_data_tools(
        {"conv_id": "conv-1", "turn_id": "turn-1"},
        _noop_stream_callback,
        AskDataPrincipal(user_id="user-1"),
        scene_query_agent=object(),
    )
    tool = getattr(query_tool, "_tool")

    await tool.async_execute(question="人工智能部门有哪些项目")
    await tool.async_execute(question="人工智能部门付款阶段有哪些项目")

    assert calls["execute"] == 2


def test_ask_data_tool_schema_guides_single_call_multi_scene_parallel_query():
    from dbgpt_app.scene.ask_data.agents.context import build_scene_sql_context

    ask_data_query, _ = make_ask_data_tools(
        {},
        _noop_stream_callback,
        AskDataPrincipal(user_id="user-1"),
    )
    tool = getattr(ask_data_query, "_tool")
    assert "并行" in tool.description
    assert "单次调用" in tool.description
    assert "并行" in tool.args["question"].description

    snapshot = build_test_snapshot("awards", "r1")
    sql_ctx = build_scene_sql_context(
        snapshot,
        "经济学院科研获奖、著作、社会服务和科研机构综合情况",
        dialect="postgresql",
    )
    assert "ignore parts covered by other scenes" in sql_ctx


@pytest.mark.asyncio
async def test_build_scene_sqls_executes_multiple_scenes_in_parallel(monkeypatch):
    import asyncio

    snapshot_service = InMemorySnapshotService()
    for sid in ("awards", "books", "services"):
        snap = build_test_snapshot(sid, "r1")
        snapshot_service.save_ready(snap)
        snapshot_service.activate(snap.snapshot_id)
    monkeypatch.setattr(scenes, "_snapshot_service", snapshot_service)

    class ConcurrentSQLAgent:
        def __init__(self):
            self.active = 0
            self.max_active = 0

        async def build_sql(self, snapshot, question, **_kwargs):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            try:
                await asyncio.sleep(0.02)
                return f"SELECT 1 -- {snapshot.scene_id}: {question}"
            finally:
                self.active -= 1

    plan = SimpleNamespace(
        action="execute",
        tasks=[
            SimpleNamespace(
                task_id=f"route_{sid}",
                scene_id=sid,
                question="经济学院科研情况",
            )
            for sid in ("awards", "books", "services")
        ],
    )
    sql_agent = ConcurrentSQLAgent()
    sql_by_task = await ask_data_tools._build_scene_sqls(
        plan,
        sql_agent,
        stream_callback=_noop_stream_callback,
        call_id="call-multi",
        max_parallel_scene_agents=5,
    )

    assert sql_agent.max_active >= 2
    assert set(sql_by_task) == {"route_awards", "route_books", "route_services"}
