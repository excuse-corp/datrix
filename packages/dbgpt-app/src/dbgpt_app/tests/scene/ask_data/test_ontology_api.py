import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dbgpt_app.scene.ask_data.api import ontology as ontology_api
from dbgpt_app.scene.ask_data.api import scenes as scenes_api
from dbgpt_app.scene.ask_data.models.entities import RevisionStatus
from dbgpt_app.scene.ask_data.models.repositories import InMemorySceneRepository
from dbgpt_app.scene.ask_data.ontology.llm_generator import OntologyLLMGenerator
from dbgpt_app.scene.ask_data.ontology.repository import InMemoryOntologyRepository
from dbgpt_app.scene.ask_data.ontology.service import OntologyLifecycleService
from dbgpt_app.scene.ask_data.schemas.snapshot import (
    Snapshot,
    SnapshotSourceHashes,
    SnapshotStatus,
)
from dbgpt_app.scene.ask_data.security import AskDataAuthorizer, AskDataPrincipal
from dbgpt_app.scene.ask_data.snapshot.service import InMemorySnapshotService


def test_ontology_document_preview_and_publish_api():
    app = FastAPI()
    app.include_router(ontology_api.router)
    service = OntologyLifecycleService(InMemoryOntologyRepository())
    previous_service = ontology_api.get_ontology_service()
    ontology_api.configure_ontology_service(service)
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="anonymous"
    )
    try:
        client = TestClient(app)
        draft = client.get("/api/v1/ask-data/ontology/draft")
        assert draft.status_code == 200
        revision = draft.json()["data"]["revision"]
        markdown = (
            draft.json()["data"]["markdown"]
            + """
## 业务实体

| ID | 名称 | 别名 | 定义 |
| --- | --- | --- | --- |
| entity_revenue | 收入 |  | 收入 |

## 指标

| ID | 名称 | 所属实体 | 单位 | 计算公式 | 来源场景 |
| --- | --- | --- | --- | --- | --- |
| metric_revenue | 营收 | entity_revenue | 元 |  |  |
"""
        )

        preview = client.post(
            "/api/v1/ask-data/ontology/compile-preview",
            json={"markdown": markdown},
        )
        assert preview.status_code == 200
        assert preview.json()["data"]["valid"]

        compile_check = client.post(
            "/api/v1/ask-data/ontology/compile",
            json={"markdown": markdown},
        )
        assert compile_check.status_code == 200
        assert compile_check.json()["data"]["valid"]

        source_manifest = client.get("/api/v1/ask-data/ontology/draft/source-manifest")
        assert source_manifest.status_code == 200
        assert source_manifest.json()["data"]["source_type"] == "active_scenes"

        generated = client.post(
            "/api/v1/ask-data/ontology/draft/from-active-scenes",
            json={"expected_revision": revision, "apply": False},
        )
        assert generated.status_code == 200

        saved = client.put(
            "/api/v1/ask-data/ontology/draft",
            json={"markdown": markdown, "expected_revision": revision},
        )
        assert saved.status_code == 200

        review_state = client.get(
            f"/api/v1/ask-data/ontology/revisions/{revision}/reviews"
        )
        assert review_state.status_code == 200
        state = review_state.json()["data"]
        assert state["pending_count"] == 1
        metric_review = next(item for item in state["items"] if item["target_id"] == "metric_revenue")
        reviewed = client.post(
            f"/api/v1/ask-data/ontology/revisions/{revision}/reviews",
            json={
                "target_type": "node",
                "target_id": "metric_revenue",
                "decision": "confirmed",
                "expected_fingerprint": metric_review["fingerprint"],
                "comment": "来源口径已核对",
            },
        )
        assert reviewed.status_code == 200
        state = reviewed.json()["data"]["review_state"]
        assert state["pending_count"] == 0
        approved = client.post(
            f"/api/v1/ask-data/ontology/revisions/{revision}/approve",
            json={
                "expected_content_hash": state["current_content_hash"]
            },
        )
        assert approved.status_code == 200
        approval_state = approved.json()["data"]["review_state"]
        assert approval_state["approved"]
        assert {
            event["event_type"] for event in approval_state["events"]
        } >= {"object_review", "revision_approved"}

        built = client.post(
            f"/api/v1/ask-data/ontology/revisions/{revision}/build-snapshot"
        )
        assert built.status_code == 200
        snapshot_id = built.json()["data"]["snapshot_id"]

        activated = client.post(
            f"/api/v1/ask-data/ontology/snapshots/{snapshot_id}/activate"
        )
        assert activated.status_code == 200
        assert activated.json()["data"]["status"] == "active"

        latest = client.get("/api/v1/ask-data/ontology/snapshot/latest")
        assert latest.status_code == 200
        assert latest.json()["data"]["snapshot_id"] == snapshot_id
        final_review_state = client.get(
            f"/api/v1/ask-data/ontology/revisions/{revision}/reviews"
        ).json()["data"]
        assert {
            event["event_type"] for event in final_review_state["events"]
        } >= {"snapshot_built", "snapshot_activated"}
    finally:
        ontology_api.configure_ontology_service(previous_service)


