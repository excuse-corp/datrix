"""Unit tests for dual-channel post-query Ontology retrieval, alias matching, and staged rendering."""

from __future__ import annotations

import json
from types import SimpleNamespace

from dbgpt_app.openapi.api_v1.react_finalization import build_react_final_answer_request
from dbgpt_app.openapi.api_v1.tools.ask_data import (
    _encode_main_agent_result,
    _prepare_agent_observation_evidence,
)
from dbgpt_app.scene.ask_data.ontology.context import (
    relevant_ontology_projection,
    render_main_agent_ontology_context,
)
from dbgpt_app.scene.ask_data.ontology.graph_model import normalize_ontology_graph
from dbgpt_app.scene.ask_data.ontology.llm_renderer import (
    render_ontology_markdown_from_synthesis,
)
from dbgpt_app.scene.ask_data.ontology.llm_schemas import (
    Evidence,
    GlobalEntity,
    GlobalOntologySynthesis,
    ResultAnalysisRule,
)
from dbgpt_app.scene.ask_data.ontology.markdown import (
    OntologyMarkdownParser,
    build_prompt_projection,
    extract_analysis_rule_scope,
)
from dbgpt_app.scene.ask_data.ontology.neo4j_reader import (
    Neo4jOntologyReader,
    _GRAPH_EDGE_TYPES,
    _GRAPH_NODE_TYPES,
    _edge,
    _node,
)
from dbgpt_app.scene.ask_data.ontology.neo4j_store import (
    Neo4jOntologyConfig,
    Neo4jOntologyStore,
)
from dbgpt_app.scene.ask_data.ontology.schemas import OntologyGraph, OntologySnapshot


def _build_two_scene_snapshot() -> OntologySnapshot:
    md = """# 企业业务本体

## 业务实体

| ID | 领域 | 名称 | 别名 | 定义 | 业务分析角色 | 来源场景 | 映射字段 | 证据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ent_project | | 信息化项目 | 项目 | 一行一个项目记录 | 主对象 | scene_proj | scene_proj.project_id | scene_proj: 项目主表 |
| ent_contact | | 项目联系人/执行人 | 实施人、跟进人 | 项目跟进人 | 人员维度 | scene_proj | scene_proj.project_contact | scene_proj: 联系人 |
| ent_contract | | 项目合同摘要 | 合同摘要 | 合同金额与已付摘要 | 金额摘要 | scene_proj | scene_proj.project_contract_amount、scene_proj.contract_paid_amount | scene_proj: 合同摘要 |
| ent_supplier | | 中标单位/合同乙方 | 供应商、承建商 | 中标与乙方摘要 | 供应商 | scene_proj | scene_proj.winning_bidder | scene_proj: 供应商 |
| ent_proj_status | | 项目状态 | | 真实完结状态 | 状态 | scene_proj | scene_proj.status | scene_proj: 项目状态 |
| ent_vm | | 虚拟机 | | 一行一台虚拟机 | 主对象 | scene_vm | scene_vm.vm_id | scene_vm: 虚拟机 |
| ent_vm_status | | 虚拟机电源状态 | 开关机状态 | 电源开关 | 状态 | scene_vm | scene_vm.status | scene_vm: 电源状态 |
| ent_snapshot_time | | 快照导入时间 | | 快照批次时间 | 时点 | scene_vm | scene_vm.imported_at | scene_vm: 非实时 |

## 实体关系

| ID | 主体 | 关系 | 客体 | 基数 | 分析含义 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
| rel_1 | ent_project | 有联系人 | ent_contact | N:1 | 谁跟进项目 | |
| rel_2 | ent_project | 有合同摘要 | ent_contract | 1:1 | 合同付款摘要 | |
| rel_3 | ent_project | 有中标方 | ent_supplier | N:1 | 供应商分布 | |
| rel_4 | ent_project | 有状态 | ent_proj_status | N:1 | 完结状态 | |
| rel_5 | ent_vm | 有电源状态 | ent_vm_status | N:1 | 开/关机状态 | |

## 分析维度

| 维度 | 适用实体 | 适用指标 | 分析用途 | 注意事项 |
| --- | --- | --- | --- | --- |
| 项目联系人 | ent_project、ent_contact | | 看个人负载 | 默认按联系人口径，不替换负责人 |
| 供应商 | ent_project、ent_supplier | | 看供应商集中度 | 仅作摘要口径，非完整供应商台账 |
| 经费年份 | ent_project | | 按年份看投入 | 必须使用 funding_year，不要使用 funding_type_year |

## 查询结果分析规则

| 类型 | 触发条件 | 触发词 | 适用实体 | 适用指标 | 分析指导 |
| --- | --- | --- | --- | --- | --- |
| 计算避坑 | 合同金额或已付金额存在空值 | 预算、合同金额、执行率 | ent_project、ent_contract | | 空值视为缺失不按 0 处理；报告非空率；勿直接用已付/预算算执行率。 |
| 口径护栏 | 查询涉及供应商或承建商 | 供应商、承建商、乙方 | ent_project、ent_supplier | | 仅作为项目库摘要口径，不认定为严格财务合同乙方。 |
| 口径护栏 | 用户问实时状态或当前在线情况 | 实时状态、当前在线、在线情况 | ent_vm、ent_snapshot_time | | 数据为快照导入时点而非实时在线数据。 |
| 跨场景边界 | 要求将信息化项目与虚拟机关联统计 | 项目关联虚拟机 | ent_project、ent_vm | | 两场景无业务关联键，禁止按名称猜测关联。 |
"""
    compilation = OntologyMarkdownParser().compile(md)
    assert compilation.valid, compilation.issues
    manifest = normalize_ontology_graph(
        compilation.graph.model_dump(mode="json"),
        snapshot_id="onto_test_v4",
        ontology_id="global_business",
        revision=4,
    )
    nodes = [_node(item["properties"]) for item in manifest["nodes"]]
    edges = [
        _edge({**item["properties"], "source_id": item["source_id"], "target_id": item["target_id"]})
        for item in manifest["relationships"]
    ]
    graph = {
        "nodes": [n for n in nodes if n["type"] in _GRAPH_NODE_TYPES],
        "edges": [e for e in edges if e["type"] in _GRAPH_EDGE_TYPES],
    }
    return OntologySnapshot(
        snapshot_id="onto_test_v4",
        ontology_id="global_business",
        revision=4,
        status="active",
        content_hash="sha256:test",
        graph_json=graph,
        prompt_projection_json=build_prompt_projection(OntologyGraph.model_validate(graph)),
    )


