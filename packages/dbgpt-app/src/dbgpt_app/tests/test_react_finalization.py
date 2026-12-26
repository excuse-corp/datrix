import json
from types import SimpleNamespace

import pytest

from dbgpt_app.openapi.api_v1.agentic_data_api import _resolve_llm_model_name
from dbgpt_app.openapi.api_v1.react_finalization import (
    build_react_final_answer_request,
    render_ask_data_fallback,
)


def test_final_answer_request_uses_medium_stream_and_completed_evidence():
    request = build_react_final_answer_request(
        model="Qwen3.8-27B-FP8",
        user_request="项目情况如何？",
        answer_draft="找到一个项目。",
        history_steps=[
            {
                "title": "ask_data_query",
                "status": "done",
                "thought": "internal intermediate reasoning",
                "outputs": [
                    {"output_type": "text", "content": "项目名称：平台升级"}
                ],
            },
            {
                "title": "failed step",
                "status": "failed",
                "outputs": [{"output_type": "text", "content": "ignore me"}],
            },
        ],
        temperature=0.2,
    )

    payload = json.loads(request.messages[-1].content)
    assert request.reasoning_effort == "medium"
    assert request.stream is True
    assert request.max_new_tokens == 20000
    assert payload["user_request"] == "项目情况如何？"
    assert payload["answer_draft"] == "找到一个项目。"
    assert payload["completed_tool_evidence"] == [
        {
            "step": "ask_data_query",
            "outputs": [{"type": "text", "content": "项目名称：平台升级"}],
        }
    ]
    assert "internal intermediate reasoning" not in request.messages[-1].content


def test_final_answer_receives_ask_data_and_ontology_without_a_draft():
    ask_data_evidence = [
        {
            "call_id": "call-1",
            "query_id": "query-1",
            "status": "succeeded",
            "question": "合同金额是多少？",
            "scenes": [
                {
                    "scene_id": "contracts",
                    "scene_name": "合同分析",
                    "status": "succeeded",
                    "row_count": 1,
                    "columns": [{"key": "contract_amount", "label": "合同金额"}],
                    "rows": [{"contract_amount": 100}],
                }
            ],
            "ontology_context_for_analysis": "合同金额指合同签订总额。",
            "analysis_guidance_for_final_answer": ["参考口径"],
            "errors": [],
            "warnings": [],
        }
    ]
    request = build_react_final_answer_request(
        model="selected",
        user_request="合同金额是多少？",
        answer_draft=None,
        history_steps=[
            {
                "title": "ask_data_query",
                "status": "done",
                "ask_data_call_id": "call-1",
                "outputs": [{"output_type": "text", "content": "duplicate result"}],
            }
        ],
        ask_data_evidence=ask_data_evidence,
    )

    payload = json.loads(request.messages[-1].content)
    assert "answer_draft" not in payload
    assert payload["ask_data_results"][0]["scenes"][0]["rows"] == [
        {"contract_amount": 100}
    ]
    assert payload["ontology_context_for_analysis"] == [
        {"query_id": "query-1", "context": "合同金额指合同签订总额。"}
    ]
    assert "结合 ontology_context_for_analysis" in payload[
        "analysis_guidance_for_final_answer"
    ][4]
    assert "duplicate result" not in request.messages[-1].content
    assert "analysis rules" in request.messages[0].content
    assert ask_data_evidence[0]["scenes"][0]["rows"] == [
        {"contract_amount": 100}
    ]


def test_ask_data_fallback_reports_partial_failures_and_scope():
    fallback = render_ask_data_fallback(
        [
            {
                "status": "partial_succeeded",
                "scenes": [
                    {
                        "scene_name": "合同分析",
                        "row_count": 1,
                        "columns": [{"key": "amount", "label": "合同金额"}],
                        "rows": [{"amount": 100}],
                        "data_caliber": {"summary": "按合同签订金额统计。"},
                    }
                ],
                "errors": [{"message": "发票场景查询失败。"}],
                "warnings": [],
            }
        ]
    )
    assert "合同金额：100" in fallback
    assert "按合同签订金额统计。" in fallback
    assert "部分子任务未返回结果" in fallback
    assert "发票场景查询失败。" in fallback


@pytest.mark.asyncio
async def test_resolve_llm_model_name_skips_lookup_for_selected_model():
    class FakeLLMClient:
        calls = 0

        async def models(self):
            self.calls += 1
            return [SimpleNamespace(model="fallback")]

    client = FakeLLMClient()

    assert await _resolve_llm_model_name(client, "selected") == "selected"
    assert client.calls == 0


@pytest.mark.asyncio
async def test_resolve_llm_model_name_uses_first_available_model_as_fallback():
    class FakeLLMClient:
        async def models(self):
            return [SimpleNamespace(model="fallback")]

    assert await _resolve_llm_model_name(FakeLLMClient(), None) == "fallback"


def test_react_stream_impl_does_not_shadow_nonlocal_variables():
    import ast
    from pathlib import Path
    import dbgpt_app.openapi.api_v1.agentic_data_api as api_mod

    tree = ast.parse(Path(api_mod.__file__).read_text(encoding="utf-8"))
    target_fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_react_agent_stream_impl"
    )
    nonlocals = {
        name
        for sub in ast.walk(target_fn)
        if isinstance(sub, ast.Nonlocal)
        for name in sub.names
    }
    assert "step" in nonlocals

    shadowing_hits = []
    for sub in ast.walk(target_fn):
        if isinstance(sub, (ast.For, ast.AsyncFor)):
            for target in ast.walk(sub.target):
                if isinstance(target, ast.Name) and target.id in nonlocals:
                    shadowing_hits.append((sub.lineno, target.id))
        elif isinstance(sub, ast.ExceptHandler) and sub.name in nonlocals:
            shadowing_hits.append((sub.lineno, sub.name))

    assert shadowing_hits == []