def test_ontology_graph_neighborhood_api_returns_bounded_one_hop_graph(monkeypatch):
    app = FastAPI()
    app.include_router(ontology_api.router)
    service = OntologyLifecycleService(InMemoryOntologyRepository())
    previous_service = ontology_api.get_ontology_service()
    ontology_api.configure_ontology_service(service)
    monkeypatch.setattr(ontology_api, "_authorized_scene_sources", lambda _principal: [])
    graph = {
        "nodes": [
            {"id": node_id, "name": node_id, "type": "entity"}
            for node_id in ("node_a", "node_b", "node_c", "node_d")
        ],
        "edges": [
            {"id": "edge_ab", "source": "node_a", "target": "node_b", "type": "relation", "name": "关联"},
            {"id": "edge_ac", "source": "node_a", "target": "node_c", "type": "relation", "name": "关联"},
            {"id": "edge_bc", "source": "node_b", "target": "node_c", "type": "relation", "name": "关联"},
            {"id": "edge_cd", "source": "node_c", "target": "node_d", "type": "relation", "name": "关联"},
        ],
    }
    monkeypatch.setattr(
        service,
        "graph",
        lambda **_kwargs: {"revision": 4, "graph": graph},
    )
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="admin", roles=frozenset({"admin"})
    )
    try:
        client = TestClient(app)
        response = client.get(
            "/api/v1/ask-data/ontology/graph/neighborhood",
            params={"node_id": "node_a", "revision": 4, "node_limit": 2, "edge_limit": 1},
        )

        assert response.status_code == 200
        payload = response.json()["data"]
        assert payload["revision"] == 4
        assert payload["center_node_id"] == "node_a"
        assert payload["total_node_count"] == 4
        assert payload["total_edge_count"] == 4
        assert {node["id"] for node in payload["graph"]["nodes"]} == {"node_a", "node_c"}
        assert [edge["id"] for edge in payload["graph"]["edges"]] == ["edge_ac"]
        assert client.get(
            "/api/v1/ask-data/ontology/graph/neighborhood",
            params={"node_id": "missing", "revision": 4},
        ).status_code == 404
    finally:
        ontology_api.configure_ontology_service(previous_service)


def test_generate_draft_defaults_to_llm_and_fails_when_unavailable():
    app = FastAPI()
    app.include_router(ontology_api.router)
    previous_service = ontology_api.get_ontology_service()
    ontology_api.configure_ontology_service(
        OntologyLifecycleService(InMemoryOntologyRepository())
    )
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="admin", roles=frozenset({"admin"})
    )
    try:
        client = TestClient(app)
        draft = client.get("/api/v1/ask-data/ontology/draft")
        generated = client.post(
            "/api/v1/ask-data/ontology/draft/from-active-scenes",
            json={"expected_revision": draft.json()["data"]["revision"], "apply": True},
        )

        assert generated.status_code == 400
        assert generated.json()["detail"]["code"] == "ONTOLOGY_LLM_UNAVAILABLE"
    finally:
        ontology_api.configure_ontology_service(previous_service)


def test_ontology_draft_and_history_are_hidden_from_non_admin_users(monkeypatch):
    app = FastAPI()
    app.include_router(ontology_api.router)
    previous_service = ontology_api.get_ontology_service()
    ontology_api.configure_ontology_service(
        OntologyLifecycleService(InMemoryOntologyRepository())
    )
    monkeypatch.setattr(scenes_api, "_authorizer", AskDataAuthorizer())
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="alice",
        roles=frozenset({"normal"}),
        scene_ids=frozenset({"contracts"}),
    )
    try:
        client = TestClient(app)
        assert client.get("/api/v1/ask-data/ontology/draft").status_code == 403
        assert client.get("/api/v1/ask-data/ontology/revisions").status_code == 403
        assert client.get("/api/v1/ask-data/ontology/snapshots").status_code == 403
        assert (
            client.get("/api/v1/ask-data/ontology/snapshot/latest").status_code == 403
        )
    finally:
        ontology_api.configure_ontology_service(previous_service)