def test_markdown_and_renderer_round_trip_bound_fields_and_rule_table():
    synthesis = GlobalOntologySynthesis(
        entities=[
            GlobalEntity(
                id="ent_supplier",
                name="供应商",
                aliases=["承建商", "中标单位"],
                definition="项目供应商",
                business_analysis_role="供应商分析",
                source_scenes=["scene_proj"],
                bound_fields=["scene_proj.winning_bidder", "scene_proj.contract_party_b"],
                evidence=[Evidence(scene_id="scene_proj", quote="中标单位 winning_bidder")],
            )
        ],
        result_analysis_rules=[
            ResultAnalysisRule(
                id="r1",
                rule_type="calculation_hygiene",
                trigger="金额列存在空值",
                trigger_keywords=["预算", "合同金额"],
                guidance="空值不按 0 处理。",
                applies_to_entities=["ent_supplier"],
            )
        ],
    )
    rendered = render_ontology_markdown_from_synthesis(synthesis, revision=4)
    assert "映射字段" in rendered
    assert "| 类型 | 触发条件 | 触发词 | 适用实体 | 适用指标 | 分析指导 |" in rendered
    compilation = OntologyMarkdownParser().compile(rendered)
    assert compilation.valid, compilation.issues

    ent = next(n for n in compilation.graph.nodes if n.id == "ent_supplier")
    assert ent.data["bound_fields"] == [
        "scene_proj.winning_bidder",
        "scene_proj.contract_party_b",
    ]
    rule = next(n for n in compilation.graph.nodes if n.type == "analysis_rule")
    assert rule.data["rule_type"] == "calculation_hygiene"
    assert rule.data["applies_to_entities"] == ["ent_supplier"]
    assert rule.data["trigger_keywords"] == ["预算", "合同金额"]


def test_extract_analysis_rule_scope_handles_legacy_rev3_suffix():
    text = "空值不按 0 处理。（适用实体：ent_a、ent_b；适用指标：、、）"
    cleaned, entities, metrics = extract_analysis_rule_scope(text)
    assert cleaned == "空值不按 0 处理。"
    assert entities == ["ent_a", "ent_b"]
    assert metrics == []


