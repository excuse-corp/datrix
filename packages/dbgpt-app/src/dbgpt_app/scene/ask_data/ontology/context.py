"""Bounded global-Ontology context for the main Agent only."""

from __future__ import annotations

import re
from typing import Any, Literal

from .markdown import extract_analysis_rule_scope
from .schemas import OntologySnapshot

OntologyStage = Literal["plan", "analyze"]

_GENERIC_ALIAS_STOPWORDS = {
    "项目",
    "数据",
    "状态",
    "情况",
    "信息",
    "字段",
    "记录",
    "名称",
    "类型",
    "部门",
    "人员",
    "时间",
    "日期",
    "平台",
    "台账",
    "摘要",
    "汇总",
    "明细",
    "清单",
    "金额",
    "数量",
    "列表",
    "指标",
    "维度",
    "场景",
    "对象",
    "分析",
    "查询",
    "统计",
    "结果",
}

_BACKTICK_FIELD_RE = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`")
_SNAKE_FIELD_RE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
_NON_FIELD_PREFIXES = (
    "scene_",
    "ent_",
    "snap_",
    "onto_",
    "analysis_",
    "clarification_",
    "metric_",
)

# Bilingual hints used strictly to connect physical column names to
# trigger concepts when a legacy rule (e.g. Rev 3) lacks explicit bound_fields.
_COLUMN_CONCEPT_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("budget", ("预算",)),
    ("contract", ("合同",)),
    ("paid", ("已付", "付款", "支付")),
    ("cpu", ("cpu",)),
    ("memory", ("内存",)),
    ("provisioned", ("存储", "置备")),
    ("used_space", ("存储", "已用")),
    ("health", ("健康", "告警", "异常")),
    ("power", ("电源", "关机", "开机")),
    ("imported_at", ("快照", "导入", "实时")),
    ("funding_year", ("经费年份", "年份", "年度")),
    ("funding_type_year", ("经费年份", "年份", "年度", "funding_type_year")),
    ("bidder", ("中标", "供应商")),
    ("party_b", ("乙方", "供应商")),
    ("department", ("部门",)),
    ("project_status", ("项目状态", "完结", "结束", "进行中")),
    ("project_phase", ("项目阶段", "阶段", "完结", "结束")),
)

_PLAN_CALCULATION_RULE_HINTS = (
    "空值",
    "按 0",
    "按0",
    "执行率",
    "千分位",
    "单位",
    "funding_type_year",
    "funding_year",
    "不能单独",
    "不要直接",
    "不自动按",
    "非零",
    "归并",
    "异常",
)


def relevant_ontology_projection(
    snapshot: OntologySnapshot,
    question: str | None = None,
    *,
    max_nodes: int = 24,
    scene_ids: list[str] | None = None,
    authorized_scene_ids: list[str] | None = None,
    is_platform_admin: bool = True,
    result_columns: list[dict[str, Any]] | None = None,
    result_lineage: list[dict[str, Any]] | None = None,
    result_profiles: list[dict[str, Any]] | None = None,
    retrieval_source: str | None = None,
) -> dict[str, Any]:
    """Select a small, column-and-alias-grounded subgraph; never expose scene Markdown or SQL."""
    graph = snapshot.graph_json
    prompt_projection = snapshot.prompt_projection_json or {}
    nodes = list(graph.get("nodes", []))
    edges = list(graph.get("edges", []))
    authorized = {str(item) for item in (authorized_scene_ids or []) if str(item)}

    # Build node-id -> source_scenes map first so dimensions/rules inherit scene scope
    # from their referenced entities/metrics when legacy snapshots omit source_scenes.
    raw_entity_scenes: dict[str, set[str]] = {}
    for raw_node in nodes:
        nid = str(raw_node.get("id") or "")
        if nid:
            s = _extract_direct_source_scenes(raw_node)
            if s:
                raw_entity_scenes[nid] = s
    for raw_ent in prompt_projection.get("entities", []) or []:
        nid = str(raw_ent.get("id") or "")
        if nid:
            s = _extract_direct_source_scenes(raw_ent)
            if s:
                raw_entity_scenes.setdefault(nid, set()).update(s)

    def source_scenes(item: dict[str, Any]) -> set[str]:
        values = _extract_direct_source_scenes(item)
        if values:
            return values
        data = item.get("data", {}) or {}
        item_type = str(item.get("type") or "")
        target_ids: list[str] = []
        for key in (
            "applicable_entities",
            "applicable_metrics",
            "applies_to_entities",
            "applies_to_metrics",
        ):
            target_ids.extend(str(v) for v in (data.get(key) or []) if v)
        if not target_ids and (
            item_type == "analysis_rule"
            or "trigger" in data
            or "guidance" in data
        ):
            _, parsed_e, parsed_m = extract_analysis_rule_scope(
                str(data.get("guidance") or item.get("description") or "")
            )
            target_ids.extend(parsed_e)
            target_ids.extend(parsed_m)
        for tid in target_ids:
            values.update(raw_entity_scenes.get(tid, set()))
        return values

    def source_is_visible(item: dict[str, Any]) -> bool:
        if is_platform_admin:
            return True
        sources = source_scenes(item)
        if not sources and str(item.get("id") or "") in authorized:
            sources.add(str(item["id"]))
        return bool(sources) and sources.issubset(authorized)

    if authorized_scene_ids is not None and not is_platform_admin:
        nodes = [node for node in nodes if source_is_visible(node)]
        visible_node_ids = {str(node.get("id")) for node in nodes}
        nodes_by_id = {str(node.get("id")): node for node in nodes}

        def edge_is_visible(edge: dict[str, Any]) -> bool:
            edge_sources = source_scenes(edge)
            if edge_sources:
                return edge_sources.issubset(authorized)
            source_node = nodes_by_id.get(str(edge.get("source")))
            target_node = nodes_by_id.get(str(edge.get("target")))
            if source_node is None or target_node is None:
                return False
            endpoint_sources = source_scenes(source_node) | source_scenes(target_node)
            return bool(endpoint_sources) and endpoint_sources.issubset(authorized)

        scene_nodes = {
            str(node.get("id")) for node in nodes if node.get("type") == "scene"
        }
        edges = [
            edge
            for edge in edges
            if edge.get("source") in visible_node_ids
            and edge.get("target") in visible_node_ids
            and edge_is_visible(edge)
            and not (
                edge.get("type") == "cross_scene_join"
                and (
                    not (edge.get("data") or {}).get("scenes")
                    or not set((edge.get("data") or {}).get("scenes", [])).issubset(
                        authorized
                    )
                )
            )
            and not (
                edge.get("type") == "scene_binding"
                and edge.get("source") not in scene_nodes
                and edge.get("target") not in scene_nodes
            )
        ]
        prompt_projection = {
            **prompt_projection,
            **{
                key: [
                    item
                    for item in prompt_projection.get(key, [])
                    if source_is_visible(item)
                ]
                for key in (
                    "entities",
                    "metrics",
                    "analysis_dimensions",
                    "metric_relations",
                    "cross_scene_analysis_paths",
                    "result_analysis_rules",
                )
            },
            "edges": [
                edge
                for edge in prompt_projection.get("edges", [])
                if edge.get("source") in visible_node_ids
                and edge.get("target") in visible_node_ids
                and edge_is_visible(edge)
            ],
        }
        prompt_projection["cross_scene_analysis_paths"] = [
            item
            for item in prompt_projection.get("cross_scene_analysis_paths", [])
            if (item.get("data") or {}).get("scenes")
            and set((item.get("data") or {}).get("scenes", [])).issubset(authorized)
        ]

    selected_scene_ids = {str(item) for item in (scene_ids or []) if str(item)}

    def confirmed_bridge_is_in_scope(item: dict[str, Any]) -> bool:
        data = item.get("data", {}) or {}
        bridge_scenes = {str(value) for value in (data.get("scenes") or []) if value}
        if data.get("status") != "confirmed" or not selected_scene_ids:
            return False
        if item.get("type") == "cross_scene_join":
            return len(bridge_scenes) == 2 and bridge_scenes.issubset(selected_scene_ids)
        return len(bridge_scenes) >= 2 and len(bridge_scenes & selected_scene_ids) >= 2

    column_keys = {
        str(column.get("key"))
        for column in (result_columns or [])
        if isinstance(column, dict) and column.get("key")
    }
    column_pairs, column_field_names = _extract_column_field_anchors(
        result_columns or [], result_lineage or []
    )
    column_concepts = _derive_column_concepts(column_field_names, result_columns or [])

    normalized_profiles = [
        {
            "scene_id": str(profile.get("scene_id") or ""),
            "scene_snapshot_id": str(profile.get("scene_snapshot_id") or ""),
            "grain": _display_values(profile.get("grain")),
            "grain_semantic_keys": _display_values(profile.get("grain_semantic_keys")),
            "time_grain": profile.get("time_grain"),
            "time_basis": profile.get("time_basis"),
            "time_range": profile.get("time_range"),
        }
        for profile in (result_profiles or [])
        if isinstance(profile, dict) and profile.get("scene_id")
    ]
    profiles_by_scene = {
        profile["scene_id"]: profile for profile in normalized_profiles
    }
    metric_result_scenes = {
        str(column.get("scene_id"))
        for column in (result_columns or [])
        if isinstance(column, dict)
        and column.get("scene_id")
        and column.get("key")
        and str(column.get("type") or "").lower() == "metric"
    }

    def bridge_is_aligned(item: dict[str, Any]) -> bool:
        if not confirmed_bridge_is_in_scope(item):
            return False
        data = item.get("data", {}) or {}
        relation_type = str(data.get("relation_type") or "").strip()
        bridge_scenes = [str(value) for value in (data.get("scenes") or []) if value]
        if relation_type == "not_comparable":
            return len(set(bridge_scenes) & selected_scene_ids) >= 2
        if len(bridge_scenes) == 2:
            if not set(bridge_scenes).issubset(metric_result_scenes):
                return False
            profiles = [profiles_by_scene.get(scene) for scene in bridge_scenes]
            if any(profile is None for profile in profiles):
                return False
            expected_time_bases = [
                str(data.get("left_time_basis") or "").strip(),
                str(data.get("right_time_basis") or "").strip(),
            ]
            if not all(expected_time_bases) or any(
                str(profile.get("time_basis") or "").strip() != expected
                for profile, expected in zip(profiles, expected_time_bases)
            ):
                return False
        else:
            active_scenes = [
                scene for scene in bridge_scenes if scene in metric_result_scenes
            ]
            if len(active_scenes) < 2:
                return False
            profiles = [profiles_by_scene.get(scene) for scene in active_scenes]
            if any(profile is None for profile in profiles):
                return False
            declared_bases = _declared_time_bases(
                data.get("left_time_basis"), data.get("right_time_basis")
            )
            if not declared_bases or any(
                str(profile.get("time_basis") or "").strip() not in declared_bases
                for profile in profiles
            ):
                return False
        time_grains = {profile.get("time_grain") for profile in profiles}
        if len(time_grains) != 1 or not next(iter(time_grains)):
            return False
        time_ranges = {
            _time_range_signature(profile.get("time_range")) for profile in profiles
        }
        if len(time_ranges) != 1 or not next(iter(time_ranges)):
            return False
        grains = [
            frozenset(profile.get("grain_semantic_keys") or profile.get("grain") or [])
            for profile in profiles
        ]
        return bool(grains and grains[0] and all(g == grains[0] for g in grains))

    edges = [
        edge
        for edge in edges
        if edge.get("type") != "cross_scene_join" or bridge_is_aligned(edge)
    ]
    nodes = [
        node
        for node in nodes
        if node.get("type") != "analysis_path" or bridge_is_aligned(node)
    ]
    prompt_projection = {
        **prompt_projection,
        "cross_scene_analysis_paths": [
            item
            for item in prompt_projection.get("cross_scene_analysis_paths", [])
            if bridge_is_aligned(item)
        ],
        "edges": [
            edge
            for edge in prompt_projection.get("edges", [])
            if edge.get("type") != "cross_scene_join" or bridge_is_aligned(edge)
        ],
    }

    metric_column_keys = {
        str(column.get("key"))
        for column in (result_columns or [])
        if isinstance(column, dict)
        and column.get("key")
        and str(column.get("type") or "").lower() == "metric"
    }
    metric_semantic_keys = {
        str(column.get("semantic_key"))
        for column in (result_columns or [])
        if isinstance(column, dict)
        and column.get("semantic_key")
        and str(column.get("type") or "").lower() == "metric"
    }
    question_text = (question or "").strip().lower()
    terms = set(re.findall(r"[\w\u4e00-\u9fff]{2,}", question_text))
    terms |= {
        str(value).lower()
        for column in (result_columns or [])
        if isinstance(column, dict)
        for value in (
            column.get("key"),
            column.get("semantic_key"),
            column.get("source_field"),
            column.get("label"),
        )
        if value
    }

    # Pre-normalize analysis_rules so legacy Rev 3 snapshots always expose structured scope
    raw_dimensions = list(prompt_projection.get("analysis_dimensions", []) or [])
    raw_rules = [
        _normalize_analysis_rule_item(item)
        for item in (prompt_projection.get("result_analysis_rules", []) or [])
    ]
    all_entities = list(prompt_projection.get("entities", []) or [])
    entity_scenes_lookup = {
        str(ent.get("id") or ""): source_scenes(ent) for ent in all_entities
    }

    # Identify root/hub entities (e.g. ent_informatization_project, ent_virtual_machine)
    # so matching a root entity alone never floods all scene dimensions/rules.
    root_entity_ids = _detect_root_entity_ids(
        all_entities, raw_dimensions, raw_rules, edges, entity_scenes_lookup
    )

    # P0 column-field match & P1 reverse alias match for entities
    entity_p0_scores: dict[str, int] = {}
    entity_p1_aliases: dict[str, list[str]] = {}
    for ent in all_entities:
        eid = str(ent.get("id") or "")
        if not eid:
            continue
        ent_scenes = entity_scenes_lookup.get(eid, set())
        if selected_scene_ids and ent_scenes and not (ent_scenes & selected_scene_ids):
            continue
        p0_hits = _count_entity_field_hits(
            ent, ent_scenes, selected_scene_ids, column_pairs, column_field_names
        )
        if p0_hits > 0:
            entity_p0_scores[eid] = p0_hits * 60
        if question_text:
            alias_hits = _reverse_alias_hits(ent, question_text)
            if alias_hits:
                entity_p1_aliases[eid] = alias_hits

    def score(item: dict[str, Any]) -> int:
        data = item.get("data", {}) or {}
        item_id = str(item.get("id") or "")
        item_type = str(item.get("type") or "")
        score_value = 0
        if item_id in column_keys:
            score_value += 100
        if item_type == "scene" and item_id in selected_scene_ids:
            score_value += 5
        item_scenes = source_scenes(item)
        if selected_scene_ids and item_scenes & selected_scene_ids:
            score_value += 3
        if item_id in entity_p0_scores:
            score_value += entity_p0_scores[item_id]
        if item_id in entity_p1_aliases:
            score_value += 15 * len(entity_p1_aliases[item_id])
        semantic_key = str(data.get("semantic_key") or "")
        if semantic_key and semantic_key in column_keys:
            score_value += 90
        if semantic_key and semantic_key in metric_semantic_keys:
            score_value += 95
        field_ref = str(data.get("field_ref") or "")
        if field_ref and any(
            field_ref == str(lineage.get("field_ref") or "")
            for lineage in (result_lineage or [])
            if isinstance(lineage, dict) and lineage.get("resolved", True)
        ):
            score_value += 110
        if item_id in metric_column_keys:
            score_value += 100
        if not terms:
            return score_value
        haystack = " ".join(
            [
                item_id,
                str(item.get("name", "")),
                " ".join(str(alias) for alias in item.get("aliases", [])),
                str(item.get("description", "")),
                " ".join(str(value) for value in data.values()),
            ]
        ).lower()
        return score_value + sum(1 for term in terms if term in haystack)

    # Channel A: confirmed metric bindings
    metric_bindings = _metric_bindings_for_columns(
        prompt_projection.get("edges", []) or edges,
        selected_scene_ids,
        [
            item
            for item in (result_columns or [])
            if isinstance(item, dict)
            and str(item.get("type") or "").lower() == "metric"
        ],
        result_lineage or [],
    )
    matched_nodes_sorted = sorted(
        (node for node in nodes if score(node) > 0),
        key=lambda node: (-score(node), str(node.get("id") or "")),
    )
    selected_ids = {str(node.get("id")) for node in matched_nodes_sorted[:max_nodes]}

    metrics = _select_projection_items(
        prompt_projection.get("metrics", []),
        selected_ids,
        score,
        limit=max(8, max_nodes // 2),
        preferred_ids=metric_column_keys | metric_bindings,
    )
    metric_ids = {str(item.get("id")) for item in metrics}

    # Channel B: entity selection grounded in P0 column anchors + P1 aliases + metric owners
    metric_owner_entities = {
        str((metric.get("data") or {}).get("entity") or "")
        for metric in metrics
        if (metric.get("data") or {}).get("entity")
    }
    direct_entity_ids = (
        set(entity_p0_scores.keys())
        | set(entity_p1_aliases.keys())
        | metric_owner_entities
    )
    # Include the root entity of each matched scene when any entity or column matched
    # so entity-to-root relations remain connected.
    in_scope_roots = {
        rid
        for rid in root_entity_ids
        if not selected_scene_ids
        or (entity_scenes_lookup.get(rid, set()) & selected_scene_ids)
    }
    entity_candidates: list[tuple[int, str, dict[str, Any]]] = []
    for ent in all_entities:
        eid = str(ent.get("id") or "")
        if not eid:
            continue
        ent_scenes = entity_scenes_lookup.get(eid, set())
        if selected_scene_ids and ent_scenes and not (ent_scenes & selected_scene_ids):
            continue
        if eid in direct_entity_ids:
            priority = (
                entity_p0_scores.get(eid, 0)
                + (20 * len(entity_p1_aliases.get(eid, [])))
                + (50 if eid in metric_owner_entities else 0)
                + score(ent)
            )
            entity_candidates.append((priority, eid, ent))
        elif eid in in_scope_roots and (direct_entity_ids or selected_scene_ids):
            entity_candidates.append((10 + score(ent), eid, ent))
        elif not column_field_names and not selected_scene_ids and score(ent) > 0:
            entity_candidates.append((score(ent), eid, ent))

    entity_candidates.sort(key=lambda pair: (-pair[0], pair[1]))
    entity_limit = max(8, max_nodes // 2)
    entities = [item for _, _, item in entity_candidates[:entity_limit]]
    entity_ids = {str(item.get("id")) for item in entities} | metric_owner_entities
    specific_matched_entity_ids = (direct_entity_ids & entity_ids) - root_entity_ids

    # Ensure selected_ids covers selected entities, metrics, and scenes so relation edges survive
    selected_ids |= entity_ids | metric_ids | (
        selected_scene_ids
        & {str(n.get("id")) for n in nodes if n.get("type") == "scene"}
    )
    node_by_id_all = {str(n.get("id")): n for n in nodes if n.get("id")}
    # Keep all selected entities/metrics/scenes at the front so relation edges stay connected
    priority_node_ids = entity_ids | metric_ids | (
        selected_scene_ids
        & {str(n.get("id")) for n in nodes if n.get("type") == "scene"}
    )
    selected_nodes = sorted(
        (node_by_id_all[nid] for nid in selected_ids if nid in node_by_id_all),
        key=lambda node: (
            -int(str(node.get("id") or "") in priority_node_ids),
            -score(node),
            str(node.get("id") or ""),
        ),
    )[:max_nodes]
    selected_ids = {str(n.get("id")) for n in selected_nodes} | priority_node_ids

    # Precision-filtered analysis dimensions (no root-entity flood)
    scored_dimensions: list[tuple[int, bool, str, dict[str, Any]]] = []
    for dim in raw_dimensions:
        dim_score, has_column_hit = _score_analysis_dimension(
            dim,
            selected_scene_ids=selected_scene_ids,
            specific_matched_entity_ids=specific_matched_entity_ids,
            root_entity_ids=root_entity_ids,
            metric_ids=metric_ids,
            column_field_names=column_field_names,
            column_concepts=column_concepts,
            question_text=question_text,
            entity_scenes_lookup=entity_scenes_lookup,
            source_scenes_fn=source_scenes,
        )
        if dim_score > 0:
            scored_dimensions.append(
                (dim_score, has_column_hit, str(dim.get("id") or ""), dim)
            )
    scored_dimensions.sort(key=lambda item: (-item[0], item[2]))
    analysis_dimensions = [item[3] for item in scored_dimensions[:8]]
    column_matched_dimension_ids = {
        item[2] for item in scored_dimensions[:8] if item[1]
    }

    metric_relations = [
        item
        for item in prompt_projection.get("metric_relations", [])
        if item.get("source") in metric_ids or item.get("target") in metric_ids
    ][:12]

    cross_scene_analysis_paths = []
    for path in prompt_projection.get("cross_scene_analysis_paths", [])[:6]:
        path = dict(path)
        data = dict(path.get("data", {}) or {})
        path_scenes = [str(value) for value in data.get("scenes", []) if value]
        data["result_profiles"] = [
            profiles_by_scene[scene_id]
            for scene_id in path_scenes
            if scene_id in profiles_by_scene
        ]
        data["alignment_status"] = (
            "not_comparable"
            if str(data.get("relation_type") or "").strip() == "not_comparable"
            else "verified"
        )
        path["data"] = data
        cross_scene_analysis_paths.append(path)

    # Precision-filtered result analysis rules (no root-entity flood, cross-scene guarded)
    scored_rules: list[tuple[int, bool, str, dict[str, Any]]] = []
    for rule in raw_rules:
        r_score, has_column_hit = _score_analysis_rule(
            rule,
            selected_scene_ids=selected_scene_ids,
            specific_matched_entity_ids=specific_matched_entity_ids,
            root_entity_ids=root_entity_ids,
            metric_ids=metric_ids,
            column_field_names=column_field_names,
            column_concepts=column_concepts,
            question_text=question_text,
            entity_scenes_lookup=entity_scenes_lookup,
            all_entities=all_entities,
            source_scenes_fn=source_scenes,
        )
        if r_score > 0:
            scored_rules.append(
                (r_score, has_column_hit, str(rule.get("id") or ""), rule)
            )
    scored_rules.sort(key=lambda item: (-item[0], item[2]))
    result_analysis_rules = [item[3] for item in scored_rules[:8]]
    column_matched_rule_ids = {
        item[2] for item in scored_rules[:8] if item[1]
    }

    matched_bindings = _matched_bindings_for_columns(
        prompt_projection.get("edges", []) or edges,
        selected_scene_ids,
        result_columns or [],
        metric_ids,
        result_lineage or [],
    )
    matched_result_keys = {item["result_key"] for item in matched_bindings}
    retrieval_trace = [
        {
            "result_key": str(column.get("key") or ""),
            "scene_id": str(column.get("scene_id") or ""),
            "semantic_key": str(column.get("semantic_key") or "") or None,
            "field_refs": [
                str(item.get("field_ref"))
                for item in (result_lineage or [])
                if item.get("result_key") == column.get("key") and item.get("field_ref")
            ],
            "status": "matched" if column.get("key") in matched_result_keys else "unmapped",
            "matched_by": next(
                (
                    item["matched_by"]
                    for item in matched_bindings
                    if item["result_key"] == column.get("key")
                ),
                None,
            ),
        }
        for column in (result_columns or [])
        if isinstance(column, dict) and column.get("key")
    ]
    return {
        "ontology_snapshot_id": snapshot.snapshot_id,
        "retrieval_source": retrieval_source or "json_snapshot",
        "revision": snapshot.revision,
        "matched_scene_ids": sorted(selected_scene_ids),
        "matched_column_keys": sorted(column_keys),
        "result_profiles": normalized_profiles,
        "nodes": selected_nodes[:max_nodes],
        "edges": [
            edge
            for edge in edges
            if edge.get("source") in selected_ids and edge.get("target") in selected_ids
        ][: max_nodes * 2],
        "entities": entities,
        "matched_aliases": {
            eid: aliases
            for eid, aliases in entity_p1_aliases.items()
            if eid in entity_ids
        },
        "root_entity_ids": sorted(root_entity_ids & entity_ids),
        "metrics": metrics,
        "analysis_dimensions": analysis_dimensions,
        "column_matched_dimension_ids": sorted(column_matched_dimension_ids),
        "metric_relations": metric_relations,
        "cross_scene_analysis_paths": cross_scene_analysis_paths,
        "result_analysis_rules": result_analysis_rules,
        "column_matched_rule_ids": sorted(column_matched_rule_ids),
        "clarification_rules": [],
        "matched_bindings": matched_bindings,
        "retrieval_trace": retrieval_trace,
        "unmatched_columns": sorted(
            {
                str(column.get("key"))
                for column in (result_columns or [])
                if isinstance(column, dict)
                and column.get("key")
                and str(column.get("type") or "").lower() == "metric"
                and not _column_is_bound(
                    column,
                    prompt_projection.get("edges", []) or edges,
                    selected_scene_ids,
                    metric_ids,
                    result_lineage or [],
                )
            }
        ),
    }


def render_main_agent_ontology_context(
    snapshot: OntologySnapshot | None,
    question: str | None = None,
    *,
    scene_ids: list[str] | None = None,
    authorized_scene_ids: list[str] | None = None,
    is_platform_admin: bool = True,
    result_columns: list[dict[str, Any]] | None = None,
    result_lineage: list[dict[str, Any]] | None = None,
    result_profiles: list[dict[str, Any]] | None = None,
    max_nodes: int = 16,
    retrieval_source: str | None = None,
    stage: OntologyStage = "analyze",
) -> str:
    if snapshot is None:
        return ""
    projection = relevant_ontology_projection(
        snapshot,
        question,
        scene_ids=scene_ids,
        authorized_scene_ids=authorized_scene_ids,
        is_platform_admin=is_platform_admin,
        result_columns=result_columns,
        result_lineage=result_lineage,
        result_profiles=result_profiles,
        max_nodes=max_nodes,
        retrieval_source=retrieval_source,
    )
    if stage == "plan":
        return _render_plan_stage_context(projection)
    return _render_analyze_stage_context(projection)


def _render_plan_stage_context(projection: dict[str, Any]) -> str:
    """Stage 1 (ReAct planning): official metrics + calculation hygiene for present columns only.

    Deliberately omits broad recommended-dimension lists so the LLM is never
    anchored away from the user's question when deciding what to compute.
    """
    metric_lines: list[str] = []
    for trace in projection.get("retrieval_trace", []):
        if trace.get("status") == "matched":
            metric_lines.append(
                f"- 结果列 {trace.get('result_key')} 命中已确认本体指标绑定（{trace.get('matched_by')}）。"
            )
    for metric in projection.get("metrics", []):
        explanation = _format_metric_explanation(metric)
        if explanation:
            metric_lines.append(
                f"- {metric.get('name')}（{metric.get('id')}）：{explanation}"
            )
        conflict = (metric.get("data") or {}).get("conflict_note")
        if conflict:
            metric_lines.append(f"- 指标口径冲突：{metric.get('name')}：{conflict}")
    for edge in projection.get("metric_relations", []):
        usage = (edge.get("data") or {}).get("analysis_usage") or edge.get("description")
        metric_lines.append(
            f"- 指标关系：{edge.get('source')} —{edge.get('name')}→ {edge.get('target')}"
            f"{f'；用途：{usage}' if usage else ''}"
        )
    if projection.get("unmatched_columns"):
        metric_lines.append(
            "- 未绑定本体指标的结果列："
            + "、".join(projection["unmatched_columns"])
            + "（按本次查询结果与数据口径计算，不要臆测未声明口径）。"
        )

    col_rule_ids = set(projection.get("column_matched_rule_ids") or [])
    guardrail_lines: list[str] = []
    for rule in projection.get("result_analysis_rules", []):
        rid = str(rule.get("id") or "")
        data = rule.get("data") or {}
        rule_type = str(data.get("rule_type") or "")
        trigger = str(data.get("trigger") or "").strip()
        guidance = str(data.get("guidance") or rule.get("description") or "").strip()
        if not guidance:
            continue
        is_calc_rule = rule_type in {"calculation_hygiene", "anomaly_check"} or (
            rid in col_rule_ids
            and any(
                hint in guidance or hint in trigger
                for hint in _PLAN_CALCULATION_RULE_HINTS
            )
        )
        if is_calc_rule:
            prefix = f"若涉及「{trigger}」→ " if trigger and trigger != guidance else ""
            guardrail_lines.append(f"- {prefix}{guidance}")

    col_dim_ids = set(projection.get("column_matched_dimension_ids") or [])
    caveat_lines: list[str] = []
    for dim in projection.get("analysis_dimensions", []):
        if str(dim.get("id") or "") not in col_dim_ids:
            continue
        caveats = [
            str(c).strip()
            for c in ((dim.get("data") or {}).get("caveats") or [])
            if str(c).strip()
        ]
        if caveats:
            caveat_lines.append(f"- {dim.get('name')}：{_format_caveats(caveats)}")

    if not metric_lines and not guardrail_lines and not caveat_lines:
        return ""

    lines = [
        f"全局业务 Ontology（版本 {projection['revision']}；规划阶段护栏，快照 {projection['ontology_snapshot_id']}）："
    ]
    if metric_lines:
        lines.append("### 已确认指标口径（优先按以下官方口径计算）")
        lines.extend(metric_lines)
    if guardrail_lines:
        lines.append(
            "### 当前结果列的计算避坑禁忌（仅作防错约束，请仍以用户问题和数据特征自主规划指标）"
        )
        lines.extend(guardrail_lines)
    if caveat_lines:
        lines.append("### 已返回字段的口径注意")
        lines.extend(caveat_lines)
    return "\n".join(lines)


def _render_analyze_stage_context(projection: dict[str, Any]) -> str:
    """Stage 3 (final xhigh analysis): structured business context, guardrails, and alignment."""
    has_meaningful_content = any(
        projection.get(key)
        for key in (
            "entities",
            "metrics",
            "analysis_dimensions",
            "metric_relations",
            "cross_scene_analysis_paths",
            "result_analysis_rules",
            "matched_bindings",
            "unmatched_columns",
        )
    )
    has_non_scene_nodes = any(
        node.get("type") != "scene" for node in (projection.get("nodes") or [])
    )
    if not has_meaningful_content and not has_non_scene_nodes:
        if not projection.get("result_profiles") and not projection.get("nodes"):
            return ""

    lines = [
        f"全局业务 Ontology（版本 {projection['revision']}）：",
        f"- 本体快照：{projection['ontology_snapshot_id']}；读取来源：{projection['retrieval_source']}",
    ]
    if projection.get("matched_scene_ids") or projection.get("matched_column_keys"):
        lines.append(
            "- 命中结果："
            f"场景 {', '.join(projection.get('matched_scene_ids') or []) or '未指定'}；"
            f"字段 {', '.join(projection.get('matched_column_keys') or []) or '未指定'}"
        )
    for profile in projection.get("result_profiles", []):
        details = []
        if profile.get("grain"):
            details.append("结果粒度：" + "、".join(profile["grain"]))
        if profile.get("time_grain"):
            details.append(f"时间粒度：{profile['time_grain']}")
        if profile.get("time_basis"):
            details.append(f"时间依据：{profile['time_basis']}")
        if profile.get("time_range"):
            details.append(f"时间范围：{profile['time_range']}")
        if details:
            lines.append(
                f"- 场景 {profile['scene_id']} 本次结果：" + "；".join(details)
            )

    # Section 1: Business entities & relations (for accurate domain language & alias alignment)
    entity_lines: list[str] = []
    matched_aliases = projection.get("matched_aliases") or {}
    entity_name_by_id: dict[str, str] = {}
    for ent in projection.get("entities", []):
        eid = str(ent.get("id") or "")
        ename = str(ent.get("name") or eid)
        entity_name_by_id[eid] = ename
        details = ent.get("data", {}) or {}
        suffix_parts: list[str] = []
        if eid in matched_aliases:
            suffix_parts.append(f"命中别名：{'、'.join(matched_aliases[eid])}")
        elif ent.get("aliases"):
            suffix_parts.append(f"别名：{'、'.join(ent['aliases'][:4])}")
        if details.get("domain_id"):
            suffix_parts.append(f"领域：{details['domain_id']}")
        desc = str(ent.get("description") or "").strip()
        suffix = f"（{'；'.join(suffix_parts)}）" if suffix_parts else ""
        entity_lines.append(
            f"- {ename}{suffix}：{desc}" if desc else f"- {ename}（{eid}）{suffix}"
        )

    relation_lines: list[str] = []
    for edge in projection.get("edges", []):
        if edge.get("type") == "relation":
            src_id = str(edge.get("source") or "")
            dst_id = str(edge.get("target") or "")
            if src_id not in entity_name_by_id or dst_id not in entity_name_by_id:
                continue
            src_label = entity_name_by_id[src_id]
            dst_label = entity_name_by_id[dst_id]
            meaning = str((edge.get("data") or {}).get("analysis_meaning") or "").strip()
            relation_lines.append(
                f"- 关系：{src_label} —{edge.get('name')}→ {dst_label}"
                f"{f'（{meaning}）' if meaning else ''}"
            )
    if entity_lines or relation_lines:
        lines.append("### 业务对象与关系（用于准确业务表述与口径区分）")
        lines.extend(entity_lines)
        lines.extend(relation_lines[:8])

    # Section 2: Analysis guardrails, anomaly checks, and matched dimension caveats
    guardrail_lines: list[str] = []
    for rule in projection.get("result_analysis_rules", []):
        data = rule.get("data") or {}
        trigger = str(data.get("trigger") or "").strip()
        guidance = str(data.get("guidance") or rule.get("description") or "").strip()
        if not guidance:
            continue
        if trigger and trigger != guidance:
            guardrail_lines.append(f"- 若涉及「{trigger}」→ {guidance}")
        else:
            guardrail_lines.append(f"- {guidance}")

    dimension_lines: list[str] = []
    for dim in projection.get("analysis_dimensions", []):
        caveats = [
            str(c).strip()
            for c in ((dim.get("data") or {}).get("caveats") or [])
            if str(c).strip()
        ]
        desc = str(dim.get("description") or "").strip()
        if caveats:
            dimension_lines.append(
                f"- {dim.get('name')}口径注意：{_format_caveats(caveats)}"
            )
        elif desc:
            dimension_lines.append(f"- {dim.get('name')}：{desc}")

    if guardrail_lines or dimension_lines:
        lines.append("### 必须遵守的分析护栏、异常判定与字段口径")
        lines.extend(guardrail_lines)
        lines.extend(dimension_lines)

    # Section 3: Confirmed metrics, metric relations, and verified cross-scene contracts
    metric_section: list[str] = []
    for trace in projection.get("retrieval_trace", []):
        if trace.get("status") == "matched":
            metric_section.append(
                f"- 结果列 {trace.get('result_key')} 通过 {trace.get('matched_by')} 精确命中本体绑定。"
            )
    if projection.get("unmatched_columns"):
        metric_section.append(
            "- 以下结果列没有已确认的本体指标绑定："
            + "、".join(projection["unmatched_columns"])
            + "。请根据本次结果和数据口径解释，不要推测其业务含义。"
        )
    for metric in projection.get("metrics", []):
        explanation = _format_metric_explanation(metric)
        if explanation:
            metric_section.append(
                f"- 指标解读：{metric.get('name')}（{metric.get('id')}）：{explanation}"
            )
        conflict = (metric.get("data") or {}).get("conflict_note")
        if conflict:
            metric_section.append(f"- 指标口径冲突：{metric.get('name')}：{conflict}")
    for edge in projection.get("metric_relations", []):
        usage = (edge.get("data") or {}).get("analysis_usage") or edge.get("description")
        metric_section.append(
            f"- 指标关系：{edge.get('source')} —{edge.get('name')}→ {edge.get('target')}"
            f"{f'；用途：{usage}' if usage else ''}"
        )

    path_join_ids = {
        f"{path.get('id')}_join"
        for path in projection.get("cross_scene_analysis_paths", [])
        if path.get("id")
    }
    for edge in projection.get("edges", []):
        if edge.get("type") != "cross_scene_join" or edge.get("id") in path_join_ids:
            continue
        details = edge.get("data", {}) or {}
        metric_section.append(
            f"- 已确认跨场景关联（本次需核对条件）："
            f"{edge.get('source')} —{edge.get('name')}→ {edge.get('target')}"
        )
        metric_section.append(
            "  - 只有核对本次查询的时间和统计粒度均满足桥接条件后，才可进行该项分析；"
            "未满足或无法核对时，说明不能直接比较。"
        )
        for key, label in (
            ("mapping_source", "映射依据"),
            ("left_time_basis", "左侧时间依据"),
            ("right_time_basis", "右侧时间依据"),
            ("grain", "统计粒度"),
        ):
            if details.get(key):
                metric_section.append(f"  - {label}：{details[key]}")
        for key, label in (
            ("time_alignment_conditions", "时间对齐条件"),
            ("grain_alignment", "粒度对齐条件"),
            ("allowed_analyses", "允许分析"),
            ("forbidden_inferences", "禁止推断"),
        ):
            display_values = _display_values(details.get(key) or [])
            if display_values:
                metric_section.append(f"  - {label}：" + "、".join(display_values))

    for path in projection.get("cross_scene_analysis_paths", []):
        details = path.get("data", {}) or {}
        description = path.get("description")
        is_not_comparable = (
            str(details.get("relation_type") or "").strip() == "not_comparable"
        )
        if is_not_comparable:
            metric_section.append(
                f"- 已确认跨场景不可直接关联边界：{path.get('name')}"
                f"{f'：{description}' if description else ''}"
            )
            metric_section.append(
                "  - 以下跨场景对象不可直接关联或混同比较，请严格遵守禁止推断边界。"
            )
        else:
            if description:
                metric_section.append(
                    f"- 已确认跨场景分析路径（本次需核对条件）：{path.get('name')}：{description}"
                )
            metric_section.append(
                "  - 只有核对本次查询的时间和统计粒度均满足桥接条件后，才可进行该项分析；"
                "未满足或无法核对时，说明不能直接比较。"
            )
        if details.get("mapping_source"):
            metric_section.append(f"  - 映射依据：{details['mapping_source']}")
        for key, label in (
            ("time_alignment_conditions", "时间对齐条件"),
            ("grain_alignment", "粒度对齐条件"),
            ("allowed_analyses", "允许分析"),
            ("forbidden_inferences", "禁止推断"),
            ("caveats", "注意事项"),
        ):
            if details.get(key):
                metric_section.append(
                    f"  - {label}：" + "、".join(_display_values(details[key]))
                )
        for profile in details.get("result_profiles", []):
            metric_section.append(
                f"  - 本次 {profile['scene_id']} 结果："
                f"粒度 {', '.join(_display_values(profile.get('grain'))) or '未识别'}；"
                f"时间粒度 {profile.get('time_grain') or '未识别'}；"
                f"时间依据 {profile.get('time_basis') or '未识别'}"
            )

    if metric_section:
        lines.append("### 已确认指标口径与跨场景对齐边界")
        lines.extend(metric_section)

    return "\n".join(lines)


def _format_caveats(caveats: list[str], max_chars: int = 260) -> str:
    """Re-join caveat fragments without cutting mid-parenthesis or repeating punctuation."""
    parts: list[str] = []
    for raw in caveats:
        seg = str(raw or "").strip()
        if not seg:
            continue
        if parts and parts[-1].endswith(("。", "；", ";")):
            parts.append(seg)
        elif parts:
            parts.append(f"，{seg}")
        else:
            parts.append(seg)
    text = "".join(parts)
    if len(text) > max_chars:
        return text[: max_chars - 1].rstrip("，；、") + "…"
    return text


def _format_metric_explanation(metric: dict[str, Any]) -> str:
    details = metric.get("data", {}) or {}
    meaning = details.get("analysis_meaning")
    interpretation = details.get("interpretation")
    descriptors = [
        f"聚合：{details['aggregation']}" if details.get("aggregation") else "",
        f"单位：{details['unit']}" if details.get("unit") else "",
        f"统计粒度：{details['grain']}" if details.get("grain") else "",
        f"时间依据：{details['time_basis']}" if details.get("time_basis") else "",
    ]
    return "；".join(
        value for value in (meaning, interpretation, *descriptors) if value
    )


def _extract_direct_source_scenes(item: dict[str, Any]) -> set[str]:
    data = item.get("data", {}) or {}
    values: set[str] = set()
    for raw in (
        item.get("source_scenes"),
        item.get("scenes"),
        data.get("source_scene"),
        data.get("source_scenes"),
        data.get("scenes"),
    ):
        if isinstance(raw, str):
            values.update(_split_values(raw))
        elif isinstance(raw, (list, tuple, set)):
            values.update(str(value) for value in raw if value)
    for provenance in item.get("provenance", []) or []:
        if isinstance(provenance, dict) and provenance.get("scene_id"):
            values.add(str(provenance["scene_id"]))
    return values


def _extract_column_field_anchors(
    result_columns: list[dict[str, Any]],
    result_lineage: list[dict[str, Any]],
) -> tuple[set[tuple[str, str]], set[str]]:
    pairs: set[tuple[str, str]] = set()
    bare: set[str] = set()
    for col in result_columns:
        if not isinstance(col, dict):
            continue
        scene_id = str(col.get("scene_id") or "").strip()
        for raw_field in (
            col.get("source_field"),
            col.get("key"),
            col.get("semantic_key"),
        ):
            field = str(raw_field or "").strip().lower()
            if not field:
                continue
            bare.add(field)
            if scene_id:
                pairs.add((scene_id, field))
    for item in result_lineage:
        if not isinstance(item, dict):
            continue
        scene_id = str(item.get("scene_id") or "").strip()
        for raw_field in (item.get("source_field"), item.get("semantic_key")):
            field = str(raw_field or "").strip().lower()
            if not field:
                continue
            bare.add(field)
            if scene_id:
                pairs.add((scene_id, field))
    return pairs, bare


def _derive_column_concepts(
    column_field_names: set[str],
    result_columns: list[dict[str, Any]],
) -> set[str]:
    concepts: set[str] = set()
    for field in column_field_names:
        for token, hint_words in _COLUMN_CONCEPT_HINTS:
            if token in field:
                concepts.update(hint_words)
    for col in result_columns:
        if isinstance(col, dict) and col.get("label"):
            label = str(col["label"]).strip().lower()
            if label and label not in column_field_names:
                concepts.add(label)
    return concepts


def _entity_bound_fields(
    entity: dict[str, Any], ent_scenes: set[str]
) -> tuple[set[tuple[str, str]], set[str]]:
    data = entity.get("data", {}) or {}
    raw_bound = data.get("bound_fields") or []
    qualified: set[tuple[str, str]] = set()
    bare: set[str] = set()
    if raw_bound:
        for raw in raw_bound:
            text = str(raw or "").strip().strip("`")
            if not text:
                continue
            if ":" in text and "." not in text:
                text = text.replace(":", ".", 1)
            if "." in text:
                sc, fld = text.split(".", 1)
                if sc and fld:
                    qualified.add((sc.strip(), fld.strip().lower()))
            else:
                fld = text.lower()
                bare.add(fld)
                for sc in ent_scenes:
                    qualified.add((sc, fld))
        return qualified, bare

    # Legacy fallback when bound_fields wasn't compiled (e.g. JSON fallback on Rev 3)
    eid = str(entity.get("id") or "")
    id_suffix = eid.split(".")[-1]
    if id_suffix.startswith("ent_"):
        id_suffix = id_suffix[4:]
    desc = str(entity.get("description") or "")
    evidence = str(data.get("evidence") or "")
    candidates: set[str] = set()
    for tok in _SNAKE_FIELD_RE.findall(desc):
        if not tok.startswith(_NON_FIELD_PREFIXES):
            candidates.add(tok.lower())
    if not candidates:
        for tok in _BACKTICK_FIELD_RE.findall(evidence):
            if not tok.lower().startswith(_NON_FIELD_PREFIXES):
                candidates.add(tok.lower())
    if id_suffix and "_" in id_suffix and not id_suffix.startswith(_NON_FIELD_PREFIXES):
        candidates.add(id_suffix.lower())
    for fld in candidates:
        bare.add(fld)
        for sc in ent_scenes:
            qualified.add((sc, fld))
    return qualified, bare