def test_generate_draft_from_active_scenes_uses_configured_scene_services():
    app = FastAPI()
    app.include_router(ontology_api.router)
    ontology_service = OntologyLifecycleService(InMemoryOntologyRepository())
    previous_ontology_service = ontology_api.get_ontology_service()
    previous_scene_state = {
        "repository": scenes_api._repository,
        "service": scenes_api._service,
        "snapshot_service": scenes_api._snapshot_service,
        "publish_service": scenes_api._publish_service,
        "run_service": scenes_api._run_service,
        "router_agent": scenes_api._router_agent,
        "audit_repository": scenes_api._audit_repository,
        "authorizer": scenes_api._authorizer,
        "idempotency_repository": scenes_api._idempotency_repository,
        "principal_resolver": scenes_api._principal_resolver,
    }
    semantic_md = """---
schema_version: "1"
scene_id: project_analysis
name: 信息化项目数据查询
description: 查询项目、合同金额、付款、项目阶段、负责人、联系人、部门和供应商等信息。
data_source: dataman_data
view: sync.pcm_project_info
metrics:
  - key: project_contract_amount
    name: 项目合同金额
    field: project_contract_amount
    aggregation: sum
---
<!-- dataman:document=data-dictionary -->
# 视图数据字典

| 序号 | 目标字段 | 中文字段 | PostgreSQL 类型 | 含义与来源口径 |
|---:|---|---|---|---|
| 1 | `project_contract_amount` | 项目合同金额 | `numeric(18,2)` | 合同金额 |

<!-- dataman:document=business-semantics -->
# 业务语义说明

一行表示一个信息化项目。
"""
    scene_repository = InMemorySceneRepository()
    snapshot_service = InMemorySnapshotService()
    _, revision = scene_repository.create_scene(
        scene_id="project_analysis",
        name="信息化项目数据查询",
        description="项目合同分析",
        data_source_name="dataman_data",
        view_name="sync.pcm_project_info",
        semantic_md=semantic_md,
        created_by="admin",
    )
    scene_repository.save_revision(
        revision.model_copy(update={"status": RevisionStatus.READY})
    )
    snapshot = Snapshot(
        snapshot_id="snap_project_v1",
        scene_id="project_analysis",
        revision_id="1",
        status=SnapshotStatus.READY,
        content_hash="sha256:scene",
        source_hashes=SnapshotSourceHashes(
            semantic_hash="sha256:semantic",
            schema_hash="sha256:schema",
            knowledge_hash="sha256:knowledge",
        ),
        routing_projection={"name": "信息化项目数据查询"},
        runtime_config={"documents": {"semantic_md": semantic_md}},
    )
    snapshot_service.save_ready(snapshot)
    active = snapshot_service.activate(snapshot.snapshot_id)
    scene_repository.activate("project_analysis", 1, active)

    ontology_api.configure_ontology_service(ontology_service)
    scenes_api.configure_ask_data_services(
        repository=scene_repository,
        snapshot_service=snapshot_service,
        run_service=None,
    )
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="admin", roles=frozenset({"admin"})
    )
    try:
        client = TestClient(app)
        overview = client.get("/api/v1/ask-data/ontology")
        assert overview.status_code == 200
        assert overview.json()["data"]["source_scenes"] == [
            {
                "scene_id": "project_analysis",
                "scene_name": "信息化项目数据查询",
                "snapshot_id": "snap_project_v1",
                "revision_id": "1",
                "semantic_md_hash": "sha256:semantic",
            }
        ]

        draft = client.get("/api/v1/ask-data/ontology/draft")
        revision_id = draft.json()["data"]["revision"]
        generated = client.post(
            "/api/v1/ask-data/ontology/draft/from-active-scenes",
            json={
                "expected_revision": revision_id,
                "apply": True,
                "mode": "rules",
            },
        )

        assert generated.status_code == 200
        generation = generated.json()["data"]["generation"]
        assert generation["mode"] == "rules"
        assert "markdown" not in generation
        assert "raw" not in generation
        markdown = generated.json()["data"]["revision"]["markdown"]
        assert not markdown.lstrip().startswith("---")
        assert "草稿" not in markdown
        assert "人工确认" not in markdown
        assert "| project |  | 项目 |" in markdown
        assert "## 指标\n\n| ID | 名称 | 领域 | 所属实体 | 单位 |" in markdown
        assert "| 项目合同金额 |" in markdown
        assert generated.json()["data"]["revision"]["source_scene_snapshots"] == [
            {
                "scene_id": "project_analysis",
                "snapshot_id": "snap_project_v1",
                "revision_id": "1",
                "semantic_md_hash": "sha256:semantic",
            }
        ]
    finally:
        ontology_api.configure_ontology_service(previous_ontology_service)
        scenes_api._repository = previous_scene_state["repository"]
        scenes_api._service = previous_scene_state["service"]
        scenes_api._snapshot_service = previous_scene_state["snapshot_service"]
        scenes_api._publish_service = previous_scene_state["publish_service"]
        scenes_api._run_service = previous_scene_state["run_service"]
        scenes_api._router_agent = previous_scene_state["router_agent"]
        scenes_api._audit_repository = previous_scene_state["audit_repository"]
        scenes_api._authorizer = previous_scene_state["authorizer"]
        scenes_api._idempotency_repository = previous_scene_state[
            "idempotency_repository"
        ]
        scenes_api._principal_resolver = previous_scene_state["principal_resolver"]