def test_graph_model_materializes_applies_to_entity_edges_and_derived_scenes():
    snapshot = _build_two_scene_snapshot()
    manifest = normalize_ontology_graph(
        snapshot.graph_json,
        snapshot_id="onto_m",
        ontology_id="global_business",
        revision=4,
    )
    applies_edges = [
        r for r in manifest["relationships"] if r["properties"]["relation_type"] == "applies_to_entity"
    ]
    assert len(applies_edges) >= 6
    rule_nodes = {
        n["object_id"]: n["properties"]
        for n in manifest["nodes"]
        if n["properties"]["object_type"] == "analysis_rule"
    }
    assert rule_nodes["analysis_rule_1"]["source_scene_ids"] == ["scene_proj"]
    assert rule_nodes["analysis_rule_4"]["source_scene_ids"] == ["scene_proj", "scene_vm"]


def test_same_column_name_in_two_scenes_disambiguates_by_scene_id():
    snapshot = _build_two_scene_snapshot()
    proj = relevant_ontology_projection(
        snapshot,
        "查看项目状态",
        scene_ids=["scene_proj"],
        result_columns=[{"scene_id": "scene_proj", "key": "status", "source_field": "status", "type": "dimension"}],
    )
    entity_ids = {e["id"] for e in proj["entities"]}
    assert "ent_proj_status" in entity_ids
    assert "ent_vm_status" not in entity_ids


def test_narrow_query_has_zero_anchoring_bias_in_stage1_and_stage3():
    snapshot = _build_two_scene_snapshot()
    cols = [{"scene_id": "scene_proj", "key": "project_contact", "source_field": "project_contact", "type": "dimension"}]
    proj = relevant_ontology_projection(
        snapshot,
        "谁在跟进这些项目",
        scene_ids=["scene_proj"],
        result_columns=cols,
    )
    rule_ids = {r["id"] for r in proj["result_analysis_rules"]}
    assert rule_ids == set()

    plan_text = render_main_agent_ontology_context(
        snapshot, "谁在跟进这些项目", scene_ids=["scene_proj"], result_columns=cols, stage="plan"
    )
    assert "建议分析维度" not in plan_text
    assert "合同金额" not in plan_text
    assert "供应商" not in plan_text
    assert "funding_year" not in plan_text
    assert "默认按联系人口径" in plan_text

    analyze_text = render_main_agent_ontology_context(
        snapshot, "谁在跟进这些项目", scene_ids=["scene_proj"], result_columns=cols, stage="analyze"
    )
    assert "### 业务对象与关系" in analyze_text
    assert "项目联系人/执行人" in analyze_text
    assert "合同金额" not in analyze_text
    assert "虚拟机" not in analyze_text


def test_reverse_chinese_alias_and_intent_trigger_work_without_generic_noise():
    snapshot = _build_two_scene_snapshot()
    # Alias "承建商" in question matches ent_supplier and its rule even if winning_bidder isn't returned
    proj = relevant_ontology_projection(
        snapshot,
        "帮我看一下主要承建商的分布情况",
        scene_ids=["scene_proj"],
        result_columns=[{"scene_id": "scene_proj", "key": "project_id", "source_field": "project_id", "type": "dimension"}],
    )
    assert "ent_supplier" in proj["matched_aliases"]
    assert "承建商" in proj["matched_aliases"]["ent_supplier"]
    analyze_text = render_main_agent_ontology_context(
        snapshot,
        "帮我看一下主要承建商的分布情况",
        scene_ids=["scene_proj"],
        result_columns=[{"scene_id": "scene_proj", "key": "project_id", "source_field": "project_id", "type": "dimension"}],
        stage="analyze",
    )
    assert "命中别名：承建商" in analyze_text
    assert "不认定为严格财务合同乙方" in analyze_text

    # Intent trigger "当前在线" activates VM snapshot guardrail
    vm_analyze = render_main_agent_ontology_context(
        snapshot,
        "当前在线虚拟机情况",
        scene_ids=["scene_vm"],
        result_columns=[{"scene_id": "scene_vm", "key": "status", "source_field": "status", "type": "dimension"}],
        stage="analyze",
    )
    assert "快照导入时点而非实时在线数据" in vm_analyze
    assert "两场景无业务关联键" not in vm_analyze