def _count_entity_field_hits(
    entity: dict[str, Any],
    ent_scenes: set[str],
    selected_scene_ids: set[str],
    column_pairs: set[tuple[str, str]],
    column_field_names: set[str],
) -> int:
    qualified, bare = _entity_bound_fields(entity, ent_scenes)
    if not qualified and not bare:
        return 0
    if column_pairs:
        hits = len(qualified & column_pairs)
        if hits > 0:
            return hits
    if not selected_scene_ids or not ent_scenes or (ent_scenes & selected_scene_ids):
        bare_from_q = {fld for _, fld in qualified} | bare
        return len(bare_from_q & column_field_names)
    return 0


def _candidate_alias_terms(item: dict[str, Any]) -> list[str]:
    raw_terms: list[str] = []
    name = str(item.get("name") or "").strip()
    if name:
        raw_terms.append(name)
        for part in re.split(r"[/／、，,（()）\s]+", name):
            part = part.strip()
            if part and part != name:
                raw_terms.append(part)
    for alias in item.get("aliases") or []:
        alias_str = str(alias or "").strip()
        if alias_str:
            raw_terms.append(alias_str)
    deduped: list[str] = []
    seen: set[str] = set()
    for term in raw_terms:
        low = term.lower()
        if len(low) < 2 or low in _GENERIC_ALIAS_STOPWORDS:
            continue
        if low.endswith("口径") and len(low) > 2:
            trimmed = low[:-2]
            if (
                len(trimmed) >= 2
                and trimmed not in _GENERIC_ALIAS_STOPWORDS
                and trimmed not in seen
            ):
                seen.add(trimmed)
                deduped.append(term[:-2])
        if low not in seen:
            seen.add(low)
            deduped.append(term)
    return deduped