def test_llm_generate_uses_snapshot_semantic_md_when_revision_lookup_fails():
    app = FastAPI()
    app.include_router(ontology_api.router)
    previous_ontology_service = ontology_api.get_ontology_service()
    previous_scene_state = {
        "repository": scenes_api._repository,
        "service": scenes_api._service,
        "snapshot_service": scenes_api._snapshot_service,
        "publish_service": scenes_api._publish_service,
        "run_service": scenes_api._run_service,
        "router_agent": scenes_api._router_agent,
        "audit_repository": scenes_api._audit_repository,
        "authorizer": scenes_api._authorizer,
        "idempotency_repository": scenes_api._idempotency_repository,
        "principal_resolver": scenes_api._principal_resolver,
    }
    semantic_md = """---
schema_version: "1"
scene_id: project_analysis
name: 项目分析
description: 查询项目合同金额。
data_source: dataman_data
view: sync.pcm_project_info
metrics:
  - key: project_contract_amount
    name: 项目合同金额
    field: project_contract_amount
    aggregation: sum
    unit: 元
---
<!-- dataman:document=business-semantics -->
# 业务语义说明

一行表示一个项目。
"""
    snapshot_service = InMemorySnapshotService()
    snapshot = Snapshot(
        snapshot_id="snap_project_runtime_only",
        scene_id="project_analysis",
        revision_id="1",
        status=SnapshotStatus.READY,
        content_hash="sha256:scene",
        source_hashes=SnapshotSourceHashes(
            semantic_hash="sha256:semantic",
            schema_hash="sha256:schema",
            knowledge_hash="sha256:knowledge",
        ),
        routing_projection={"name": "项目分析"},
        runtime_config={"documents": {"semantic_md": semantic_md}},
    )
    snapshot_service.save_ready(snapshot)
    snapshot_service.activate(snapshot.snapshot_id)
    responses = iter(
        [
            json.dumps(_project_scene_extraction()),
            json.dumps(_project_global_synthesis()),
        ]
    )

    async def generate(_: str) -> str:
        return next(responses)

    ontology_api.configure_ontology_service(
        OntologyLifecycleService(
            InMemoryOntologyRepository(),
            llm_generator=OntologyLLMGenerator(generate),
        )
    )
    scenes_api.configure_ask_data_services(
        repository=InMemorySceneRepository(),
        snapshot_service=snapshot_service,
        run_service=None,
    )
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="admin", roles=frozenset({"admin"})
    )
    try:
        client = TestClient(app)
        draft = client.get("/api/v1/ask-data/ontology/draft")
        generated = client.post(
            "/api/v1/ask-data/ontology/draft/from-active-scenes",
            json={
                "expected_revision": draft.json()["data"]["revision"],
                "apply": True,
                "mode": "llm",
            },
        )

        assert generated.status_code == 200
        data = generated.json()["data"]
        markdown = data["revision"]["markdown"]
        assert data["generation"]["mode"] == "llm"
        assert "项目是经营分析的核心载体" in markdown
        assert not markdown.lstrip().startswith("---")
        assert "草稿" not in markdown
        assert "待管理员确认事项" not in markdown
        assert data["revision"]["source_scene_snapshots"] == [
            {
                "scene_id": "project_analysis",
                "snapshot_id": "snap_project_runtime_only",
                "revision_id": "1",
                "semantic_md_hash": "sha256:semantic",
            }
        ]
    finally:
        ontology_api.configure_ontology_service(previous_ontology_service)
        scenes_api._repository = previous_scene_state["repository"]
        scenes_api._service = previous_scene_state["service"]
        scenes_api._snapshot_service = previous_scene_state["snapshot_service"]
        scenes_api._publish_service = previous_scene_state["publish_service"]
        scenes_api._run_service = previous_scene_state["run_service"]
        scenes_api._router_agent = previous_scene_state["router_agent"]
        scenes_api._audit_repository = previous_scene_state["audit_repository"]
        scenes_api._authorizer = previous_scene_state["authorizer"]
        scenes_api._idempotency_repository = previous_scene_state[
            "idempotency_repository"
        ]
        scenes_api._principal_resolver = previous_scene_state["principal_resolver"]