def test_last_execution_step_ignores_todowrite():
    from dbgpt_app.openapi.api_v1.agentic_data_api import _last_execution_step

    steps = [
        {"action": "code_interpreter", "status": "done"},
        {"action": "html_interpreter", "status": "done"},
        {"action": "todowrite", "status": "done"},
    ]
    assert _last_execution_step(steps)["action"] == "html_interpreter"
    assert _last_execution_step([{"action": "todowrite"}]) is None
    assert _last_execution_step([]) is None


def test_react_result_streams_directly_only_without_ask_data_evidence():
    from dbgpt_app.openapi.api_v1.agentic_data_api import (
        _should_stream_react_result_directly,
    )

    base = dict(
        completed=True,
        terminated=True,
        result_parsed=True,
        final_content="完整报告",
        ask_data_evidence=[],
    )
    assert _should_stream_react_result_directly(**base) is True
    # AskData evidence this turn still needs the finalization pass.
    assert (
        _should_stream_react_result_directly(
            **{**base, "ask_data_evidence": [{"call_id": "c1"}]}
        )
        is False
    )
    # Unparsed raw ReAct text or empty answers must not be shown as-is.
    assert _should_stream_react_result_directly(**{**base, "result_parsed": False}) is False
    assert _should_stream_react_result_directly(**{**base, "final_content": "  "}) is False
    assert _should_stream_react_result_directly(**{**base, "terminated": False}) is False
    assert _should_stream_react_result_directly(**{**base, "completed": False}) is False
def test_extract_terminate_result_handles_valid_and_unescaped_quotes():
    from dbgpt.agent.expand.actions.react_action import ReActOutputParser
    from dbgpt_app.openapi.api_v1.agentic_data_api import _extract_terminate_result

    parser = ReActOutputParser()

    clean_raw = (
        '``````vis-thinking\nDone calculating.\n``````\n\n'
        'Action: terminate\n'
        'Action Input: {"result": "已完成5个科研场景的统计，请生成最终回答。"}'
    )
    content, parsed = _extract_terminate_result(clean_raw, parser)
    assert parsed is True
    assert content == "已完成5个科研场景的统计，请生成最终回答。"

    broken_quotes_raw = (
        '``````vis-thinking\nNow compiling.\n``````\n\n'
        'Action: terminate\n'
        'Action Input: {"result": "挂靠机构："人口与健康研究中心"\n共 7 项。"}'
    )
    recovered, parsed2 = _extract_terminate_result(broken_quotes_raw, parser)
    assert parsed2 is False
    assert "Action: terminate" not in recovered
    assert "vis-thinking" not in recovered
    assert '挂靠机构："人口与健康研究中心"\n共 7 项。' == recovered


def test_ask_data_handoff_guidance_present_in_observation_and_finalizer():
    from dbgpt_app.openapi.api_v1.tools.ask_data import (
        _build_main_agent_result,
        _prepare_agent_observation_evidence,
    )

    payload = {
        "status": "succeeded",
        "query_id": "qry_handoff_1",
        "call_id": "call_handoff_1",
        "results": [
            {
                "task_id": "t1",
                "scene_id": "scene_1",
                "snapshot_id": "snap_1",
                "status": "succeeded",
                "sql": "SELECT project_name, amount FROM vw_projects",
                "row_count": 25,
                "truncated": False,
                "sql_explanation": {"summary": "来自项目视图。"},
                "columns": [
                    {"key": "project_name", "type": "dimension", "label": "项目名称"},
                    {"key": "amount", "type": "metric", "label": "金额"},
                ],
                "rows": [{"project_name": f"P{i}", "amount": i * 10} for i in range(25)],
            }
        ],
        "errors": [],
        "warnings": [],
    }
    evidence = _build_main_agent_result(payload, "项目情况如何")
    assert "terminate" in evidence["next_action"]
    assert "不要撰写完整" in evidence["next_action"]

    obs = _prepare_agent_observation_evidence(evidence)
    assert obs["requires_code_analysis"] is True
    assert "code_interpreter" in obs["next_action"]
    assert "terminate" not in obs["next_action"]

    req = build_react_final_answer_request(
        model="Qwen3.8-27B-FP8",
        user_request="项目情况如何",
        answer_draft="已完成项目查询与统计，请基于工具结果生成最终回答。",
        history_steps=[],
        ask_data_evidence=[evidence],
    )
    assert "brief completion handoff note" in req.messages[0].content
def test_detect_streamed_react_action_and_live_step_spec():
    from dbgpt_app.openapi.api_v1.agentic_data_api import (
        _detect_streamed_react_action,
        _live_action_step_spec,
    )

    # Partial token before newline must NOT fire prematurely
    assert _detect_streamed_react_action("Thought: calc\nAction: code") is None
    assert (
        _detect_streamed_react_action(
            "``````vis-thinking\nAction: fake_in_thought\n``````\nThought: run\nAction: code_interpreter\n"
        )
        == "code_interpreter"
    )
    assert (
        _detect_streamed_react_action(
            'Action: terminate Action Input: {"result": "done"}'
        )
        == "terminate"
    )

    title, detail, action_tag, is_transient = _live_action_step_spec("code_interpreter")
    assert action_tag == "code_interpreter"
    assert is_transient is False

    title2, detail2, action_tag2, is_transient2 = _live_action_step_spec("terminate")
    assert action_tag2 == "react_thinking"
    assert is_transient2 is True

    title3, detail3, action_tag3, is_transient3 = _live_action_step_spec("ask_data_query")
    assert action_tag3 == "react_thinking"
    assert is_transient3 is True