def _reverse_alias_hits(entity: dict[str, Any], question_text: str) -> list[str]:
    if not question_text:
        return []
    hits: list[str] = []
    for term in _candidate_alias_terms(entity):
        if term.lower() in question_text:
            hits.append(term)
    return hits


def _normalize_analysis_rule_item(rule: dict[str, Any]) -> dict[str, Any]:
    data = dict(rule.get("data") or {})
    raw_guidance = str(data.get("guidance") or rule.get("description") or "")
    cleaned, parsed_entities, parsed_metrics = extract_analysis_rule_scope(raw_guidance)
    if cleaned and cleaned != raw_guidance:
        data["guidance"] = cleaned
    if not data.get("applies_to_entities") and parsed_entities:
        data["applies_to_entities"] = parsed_entities
    if not data.get("applies_to_metrics") and parsed_metrics:
        data["applies_to_metrics"] = parsed_metrics
    return {
        **rule,
        "description": cleaned or str(rule.get("description") or ""),
        "data": data,
    }


def _detect_root_entity_ids(
    entities: list[dict[str, Any]],
    dimensions: list[dict[str, Any]],
    rules: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    entity_scenes_lookup: dict[str, set[str]],
) -> set[str]:
    out_degree: dict[str, int] = {}
    for edge in edges:
        if edge.get("type") == "relation":
            src = str(edge.get("source") or "")
            if src:
                out_degree[src] = out_degree.get(src, 0) + 1

    scene_item_totals: dict[str, int] = {}
    entity_ref_counts: dict[str, int] = {}
    for item in (*dimensions, *rules):
        data = item.get("data") or {}
        refs = set(data.get("applicable_entities") or []) | set(
            data.get("applies_to_entities") or []
        )
        item_scenes: set[str] = set()
        for eid in refs:
            entity_ref_counts[eid] = entity_ref_counts.get(eid, 0) + 1
            item_scenes.update(entity_scenes_lookup.get(eid, set()))
        for sc in item_scenes:
            scene_item_totals[sc] = scene_item_totals.get(sc, 0) + 1

    roots: set[str] = set()
    for ent in entities:
        eid = str(ent.get("id") or "")
        if not eid:
            continue
        if out_degree.get(eid, 0) >= 4:
            roots.add(eid)
            continue
        ref_count = entity_ref_counts.get(eid, 0)
        if ref_count >= 3:
            ent_scenes = entity_scenes_lookup.get(eid, set())
            max_scene_total = max(
                (scene_item_totals.get(sc, 0) for sc in ent_scenes), default=0
            )
            if max_scene_total > 0 and ref_count >= max_scene_total * 0.5:
                roots.add(eid)
    return roots