def _project_scene_extraction() -> dict:
    evidence = {
        "scene_id": "project_analysis",
        "quote": "一行表示一个项目。",
        "section": "业务语义说明",
    }
    return {
        "scene_id": "project_analysis",
        "scene_name": "项目分析",
        "entities": [
            {
                "local_id": "project",
                "name": "项目",
                "aliases": [],
                "definition": "项目是业务经营活动的载体。",
                "business_role": "项目是经营分析的核心载体。",
                "entity_type": "core_business_object",
                "evidence": [evidence],
            }
        ],
        "metrics": [
            {
                "local_id": "project_contract_amount",
                "name": "项目合同金额",
                "aliases": [],
                "unit": "元",
                "formula": None,
                "owner_entity_local_id": "project",
                "semantic_key": "project_contract_amount",
                "analysis_meaning": "衡量项目签约规模。",
                "interpretation": "金额越高代表项目合同规模越大。",
                "positive_direction": "depends",
                "common_anomalies": ["金额为空或为零"],
                "recommended_dimensions": ["部门", "负责人"],
                "evidence": [evidence],
            }
        ],
        "relations": [],
        "analysis_capabilities": [],
        "join_key_candidates": [],
        "clarification_rules": [],
        "quality_warnings": [],
    }


def _project_global_synthesis() -> dict:
    evidence = {
        "scene_id": "project_analysis",
        "quote": "一行表示一个项目。",
        "section": "业务语义说明",
    }
    return {
        "entities": [
            {
                "id": "project",
                "name": "项目",
                "aliases": [],
                "definition": "项目是业务经营活动的载体。",
                "business_analysis_role": "项目是经营分析的核心载体。",
                "source_scenes": ["project_analysis"],
                "evidence": [evidence],
            }
        ],
        "relations": [],
        "metrics": [
            {
                "id": "project_contract_amount",
                "name": "项目合同金额",
                "aliases": [],
                "entity_id": "project",
                "unit": "元",
                "formula": None,
                "analysis_meaning": "衡量项目签约规模。",
                "interpretation": "金额越高代表项目合同规模越大。",
                "positive_direction": "depends",
                "common_anomalies": ["金额为空或为零"],
                "recommended_dimensions": ["部门", "负责人"],
                "related_metrics": [],
                "source_scenes": ["project_analysis"],
                "scene_bindings": [
                    {
                        "scene": "project_analysis",
                        "semantic_key": "project_contract_amount",
                    }
                ],
                "conflict_note": None,
                "evidence": [evidence],
            }
        ],
        "metric_relations": [],
        "analysis_dimensions": [
            {
                "id": "dim_department",
                "name": "部门",
                "applicable_entities": ["project"],
                "applicable_metrics": ["project_contract_amount"],
                "analysis_usage": "按部门拆解项目合同金额。",
                "caveats": [],
            }
        ],
        "cross_scene_analysis_paths": [],
        "result_analysis_rules": [
            {
                "id": "rule_amount",
                "trigger": "当结果包含金额类指标",
                "guidance": "优先分析总量、结构占比和异常值。",
                "applies_to_entities": ["project"],
                "applies_to_metrics": ["project_contract_amount"],
            }
        ],
        "clarification_rules": ["当项目问题未说明金额或进度口径时先澄清。"],
        "unresolved_questions": [],
    }