def test_neo4j_reader_dual_channel_recalls_entities_and_rules_when_no_metrics():
    class _FakeSession:
        def __init__(self):
            self.queries = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def run(self, query, **params):
            self.queries.append((query, params))
            if "MATCH (s:OntologySnapshot" in query:
                return SimpleNamespace(
                    single=lambda: {
                        "snapshot_id": "onto_v3",
                        "ontology_id": "global_business",
                        "revision": 3,
                        "status": "active",
                        "content_hash": "sha256:v3",
                        "compiler_version": "2",
                        "source_scene_snapshots_json": "[]",
                    }
                )
            if "DECLARES_BINDING" in query:
                return []  # Zero metrics matched
            if "scene.object_type = 'scene'" in query:
                return [{"scene": {"object_id": "scene_proj", "object_type": "scene", "name": "项目场景"}}]
            if "object_type: 'entity'" in query:
                return [
                    {
                        "entity": {
                            "object_id": "ent_contract",
                            "object_type": "entity",
                            "name": "合同摘要",
                            "source_scene_ids": ["scene_proj"],
                            "bound_fields": ["scene_proj.project_contract_amount"],
                            "data_json": "{}",
                        }
                    }
                ]
            if "RELATED_TO" in query:
                return []
            if "analysis_dimension" in query:
                return [
                    {
                        "node": {
                            "object_id": "analysis_rule_1",
                            "object_type": "analysis_rule",
                            "name": "金额空值规则",
                            "description": "空值不按 0 处理",
                            "source_scene_ids": ["scene_proj"],
                            "data_json": json.dumps(
                                {
                                    "trigger": "合同金额空值",
                                    "guidance": "空值不按 0 处理",
                                    "applies_to_entities": ["ent_contract"],
                                },
                                ensure_ascii=False,
                            ),
                        }
                    }
                ]
            return []

    class _FakeDriver:
        def __init__(self):
            self.sess = _FakeSession()

        def session(self, database=None):
            return self.sess

    store = Neo4jOntologyStore(
        Neo4jOntologyConfig(enabled=True, uri="bolt://unused", username="neo4j", password="x", database="neo4j")
    )
    driver = _FakeDriver()
    store._get_driver = lambda: driver  # type: ignore[method-assign]

    snap = Neo4jOntologyReader(store).read_snapshot(
        "onto_v3",
        scene_ids=["scene_proj"],
        semantic_keys=["project_contract_amount"],
        authorized_scene_ids=["scene_proj"],
    )
    node_ids = {n["id"] for n in snap.graph_json["nodes"]}
    assert {"scene_proj", "ent_contract", "analysis_rule_1"} <= node_ids
    ent = next(n for n in snap.graph_json["nodes"] if n["id"] == "ent_contract")
    assert ent["data"]["bound_fields"] == ["scene_proj.project_contract_amount"]


def test_ask_data_observation_uses_plan_view_while_finalization_keeps_analyze_view():
    evidence = {
        "status": "succeeded",
        "query_id": "qry_1",
        "call_id": "call_1",
        "question": "项目情况",
        "ontology_context_for_analysis": "FULL_ANALYZE_STAGE3_VIEW",
        "_ontology_context_for_planning": "SLIM_PLAN_STAGE1_VIEW",
        "scenes": [
            {
                "scene_id": "scene_proj",
                "status": "succeeded",
                "row_count": 50,
                "is_aggregated": False,
                "dataset_file": {"file_name": "a.csv", "file_path": "/tmp/a.csv"},
                "columns": [{"key": "project_name"}],
                "rows": [{"project_name": f"P{i}"} for i in range(50)],
            }
        ],
    }

    obs = _prepare_agent_observation_evidence(evidence)
    assert obs["ontology_context_for_analysis"] == "SLIM_PLAN_STAGE1_VIEW"
    assert "_ontology_context_for_planning" not in obs

    encoded = json.loads(_encode_main_agent_result(evidence, max_result_tokens=None))
    assert "_ontology_context_for_planning" not in encoded
    assert encoded["ontology_context_for_analysis"] == "FULL_ANALYZE_STAGE3_VIEW"

    req = build_react_final_answer_request(
        model="selected",
        user_request="项目情况",
        answer_draft=None,
        history_steps=[],
        ask_data_evidence=[evidence],
    )
    payload = json.loads(req.messages[-1].content)
    assert payload["ontology_context_for_analysis"] == [
        {"query_id": "qry_1", "context": "FULL_ANALYZE_STAGE3_VIEW"}
    ]
    assert "_ontology_context_for_planning" not in json.dumps(payload, ensure_ascii=False)