def _extract_trigger_phrases(text: str) -> list[str]:
    if not text:
        return []
    phrases: list[str] = []
    seen: set[str] = set()
    for seg in re.split(r"[、，,。；;：:？?！!\s/／（）()]+", text):
        seg = seg.strip()
        if not seg:
            continue
        for prefix in (
            "用户或查询涉及",
            "查询或分析涉及",
            "查询涉及",
            "用户要求把",
            "用户问",
            "若涉及",
            "查询结果中",
            "查询结果或原始值包含",
        ):
            if seg.startswith(prefix):
                seg = seg[len(prefix) :].strip()
        for sub in re.split(r"[或与及]|以及|或者", seg):
            sub = sub.strip()
            low = sub.lower()
            if len(low) < 2 or low in _GENERIC_ALIAS_STOPWORDS:
                continue
            if low not in seen:
                seen.add(low)
                phrases.append(low)
    return phrases


def _score_analysis_dimension(
    dim: dict[str, Any],
    *,
    selected_scene_ids: set[str],
    specific_matched_entity_ids: set[str],
    root_entity_ids: set[str],
    metric_ids: set[str],
    column_field_names: set[str],
    column_concepts: set[str],
    question_text: str,
    entity_scenes_lookup: dict[str, set[str]],
    source_scenes_fn,
) -> tuple[int, bool]:
    data = dim.get("data") or {}
    dim_entities = set(data.get("applicable_entities") or [])
    dim_metrics = set(data.get("applicable_metrics") or [])
    dim_scenes = source_scenes_fn(dim)
    for eid in dim_entities:
        dim_scenes |= entity_scenes_lookup.get(eid, set())
    if selected_scene_ids and dim_scenes and not (dim_scenes & selected_scene_ids):
        return 0, False

    score_val = 0
    has_column_hit = False
    if dim_metrics & metric_ids:
        score_val += 100
        has_column_hit = True
    specific_entities = dim_entities - root_entity_ids
    if specific_entities & specific_matched_entity_ids:
        score_val += 50 * len(specific_entities & specific_matched_entity_ids)
        has_column_hit = True

    haystack = " ".join(
        [
            str(dim.get("name") or ""),
            str(dim.get("description") or ""),
            " ".join(str(c) for c in (data.get("caveats") or [])),
        ]
    ).lower()
    for field in column_field_names:
        if (len(field) >= 4 or "_" in field) and field in haystack:
            score_val += 40
            has_column_hit = True

    if question_text:
        for term in _candidate_alias_terms(dim):
            if term.lower() in question_text:
                score_val += 20

    return score_val, has_column_hit