def test_display_references_are_browsable_and_rule_decisions_are_optional(monkeypatch):
    app = FastAPI()
    app.include_router(ontology_api.router)
    service = OntologyLifecycleService(InMemoryOntologyRepository())
    monkeypatch.setattr(ontology_api, "_service", service)
    monkeypatch.setattr(ontology_api, "_authorized_scene_sources", lambda _principal: [])
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="admin", roles=frozenset({"admin"})
    )
    client = TestClient(app)
    base = "/api/v1/ask-data/ontology"
    draft = service.draft(user_id="admin")
    markdown = draft.ontology_md + """
## 业务实体

| ID | 名称 | 别名 | 定义 |
| --- | --- | --- | --- |
| ent_paper | 科研论文 |  | 已发表的论文 |

## 分析维度

| 维度 | 适用实体 | 适用指标 | 分析用途 | 注意事项 |
| --- | --- | --- | --- | --- |
| 发表年份 | ent_paper、missing |  | 按年统计 |  |

## 需求澄清规则

- 查询科研论文时，先确认时间范围。
"""
    saved = service.save_draft(
        markdown=markdown, user_id="admin", expected_revision=draft.revision
    )
    revision = saved.revision
    reviews_url = f"{base}/revisions/{revision}/reviews"
    preview = client.post(f"{base}/compile-preview", json={"markdown": markdown})
    assert preview.status_code == 200
    edges = preview.json()["data"]["graph"]["edges"]
    assert {(edge["type"], edge["target"]) for edge in edges} == {
        ("attribute_reference", "ent_paper"),
        ("rule_reference", "ent_paper"),
    }
    neighborhood = client.get(
        f"{base}/graph/neighborhood",
        params={"revision": revision, "node_id": "ent_paper"},
    )
    assert neighborhood.status_code == 200
    assert {edge["id"] for edge in neighborhood.json()["data"]["graph"]["edges"]} == {
        edge["id"] for edge in edges
    }

    state = client.get(reviews_url).json()["data"]
    candidate = next(item for item in state["items"] if item["object_type"] == "rule_reference")
    assert not candidate["required"]
    assert "先确认时间范围" in candidate["object"]["description"]
    assert state["pending_count"] == 0
    for decision in ("confirmed", "rejected", "candidate"):
        result = client.post(
            reviews_url,
            json={
                "target_type": "edge",
                "target_id": candidate["target_id"],
                "decision": decision,
                "expected_fingerprint": candidate["fingerprint"],
                "comment": "核对原文",
            },
        )
        assert result.status_code == 200
        assert (
            result.json()["data"]["review_state"]["current_content_hash"]
            == state["current_content_hash"]
        )
        graph = client.get(f"{base}/graph", params={"revision": revision}).json()["data"]["graph"]
        rule_edges = [edge for edge in graph["edges"] if edge["type"] == "rule_reference"]
        if decision == "rejected":
            assert not rule_edges
        else:
            assert [edge["data"]["review_status"] for edge in rule_edges] == [decision]
    canonical = service.graph(revision=revision, user_id="admin")["graph"]
    assert canonical["edges"] == []


def test_ontology_generation_job_api_single_flight_and_completion(monkeypatch):
    import asyncio
    import time
    from dbgpt_app.scene.ask_data.ontology.llm_generator import OntologyLLMGenerator

    app = FastAPI()
    app.include_router(ontology_api.router)
    run_count = 0

    async def slow_generate(prompt: str) -> str:
        nonlocal run_count
        await asyncio.sleep(0.08)
        if "输入场景：" in prompt:
            run_count += 1
            return json.dumps(
                {
                    "scene_id": "scene_demo",
                    "domain_id": None,
                    "scene_name": "测试场景",
                    "entities": [
                        {
                            "local_id": "ent_demo",
                            "name": "示例对象",
                            "aliases": [],
                            "definition": "示例业务对象",
                            "business_role": "核心对象",
                            "entity_type": "core_business_object",
                            "bound_fields": ["demo_id"],
                            "evidence": [
                                {
                                    "scene_id": "scene_demo",
                                    "quote": "示例业务对象说明。",
                                    "section": "业务语义说明",
                                }
                            ],
                        }
                    ],
                    "metrics": [],
                    "relations": [],
                    "analysis_capabilities": [],
                    "join_key_candidates": [],
                    "clarification_rules": [],
                    "quality_warnings": [],
                },
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "entities": [
                    {
                        "id": "ent_demo",
                        "name": "示例对象",
                        "aliases": [],
                        "definition": "示例业务对象",
                        "business_analysis_role": "核心对象",
                        "source_scenes": ["scene_demo"],
                        "source_entity_refs": [
                            {"scene_id": "scene_demo", "local_id": "ent_demo"}
                        ],
                        "evidence": [],
                    }
                ],
                "relations": [],
                "metrics": [],
                "metric_relations": [],
                "analysis_dimensions": [],
                "cross_scene_analysis_paths": [],
                "result_analysis_rules": [],
                "clarification_rules": [],
                "unresolved_questions": [],
            },
            ensure_ascii=False,
        )

    service = OntologyLifecycleService(
        InMemoryOntologyRepository(),
        llm_generator=OntologyLLMGenerator(slow_generate),
        generation_mode="llm",
    )
    previous_service = ontology_api.get_ontology_service()
    ontology_api.configure_ontology_service(service)
    demo_md = """---
schema_version: "1"
scene_id: scene_demo
name: 测试场景
data_source: demo
view: demo_view
---
<!-- dataman:document=business-semantics -->
示例业务对象说明。
"""
    demo_snap = Snapshot(
        snapshot_id="snap_demo_1",
        scene_id="scene_demo",
        revision_id="1",
        status=SnapshotStatus.ACTIVE,
        content_hash="sha256:demo",
        source_hashes=SnapshotSourceHashes(
            semantic_hash="sha256:demo_sem",
            schema_hash="sha256:demo_sch",
            knowledge_hash="sha256:demo_kb",
        ),
        routing_projection={"name": "测试场景"},
        runtime_config={"documents": {"semantic_md": demo_md}},
    )
    monkeypatch.setattr(
        ontology_api,
        "_authorized_scene_sources",
        lambda _principal: [{"snapshot": demo_snap, "semantic_md": demo_md}],
    )
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="admin", roles=frozenset({"admin"})
    )
    try:
        with TestClient(app) as client:
            first = client.post(
                "/api/v1/ask-data/ontology/draft/generation-jobs",
                json={"strategy": "incremental"},
            )
            assert first.status_code == 200
            job1 = first.json()["data"]
            assert job1["status"] == "running"
            assert job1["reused_existing"] is False

            second = client.post(
                "/api/v1/ask-data/ontology/draft/generation-jobs",
                json={"strategy": "incremental"},
            )
            assert second.status_code == 200
            job2 = second.json()["data"]
            assert job2["job_id"] == job1["job_id"]
            assert job2["reused_existing"] is True

            final_job = job1
            for _ in range(40):
                polled = client.get(
                    f"/api/v1/ask-data/ontology/draft/generation-jobs/{job1['job_id']}"
                )
                assert polled.status_code == 200
                final_job = polled.json()["data"]
                if final_job["status"] in {"succeeded", "failed"}:
                    break
                time.sleep(0.05)

            assert final_job["status"] == "succeeded"
            assert final_job["result"]["revision"]["markdown"]
            assert "示例对象" in final_job["result"]["revision"]["markdown"]
            assert run_count == 1

            current = client.get("/api/v1/ask-data/ontology/draft/generation-jobs/current")
            assert current.status_code == 200
            assert current.json()["data"]["job_id"] == job1["job_id"]
    finally:
        ontology_api.configure_ontology_service(previous_service)


