import json

from dbgpt_app.openapi.api_v1.tools import ask_data as ask_data_tools
from dbgpt_app.scene.ask_data.security import AskDataPrincipal


def test_main_agent_context_aggregates_scene_introductions_only(monkeypatch):
    monkeypatch.setattr(
        ask_data_tools,
        "_capability_items",
        lambda _principal: [
            {
                "scene_id": "contracts",
                "name": "合同分析",
                "description": "查询合同金额、数量、状态和签订趋势。",
                "can_do": ["查询合同金额"],
                "typical_questions": [],
            },
            {
                "scene_id": "projects",
                "name": "项目分析",
                "description": "查询项目阶段、预算和负责人分布。",
                "can_do": ["查询项目预算"],
                "typical_questions": [],
            },
        ],
    )

    context = ask_data_tools.ask_data_capability_summary(
        AskDataPrincipal(user_id="user-1")
    )

    assert "查询合同金额、数量、状态和签订趋势。" in context
    assert "查询项目阶段、预算和负责人分布。" in context
    assert "Full View Data Dictionary" not in context
    assert "Ontology" not in context


def test_main_agent_result_context_passes_scene_ids_and_columns(monkeypatch):
    captured = {}

    def fake_ontology_context(
        question,
        *,
        scene_ids=None,
        principal=None,
        result_columns=None,
        result_profiles=None,
    ):
        captured["question"] = question
        captured["scene_ids"] = scene_ids
        captured["result_columns"] = result_columns
        captured["result_profiles"] = result_profiles
        captured["principal"] = principal
        return "ontology-context"

    monkeypatch.setattr(
        ask_data_tools,
        "_active_ontology_analysis_context",
        fake_ontology_context,
    )

    content = ask_data_tools._main_agent_result_content(
        {
            "status": "succeeded",
            "query_id": "qry_1",
            "results": [
                {
                    "scene_id": "contracts",
                    "status": "succeeded",
                    "row_count": 1,
                    "columns": [
                        {"key": "contract_amount", "type": "metric", "unit": "元"}
                    ],
                    "rows": [{"contract_amount": "100.00"}],
                }
            ],
        },
        max_result_tokens=None,
        question="合同金额是多少？",
        principal=AskDataPrincipal(
            user_id="alice",
            scene_ids=frozenset({"contracts"}),
            authz_version=3,
        ),
    )

    payload = json.loads(content)
    assert payload["ontology_context_for_analysis"] == "ontology-context"
    assert payload["analysis_guidance_for_final_answer"]
    assert "先直接回答用户问题" in payload["analysis_guidance_for_final_answer"][0]
    assert captured["question"] == "合同金额是多少？"
    assert captured["scene_ids"] == ["contracts"]
    assert captured["principal"].authz_version == 3
    assert captured["result_columns"] == [
        {
            "key": "contract_amount",
            "type": "metric",
            "unit": "元",
            "scene_id": "contracts",
        }
    ]
    assert captured["result_profiles"] == [
        {
            "scene_id": "contracts",
            "grain": [],
            "grain_semantic_keys": [],
            "time_grain": None,
            "time_basis": None,
            "time_range": None,
        }
    ]


def test_main_agent_result_truncation_preserves_some_code_combined_rows():
    content = ask_data_tools._encode_main_agent_result(
        {
            "status": "succeeded",
            "query_id": "query-1",
            "call_id": "call-1",
            "scenes": [
                {
                    "scene_id": "contracts",
                    "scene_name": "合同分析",
                    "status": "succeeded",
                    "row_count": 50,
                    "columns": [],
                    "rows": [],
                }
            ],
            "combined": {
                "mode": "compare",
                "status": "succeeded",
                "columns": [{"key": "amount", "type": "metric"}],
                "rows": [{"department": f"部门{i}", "amount": i} for i in range(50)],
            },
            "errors": [],
            "warnings": [],
        },
        max_result_tokens=300,
    )

    payload = json.loads(content)
    combined_rows = payload["combined"]["rows"]
    assert 0 < len(combined_rows) < 50
    assert payload["scenes"][0]["rows"] == []


def test_main_agent_context_scopes_capability_summary_to_selected_scenes(monkeypatch):
    monkeypatch.setattr(
        ask_data_tools,
        "_capability_items",
        lambda _principal: [
            {
                "scene_id": "contracts",
                "name": "合同分析",
                "description": "查询合同金额、数量、状态和签订趋势。",
            },
            {
                "scene_id": "projects",
                "name": "项目分析",
                "description": "查询项目阶段、预算和负责人分布。",
            },
        ],
    )

    scoped = ask_data_tools.ask_data_capability_summary(
        AskDataPrincipal(user_id="user-1", scene_ids=frozenset({"contracts", "projects"})),
        scoped_scene_ids=["projects", "unauthorized_scene"],
    )

    assert "项目分析" in scoped
    assert "合同分析" not in scoped
    assert "unauthorized_scene" not in scoped
    assert "手动限定" in scoped


def test_validate_requested_scene_ids_enforces_user_permissions(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from dbgpt_app.openapi.api_v1 import agentic_data_api
    from dbgpt_app.scene.ask_data.api import scenes as ask_data_scenes
    from dbgpt_app.scene.ask_data.security import AskDataAuthorizer

    class _FakeSnap:
        def __init__(self, scene_id: str):
            self.scene_id = scene_id

    monkeypatch.setattr(ask_data_scenes, "_authorizer", AskDataAuthorizer())
    monkeypatch.setattr(
        ask_data_scenes,
        "visible_active_snapshots",
        lambda principal: [
            snap
            for snap in (_FakeSnap("scene_a"), _FakeSnap("scene_b"))
            if principal.can_access_scene(snap.scene_id)
        ],
    )

    normal_user = AskDataPrincipal(
        user_id="u-normal",
        roles=frozenset({"normal"}),
        scene_ids=frozenset({"scene_a"}),
    )
    assert (
        agentic_data_api._validate_requested_scene_ids(["scene_a"], normal_user)
        == ["scene_a"]
    )

    with pytest.raises(HTTPException) as forbidden:
        agentic_data_api._validate_requested_scene_ids(["scene_b"], normal_user)
    assert forbidden.value.status_code == 403
    assert forbidden.value.detail["code"] == "SCENE_ACCESS_FORBIDDEN"

    with pytest.raises(HTTPException) as inactive:
        agentic_data_api._validate_requested_scene_ids(
            ["scene_inactive"],
            AskDataPrincipal(user_id="u-admin", roles=frozenset({"admin"})),
        )
    assert inactive.value.status_code == 409
    assert inactive.value.detail["code"] == "SCENE_NOT_ACTIVE"