def _score_analysis_rule(
    rule: dict[str, Any],
    *,
    selected_scene_ids: set[str],
    specific_matched_entity_ids: set[str],
    root_entity_ids: set[str],
    metric_ids: set[str],
    column_field_names: set[str],
    column_concepts: set[str],
    question_text: str,
    entity_scenes_lookup: dict[str, set[str]],
    all_entities: list[dict[str, Any]],
    source_scenes_fn,
) -> tuple[int, bool]:
    data = rule.get("data") or {}
    rule_entities = set(data.get("applies_to_entities") or [])
    rule_metrics = set(data.get("applies_to_metrics") or [])
    rule_scenes = source_scenes_fn(rule)
    for eid in rule_entities:
        rule_scenes |= entity_scenes_lookup.get(eid, set())

    trigger = str(data.get("trigger") or "").strip()
    guidance = str(data.get("guidance") or rule.get("description") or "").strip()
    trigger_low = trigger.lower()
    full_low = f"{trigger}\n{guidance}".lower()

    # Cross-scene rule guard (e.g. "cannot link project and VM"):
    # Only activate when BOTH scenes are queried OR question explicitly mentions
    # entities from >= 2 of the rule's scenes.
    if len(rule_scenes) >= 2:
        if selected_scene_ids and rule_scenes.issubset(selected_scene_ids):
            return 80, True
        if question_text:
            entity_by_id = {str(e.get("id") or ""): e for e in all_entities}
            mentioned_scenes: set[str] = set()
            for eid in rule_entities:
                ent = entity_by_id.get(eid)
                if not ent:
                    continue
                if any(
                    term.lower() in question_text
                    for term in _candidate_alias_terms(ent)
                ):
                    mentioned_scenes.update(entity_scenes_lookup.get(eid, set()))
                elif str(ent.get("name") or "").lower() in question_text:
                    mentioned_scenes.update(entity_scenes_lookup.get(eid, set()))
            if len(mentioned_scenes) >= 2:
                return 60, False
        return 0, False

    if selected_scene_ids and rule_scenes and not (rule_scenes & selected_scene_ids):
        return 0, False

    score_val = 0
    has_column_hit = False

    if rule_metrics & metric_ids:
        score_val += 100
        has_column_hit = True

    specific_entities = rule_entities - root_entity_ids
    if specific_entities & specific_matched_entity_ids:
        score_val += 50 * len(specific_entities & specific_matched_entity_ids)
        has_column_hit = True

    # Direct column identifier hit inside trigger or guidance (e.g. funding_type_year)
    for field in column_field_names:
        if (len(field) >= 4 or "_" in field) and field in full_low:
            score_val += 40
            has_column_hit = True

    # Column concept hit against trigger (e.g. host_cpu -> CPU, project_budget -> 预算)
    for concept in column_concepts:
        if len(concept) >= 2 and concept in trigger_low:
            score_val += 35
            has_column_hit = True

    # Explicit trigger_keywords (Wave 2+) or extracted trigger phrases against question
    if question_text:
        explicit_kws = [
            str(k).strip().lower()
            for k in (data.get("trigger_keywords") or [])
            if str(k).strip()
        ]
        for kw in explicit_kws:
            if len(kw) >= 2 and kw in question_text:
                score_val += 25
        for phrase in _extract_trigger_phrases(trigger):
            if phrase in question_text:
                score_val += 20

    return score_val, has_column_hit