def test_deleting_active_scene_deactivates_snapshot_and_notifies_ontology():
    app = FastAPI()
    app.include_router(scenes_api.router)
    app.include_router(ontology_api.router)
    ontology_service = OntologyLifecycleService(InMemoryOntologyRepository())
    previous_ontology_service = ontology_api.get_ontology_service()
    previous_scene_state = {
        "repository": scenes_api._repository,
        "service": scenes_api._service,
        "snapshot_service": scenes_api._snapshot_service,
        "publish_service": scenes_api._publish_service,
        "run_service": scenes_api._run_service,
        "router_agent": scenes_api._router_agent,
        "audit_repository": scenes_api._audit_repository,
        "authorizer": scenes_api._authorizer,
        "idempotency_repository": scenes_api._idempotency_repository,
        "principal_resolver": scenes_api._principal_resolver,
    }
    semantic_md = """---
schema_version: "1"
scene_id: scene_to_delete
name: 待删除场景
description: 删除联动测试场景
data_source: dataman_data
view: sync.demo_view
---
<!-- dataman:document=business-semantics -->
测试场景。
"""
    scene_repository = InMemorySceneRepository()
    snapshot_service = InMemorySnapshotService()
    _, revision = scene_repository.create_scene(
        scene_id="scene_to_delete",
        name="待删除场景",
        description="删除联动测试场景",
        data_source_name="dataman_data",
        view_name="sync.demo_view",
        semantic_md=semantic_md,
        created_by="admin",
    )
    scene_repository.save_revision(
        revision.model_copy(update={"status": RevisionStatus.READY})
    )
    snapshot = Snapshot(
        snapshot_id="snap_delete_v1",
        scene_id="scene_to_delete",
        revision_id="1",
        status=SnapshotStatus.READY,
        content_hash="sha256:del",
        source_hashes=SnapshotSourceHashes(
            semantic_hash="sha256:del_sem",
            schema_hash="sha256:del_sch",
            knowledge_hash="sha256:del_kb",
        ),
        routing_projection={"name": "待删除场景"},
        runtime_config={"documents": {"semantic_md": semantic_md}},
    )
    snapshot_service.save_ready(snapshot)
    active = snapshot_service.activate(snapshot.snapshot_id)
    scene_repository.activate("scene_to_delete", 1, active)

    ontology_api.configure_ontology_service(ontology_service)
    scenes_api.configure_ask_data_services(
        repository=scene_repository,
        snapshot_service=snapshot_service,
        run_service=None,
    )
    admin = AskDataPrincipal(user_id="admin", roles=frozenset({"admin"}))
    app.dependency_overrides[ontology_api.get_principal] = lambda: admin
    app.dependency_overrides[scenes_api.get_principal] = lambda: admin
    try:
        client = TestClient(app)
        # Generate initial draft bound to scene_to_delete
        draft_rev = client.get("/api/v1/ask-data/ontology/draft").json()["data"]["revision"]
        gen = client.post(
            "/api/v1/ask-data/ontology/draft/from-active-scenes",
            json={"expected_revision": draft_rev, "apply": True, "mode": "rules"},
        )
        assert gen.status_code == 200
        assert len(client.get("/api/v1/ask-data/ontology").json()["data"]["source_scenes"]) == 1

        # Directly DELETE the active scene (without clicking disable first!)
        deleted = client.delete("/api/v1/ask-data/scenes/scene_to_delete")
        assert deleted.status_code == 200
        assert snapshot_service.active("scene_to_delete") is None
        assert snapshot_service.active_snapshots() == []

        # Ontology immediately sees source_scenes empty and detects scene_to_delete as removed!
        overview = client.get("/api/v1/ask-data/ontology").json()["data"]
        assert overview["source_scenes"] == []
        diff = client.post(
            "/api/v1/ask-data/ontology/draft/from-active-scenes",
            json={"expected_revision": draft_rev, "apply": False},
        ).json()["data"]
        assert diff["pending_count"] == 1
        assert diff["changes"][0]["scene_id"] == "scene_to_delete"
        assert diff["changes"][0]["kind"] == "removed"
    finally:
        ontology_api.configure_ontology_service(previous_ontology_service)
        scenes_api._repository = previous_scene_state["repository"]
        scenes_api._service = previous_scene_state["service"]
        scenes_api._snapshot_service = previous_scene_state["snapshot_service"]
        scenes_api._publish_service = previous_scene_state["publish_service"]
        scenes_api._run_service = previous_scene_state["run_service"]
        scenes_api._router_agent = previous_scene_state["router_agent"]
        scenes_api._audit_repository = previous_scene_state["audit_repository"]
        scenes_api._authorizer = previous_scene_state["authorizer"]
        scenes_api._idempotency_repository = previous_scene_state["idempotency_repository"]
        scenes_api._principal_resolver = previous_scene_state["principal_resolver"]