def _select_projection_items(
    items: list[dict[str, Any]],
    selected_ids: set[str],
    score,
    *,
    limit: int,
    preferred_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    preferred_ids = preferred_ids or set()
    matched = [
        item
        for item in items
        if item.get("id") in selected_ids
        or item.get("id") in preferred_ids
        or score(item) > 0
    ]
    return sorted(
        matched,
        key=lambda item: (
            -int(item.get("id") in preferred_ids),
            -score(item),
            str(item.get("id") or ""),
        ),
    )[:limit]


def _metric_bindings_for_columns(
    edges: list[dict[str, Any]],
    scene_ids: set[str],
    result_columns: list[dict[str, Any]],
    result_lineage: list[dict[str, Any]],
) -> set[str]:
    if not result_columns:
        return set()
    metric_ids: set[str] = set()
    for edge in edges:
        if edge.get("type") != "scene_binding":
            continue
        if not _binding_is_confirmed(edge):
            continue
        if scene_ids and str(edge.get("source") or "") not in scene_ids:
            continue
        if any(
            _edge_matches_column(edge, column, result_lineage)
            for column in result_columns
        ):
            metric_ids.add(str(edge.get("target")))
    return metric_ids


def _matched_bindings_for_columns(
    edges: list[dict[str, Any]],
    scene_ids: set[str],
    result_columns: list[dict[str, Any]],
    selected_metric_ids: set[str],
    result_lineage: list[dict[str, Any]],
) -> list[dict[str, str]]:
    bindings: list[dict[str, str]] = []
    for edge in edges:
        if edge.get("type") != "scene_binding":
            continue
        if not _binding_is_confirmed(edge):
            continue
        scene_id = str(edge.get("source") or "")
        metric_id = str(edge.get("target") or "")
        if scene_ids and scene_id not in scene_ids:
            continue
        if selected_metric_ids and metric_id not in selected_metric_ids:
            continue
        for column in result_columns:
            if not isinstance(column, dict):
                continue
            if str(column.get("type") or "").lower() != "metric":
                continue
            key = str(column.get("key") or "")
            if _edge_matches_column(edge, column, result_lineage):
                edge_data = edge.get("data") or {}
                semantic_key = str(edge_data.get("semantic_key") or "")
                bindings.append(
                    {
                        "scene_id": scene_id,
                        "result_key": key,
                        "semantic_key": semantic_key,
                        "metric_id": metric_id,
                        "matched_by": _edge_match_type(edge, column, result_lineage),
                        "confidence": "exact",
                        "evidence": "scene_binding",
                    }
                )
    return sorted(
        bindings,
        key=lambda item: (item["scene_id"], item["result_key"], item["metric_id"]),
    )


def _column_is_bound(
    column: dict[str, Any],
    edges: list[dict[str, Any]],
    scene_ids: set[str],
    selected_metric_ids: set[str],
    result_lineage: list[dict[str, Any]],
) -> bool:
    for edge in edges:
        if edge.get("type") != "scene_binding":
            continue
        if not _binding_is_confirmed(edge):
            continue
        if scene_ids and str(edge.get("source") or "") not in scene_ids:
            continue
        if (
            selected_metric_ids
            and str(edge.get("target") or "") not in selected_metric_ids
        ):
            continue
        if _edge_matches_column(edge, column, result_lineage):
            return True
    return False


def _edge_matches_column(
    edge: dict[str, Any],
    column: dict[str, Any],
    result_lineage: list[dict[str, Any]],
) -> bool:
    data = edge.get("data") or {}
    edge_scene_id = str(edge.get("source") or "")
    column_scene_id = str(column.get("scene_id") or "")
    if column_scene_id and edge_scene_id != column_scene_id:
        return False
    edge_snapshot_id = str(data.get("scene_snapshot_id") or "")
    column_snapshot_id = str(column.get("scene_snapshot_id") or "")
    if edge_snapshot_id and column_snapshot_id and edge_snapshot_id != column_snapshot_id:
        return False
    semantic_key = str(data.get("semantic_key") or "")
    column_key = str(column.get("key") or "")
    column_semantic_key = str(column.get("semantic_key") or "")
    if semantic_key and semantic_key in {column_key, column_semantic_key}:
        return True
    binding_field_ref = str(data.get("field_ref") or "")
    if not binding_field_ref:
        return False
    result_key = str(column.get("key") or "")
    return any(
        str(item.get("field_ref") or "") == binding_field_ref
        and result_key in (item.get("result_keys") or [item.get("result_key")])
        and bool(item.get("resolved", True))
        for item in result_lineage
        if isinstance(item, dict)
    )


def _binding_is_confirmed(edge: dict[str, Any]) -> bool:
    data = edge.get("data") or {}
    status = str(data.get("review_status") or data.get("status") or "").lower()
    return not status or status == "confirmed"


def _edge_match_type(
    edge: dict[str, Any],
    column: dict[str, Any],
    result_lineage: list[dict[str, Any]],
) -> str:
    data = edge.get("data") or {}
    semantic_key = str(data.get("semantic_key") or "")
    if semantic_key in {str(column.get("key") or ""), str(column.get("semantic_key") or "")}:
        return "semantic_key"
    return "field_ref"


def _split_values(value: str) -> set[str]:
    return {
        item.strip()
        for item in re.split(r"[,，、;\s]+", str(value or ""))
        if item.strip()
    }


def _display_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [
            item.strip() for item in re.split(r"[,，、;；]+", value) if item.strip()
        ]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _declared_time_bases(*values: Any) -> set[str]:
    tokens: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        for raw in re.split(r"[/,，、;；]+", text):
            cleaned = raw.strip()
            if not cleaned:
                continue
            tokens.add(cleaned)
            without_paren = re.sub(r"[（(].*?[）)]", "", cleaned).strip()
            if without_paren:
                tokens.add(without_paren)
                if "." in without_paren:
                    tokens.add(without_paren.split(".", 1)[1].strip())
    return {item for item in tokens if item}


def _time_range_signature(value: Any) -> tuple[str, str, str] | str | None:
    if isinstance(value, dict):
        start = str(value.get("start") or "")
        end = str(value.get("end_exclusive") or value.get("end") or "")
        timezone = str(value.get("timezone") or "")
        return (start, end, timezone) if start and end else None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


__all__ = [
    "OntologyStage",
    "relevant_ontology_projection",
    "render_main_agent_ontology_context",
]