def test_batch_review_api_confirms_metrics_and_skips_incomplete_bridge(monkeypatch):
    app = FastAPI()
    app.include_router(ontology_api.router)
    service = OntologyLifecycleService(InMemoryOntologyRepository())
    previous_service = ontology_api.get_ontology_service()
    ontology_api.configure_ontology_service(service)
    monkeypatch.setattr(ontology_api, "_authorized_scene_sources", lambda _p: [])
    app.dependency_overrides[ontology_api.get_principal] = lambda: AskDataPrincipal(
        user_id="admin", roles=frozenset({"admin"})
    )
    try:
        client = TestClient(app)
        draft = client.get("/api/v1/ask-data/ontology/draft").json()["data"]
        rev = draft["revision"]
        md = (
            draft["markdown"]
            + """
## 业务实体

| ID | 名称 | 别名 | 定义 |
| --- | --- | --- | --- |
| ent_a | 实体A |  | 实体A |

## 指标

| ID | 名称 | 所属实体 | 单位 | 计算公式 | 来源场景 |
| --- | --- | --- | --- | --- | --- |
| m_one | 指标一 | ent_a | 个 |  |  |
| m_two | 指标二 | ent_a | 个 |  |  |

## 跨场景分析路径

| ID | 状态 | 分析主题 | 涉及场景 |
| --- | --- | --- | --- |
| path_incomplete | candidate | 未补齐桥接 | scene_a、scene_b |
"""
        )
        assert client.put(
            "/api/v1/ask-data/ontology/draft",
            json={"markdown": md, "expected_revision": rev},
        ).status_code == 200
        state = client.get(f"/api/v1/ask-data/ontology/revisions/{rev}/reviews").json()["data"]
        required_items = [item for item in state["items"] if item["required"]]
        assert len(required_items) == 3

        batch = client.post(
            f"/api/v1/ask-data/ontology/revisions/{rev}/reviews/batch",
            json={
                "items": [
                    {
                        "target_type": item["target_type"],
                        "target_id": item["target_id"],
                        "expected_fingerprint": item["fingerprint"],
                    }
                    for item in required_items
                ],
                "decision": "confirmed",
                "comment": "批量确认",
            },
        )
        assert batch.status_code == 200
        data = batch.json()["data"]
        assert data["reviewed_count"] == 2
        assert len(data["skipped"]) == 1
        assert data["skipped"][0]["target_id"] == "path_incomplete"
        assert data["review_state"]["confirmed_required_count"] == 2
        assert data["review_state"]["pending_count"] == 1
    finally:
        ontology_api.configure_ontology_service(previous_service)
