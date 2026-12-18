"""Incremental base-ontology parsing, scene pruning, and deterministic delta merging."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .llm_renderer import (
    _RULE_TYPE_LABELS,
    _cross_scene_join_rows,
    _evidence,
    _join,
    _metric_interpretation,
    _table,
)
from .llm_schemas import GlobalOntologySynthesis
from .markdown import OntologyMarkdownParser, with_managed_frontmatter


def _split_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        items = [str(item).strip() for item in value]
    else:
        items = [item.strip() for item in re.split(r"[,，、;；]+", str(value or ""))]
    return list(dict.fromkeys(item for item in items if item))


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))


def _filter_bound_fields(fields: list[str], prune_scenes: set[str]) -> list[str]:
    kept: list[str] = []
    for item in fields:
        text = str(item or "").strip()
        if not text:
            continue
        prefix = text.split(".", 1)[0] if "." in text else ""
        if prefix and prefix in prune_scenes:
            continue
        kept.append(text)
    return _dedupe(kept)


def _filter_evidence_text(evidence_text: str, prune_scenes: set[str]) -> str:
    if not evidence_text.strip() or not prune_scenes:
        return evidence_text.strip()
    parts = [part.strip() for part in re.split(r"[；;]+", evidence_text) if part.strip()]
    kept = []
    for part in parts:
        scene_prefix = part.split(":", 1)[0].strip() if ":" in part else ""
        if scene_prefix and scene_prefix in prune_scenes:
            continue
        kept.append(part)
    return "；".join(kept)


@dataclass
class BaseOntologyState:
    entities: list[dict[str, Any]] = field(default_factory=list)
    relations: list[dict[str, Any]] = field(default_factory=list)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    metric_source_refs: list[dict[str, Any]] = field(default_factory=list)
    metric_relations: list[dict[str, Any]] = field(default_factory=list)
    analysis_dimensions: list[dict[str, Any]] = field(default_factory=list)
    scene_bindings: list[dict[str, Any]] = field(default_factory=list)
    analysis_paths: list[dict[str, Any]] = field(default_factory=list)
    cross_scene_joins: list[dict[str, Any]] = field(default_factory=list)
    analysis_rules: list[dict[str, Any]] = field(default_factory=list)
    clarification_rules: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (
            self.entities
            or self.metrics
            or self.relations
            or self.analysis_dimensions
            or self.analysis_paths
            or self.analysis_rules
            or self.clarification_rules
        )

    def entity_ids(self) -> set[str]:
        return {str(item["id"]) for item in self.entities if item.get("id")}

    def metric_ids(self) -> set[str]:
        return {str(item["id"]) for item in self.metrics if item.get("id")}


def parse_base_ontology_state(markdown: str) -> BaseOntologyState:
    """Parse existing Ontology Markdown into structured tables for incremental updates."""
    state = BaseOntologyState()
    if not isinstance(markdown, str) or not markdown.strip():
        return state
    compilation = OntologyMarkdownParser().compile(markdown)
    graph = compilation.graph

    for node in graph.nodes:
        data = dict(node.data or {})
        if node.type == "entity":
            state.entities.append(
                {
                    "id": node.id,
                    "domain_id": str(data.get("domain_id") or ""),
                    "name": node.name,
                    "aliases": list(node.aliases or []),
                    "definition": node.description or "",
                    "business_analysis_role": str(data.get("analysis_role") or ""),
                    "source_scenes": _split_list(data.get("source_scenes")),
                    "bound_fields": _split_list(data.get("bound_fields")),
                    "evidence": str(data.get("evidence") or ""),
                }
            )
        elif node.type == "metric":
            source_scenes = _split_list(
                data.get("source_scenes") or data.get("source_scene")
            )
            refs = list(data.get("source_metric_refs") or [])
            for ref in refs:
                if isinstance(ref, dict) and ref.get("scene_id"):
                    sid = str(ref["scene_id"]).strip()
                    if sid and sid not in source_scenes:
                        source_scenes.append(sid)
                    state.metric_source_refs.append(
                        {
                            "metric_id": node.id,
                            "scene_id": sid,
                            "source_metric_id": str(ref.get("metric_id") or ""),
                            "semantic_key": str(ref.get("semantic_key") or ""),
                            "section": str(ref.get("section") or ""),
                            "evidence": str(ref.get("evidence") or ""),
                        }
                    )
            interpretation = str(data.get("interpretation") or "")
            if data.get("common_anomalies") and "常见异常：" not in interpretation:
                interpretation = "；".join(
                    p
                    for p in (
                        interpretation,
                        f"常见异常：{data.get('common_anomalies')}",
                    )
                    if p
                )
            if (
                data.get("recommended_dimensions")
                and "建议维度：" not in interpretation
            ):
                interpretation = "；".join(
                    p
                    for p in (
                        interpretation,
                        f"建议维度：{data.get('recommended_dimensions')}",
                    )
                    if p
                )
            state.metrics.append(
                {
                    "id": node.id,
                    "name": node.name,
                    "domain_id": str(data.get("domain_id") or ""),
                    "entity_id": str(data.get("entity") or ""),
                    "unit": str(data.get("unit") or ""),
                    "aggregation": str(data.get("aggregation") or ""),
                    "grain": _split_list(data.get("grain")),
                    "time_basis": str(data.get("time_basis") or ""),
                    "comparability": str(data.get("comparability") or ""),
                    "formula": str(data.get("formula") or ""),
                    "zero_policy": str(data.get("zero_policy") or ""),
                    "analysis_meaning": str(data.get("analysis_meaning") or ""),
                    "interpretation": interpretation,
                    "source_scenes": source_scenes,
                    "conflict_note": str(data.get("conflict_note") or "无"),
                }
            )
        elif node.type == "analysis_dimension":
            state.analysis_dimensions.append(
                {
                    "id": node.id,
                    "name": node.name,
                    "applicable_entities": _split_list(data.get("applicable_entities")),
                    "applicable_metrics": _split_list(data.get("applicable_metrics")),
                    "analysis_usage": node.description or "",
                    "caveats": _split_list(data.get("caveats")),
                }
            )
        elif node.type == "analysis_path":
            state.analysis_paths.append(
                {
                    "id": node.id,
                    "status": str(data.get("status") or "candidate"),
                    "relation_type": str(data.get("relation_type") or ""),
                    "topic": node.name,
                    "scenes": _split_list(data.get("scenes")),
                    "entities": _split_list(data.get("entities")),
                    "join_keys": _split_list(data.get("join_keys")),
                    "mapping_source": str(data.get("mapping_source") or ""),
                    "left_time_basis": str(data.get("left_time_basis") or ""),
                    "right_time_basis": str(data.get("right_time_basis") or ""),
                    "time_alignment_conditions": _split_list(
                        data.get("time_alignment_conditions")
                    ),
                    "grain_alignment": _split_list(data.get("grain_alignment")),
                    "recommended_analysis": node.description or "",
                    "allowed_analyses": _split_list(data.get("allowed_analyses")),
                    "forbidden_inferences": _split_list(
                        data.get("forbidden_inferences")
                    ),
                    "caveats": _split_list(data.get("caveats")),
                    "evidence": str(data.get("evidence") or ""),
                }
            )
        elif node.type == "analysis_rule":
            state.analysis_rules.append(
                {
                    "rule_type": str(data.get("rule_type") or ""),
                    "trigger": str(data.get("trigger") or node.name or ""),
                    "trigger_keywords": _split_list(data.get("trigger_keywords")),
                    "applies_to_entities": _split_list(data.get("applies_to_entities")),
                    "applies_to_metrics": _split_list(data.get("applies_to_metrics")),
                    "guidance": str(data.get("guidance") or node.description or ""),
                }
            )
        elif node.type == "rule":
            text = (node.description or "").strip()
            if text:
                state.clarification_rules.append(text)

    for edge in graph.edges:
        data = dict(edge.data or {})
        if edge.type == "relation":
            state.relations.append(
                {
                    "id": edge.id,
                    "source_entity_id": edge.source,
                    "relation": edge.name,
                    "target_entity_id": edge.target,
                    "cardinality": str(data.get("cardinality") or ""),
                    "analysis_meaning": str(data.get("analysis_meaning") or ""),
                    "description": edge.description or "",
                }
            )
        elif edge.type == "metric_relation":
            state.metric_relations.append(
                {
                    "id": edge.id,
                    "primary_metric_id": edge.source,
                    "relation": edge.name,
                    "related_metric_id": edge.target,
                    "analysis_usage": str(
                        data.get("analysis_usage") or edge.description or ""
                    ),
                }
            )
        elif edge.type == "scene_binding":
            state.scene_bindings.append(
                {
                    "scene": edge.source,
                    "object_id": edge.target,
                    "semantic_key": str(data.get("semantic_key") or ""),
                }
            )
        elif edge.type == "cross_scene_join":
            state.cross_scene_joins.append(
                {
                    "id": edge.id,
                    "status": str(data.get("status") or "candidate"),
                    "relation_type": str(data.get("relation_type") or ""),
                    "left_scene": edge.source,
                    "right_scene": edge.target,
                    "entity": str(data.get("entity") or ""),
                    "business_key": str(data.get("business_key") or ""),
                    "mapping_source": str(data.get("mapping_source") or ""),
                    "left_time_basis": str(data.get("left_time_basis") or ""),
                    "right_time_basis": str(data.get("right_time_basis") or ""),
                    "time_alignment_conditions": _split_list(
                        data.get("time_alignment_conditions")
                    ),
                    "grain": str(data.get("grain") or ""),
                    "grain_alignment": _split_list(data.get("grain_alignment")),
                    "business_meaning": str(
                        data.get("business_meaning") or edge.description or ""
                    ),
                    "allowed_analyses": _split_list(data.get("allowed_analyses")),
                    "forbidden_inferences": _split_list(
                        data.get("forbidden_inferences")
                    ),
                    "evidence": str(data.get("evidence") or ""),
                }
            )

    return state


def prune_scenes_from_base(
    state: BaseOntologyState, prune_scene_ids: set[str]
) -> BaseOntologyState:
    """Deterministically drop objects belonging exclusively to removed or changed scenes."""
    if not prune_scene_ids:
        return state

    pruned = BaseOntologyState()

    for entity in state.entities:
        orig_scenes = list(entity["source_scenes"])
        kept_scenes = [s for s in orig_scenes if s not in prune_scene_ids]
        if orig_scenes and not kept_scenes:
            continue
        pruned.entities.append(
            {
                **entity,
                "source_scenes": kept_scenes,
                "bound_fields": _filter_bound_fields(
                    entity["bound_fields"], prune_scene_ids
                ),
                "evidence": _filter_evidence_text(entity["evidence"], prune_scene_ids),
            }
        )
    kept_entity_ids = pruned.entity_ids()

    for relation in state.relations:
        if (
            relation["source_entity_id"] in kept_entity_ids
            and relation["target_entity_id"] in kept_entity_ids
        ):
            pruned.relations.append(
                {
                    **relation,
                    "description": _filter_evidence_text(
                        relation["description"], prune_scene_ids
                    ),
                }
            )

    for metric in state.metrics:
        orig_scenes = list(metric["source_scenes"])
        kept_scenes = [s for s in orig_scenes if s not in prune_scene_ids]
        if orig_scenes and not kept_scenes:
            continue
        if metric["entity_id"] and metric["entity_id"] not in kept_entity_ids:
            continue
        pruned.metrics.append({**metric, "source_scenes": kept_scenes})
    kept_metric_ids = pruned.metric_ids()

    for ref in state.metric_source_refs:
        if (
            ref["metric_id"] in kept_metric_ids
            and ref["scene_id"] not in prune_scene_ids
        ):
            pruned.metric_source_refs.append(dict(ref))

    for mrel in state.metric_relations:
        if (
            mrel["primary_metric_id"] in kept_metric_ids
            and mrel["related_metric_id"] in kept_metric_ids
        ):
            pruned.metric_relations.append(dict(mrel))

    for dim in state.analysis_dimensions:
        orig_e = list(dim["applicable_entities"])
        orig_m = list(dim["applicable_metrics"])
        kept_e = [e for e in orig_e if e in kept_entity_ids]
        kept_m = [m for m in orig_m if m in kept_metric_ids]
        if (orig_e or orig_m) and not (kept_e or kept_m):
            continue
        pruned.analysis_dimensions.append(
            {**dim, "applicable_entities": kept_e, "applicable_metrics": kept_m}
        )

    for binding in state.scene_bindings:
        if (
            binding["scene"] not in prune_scene_ids
            and binding["object_id"] in (kept_entity_ids | kept_metric_ids)
        ):
            pruned.scene_bindings.append(dict(binding))

    for path in state.analysis_paths:
        if any(scene in prune_scene_ids for scene in path["scenes"]):
            continue
        pruned.analysis_paths.append(dict(path))

    for join in state.cross_scene_joins:
        if (
            join["left_scene"] in prune_scene_ids
            or join["right_scene"] in prune_scene_ids
        ):
            continue
        pruned.cross_scene_joins.append(dict(join))

    for rule in state.analysis_rules:
        orig_e = list(rule["applies_to_entities"])
        orig_m = list(rule["applies_to_metrics"])
        kept_e = [e for e in orig_e if e in kept_entity_ids]
        kept_m = [m for m in orig_m if m in kept_metric_ids]
        if (orig_e or orig_m) and not (kept_e or kept_m):
            continue
        pruned.analysis_rules.append(
            {**rule, "applies_to_entities": kept_e, "applies_to_metrics": kept_m}
        )

    for text in state.clarification_rules:
        if any(scene_id in text for scene_id in prune_scene_ids):
            continue
        pruned.clarification_rules.append(text)

    return pruned


def build_existing_catalog(
    state: BaseOntologyState,
    *,
    kept_scene_ids: list[str],
    excluded_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a compact summary of retained ontology objects for incremental LLM synthesis."""
    excluded = [
        {
            "target_type": event.get("target_type"),
            "target_id": event.get("target_id"),
            "object_type": (event.get("metadata") or {}).get("object_type"),
            "comment": event.get("comment") or "",
        }
        for event in (excluded_events or [])
        if event.get("event_type") == "object_excluded"
    ]
    return {
        "kept_scene_ids": sorted(kept_scene_ids),
        "entities": [
            {
                "id": e["id"],
                "domain_id": e["domain_id"] or None,
                "name": e["name"],
                "aliases": e["aliases"],
                "definition": e["definition"][:160],
                "source_scenes": e["source_scenes"],
            }
            for e in state.entities
        ],
        "metrics": [
            {
                "id": m["id"],
                "domain_id": m["domain_id"] or None,
                "name": m["name"],
                "entity_id": m["entity_id"],
                "unit": m["unit"] or None,
                "source_scenes": m["source_scenes"],
            }
            for m in state.metrics
        ],
        "analysis_dimensions": [
            {"name": d["name"], "applicable_entities": d["applicable_entities"]}
            for d in state.analysis_dimensions
        ],
        "excluded_objects": excluded,
    }


def merge_base_and_delta_markdown(
    base_state: BaseOntologyState,
    delta: GlobalOntologySynthesis | None,
    *,
    revision: int,
) -> tuple[str, dict[str, int]]:
    """Deterministically merge retained base ontology objects with validated delta objects."""
    entities_by_id: dict[str, dict[str, Any]] = {
        item["id"]: dict(item) for item in base_state.entities
    }
    entity_order = [item["id"] for item in base_state.entities]

    relations_by_id: dict[str, dict[str, Any]] = {
        item["id"]: dict(item) for item in base_state.relations
    }
    relation_order = [item["id"] for item in base_state.relations]

    metrics_by_id: dict[str, dict[str, Any]] = {
        item["id"]: dict(item) for item in base_state.metrics
    }
    metric_order = [item["id"] for item in base_state.metrics]

    source_ref_rows: list[list[str]] = [
        [
            ref["metric_id"],
            ref["scene_id"],
            ref["source_metric_id"],
            ref["semantic_key"],
            ref["section"],
            ref["evidence"],
        ]
        for ref in base_state.metric_source_refs
    ]
    source_ref_seen = {tuple(row) for row in source_ref_rows}

    metric_rels_by_id: dict[str, dict[str, Any]] = {
        item["id"]: dict(item) for item in base_state.metric_relations
    }
    metric_rel_order = [item["id"] for item in base_state.metric_relations]

    dims_by_name: dict[str, dict[str, Any]] = {
        item["name"]: dict(item) for item in base_state.analysis_dimensions
    }
    dim_order = [item["name"] for item in base_state.analysis_dimensions]

    binding_rows: list[list[str]] = [
        [b["scene"], b["object_id"], b["semantic_key"]]
        for b in base_state.scene_bindings
    ]
    binding_seen = {tuple(row) for row in binding_rows}

    paths_by_id: dict[str, dict[str, Any]] = {
        item["id"]: dict(item) for item in base_state.analysis_paths
    }
    path_order = [item["id"] for item in base_state.analysis_paths]

    joins_by_id: dict[str, list[str]] = {}
    join_order: list[str] = []
    for join in base_state.cross_scene_joins:
        joins_by_id[join["id"]] = [
            join["id"],
            join["status"],
            join["relation_type"],
            join["left_scene"],
            join["right_scene"],
            join["entity"],
            join["business_key"],
            join["mapping_source"],
            join["left_time_basis"],
            join["right_time_basis"],
            _join(join["time_alignment_conditions"]),
            join["grain"] or _join(join["grain_alignment"]) or "待确认",
            _join(join["grain_alignment"]),
            join["business_meaning"],
            _join(join["allowed_analyses"]),
            _join(join["forbidden_inferences"]),
            join["evidence"],
        ]
        join_order.append(join["id"])

    rules: list[dict[str, Any]] = [dict(r) for r in base_state.analysis_rules]
    rule_seen = {(r["trigger"].strip(), r["guidance"].strip()) for r in rules}

    clarifications: list[str] = list(base_state.clarification_rules)
    clarification_seen = {c.strip() for c in clarifications}

    if delta is not None:
        for ent in delta.entities:
            ev = _evidence(ent.evidence)
            if ent.id in entities_by_id:
                existing = entities_by_id[ent.id]
                existing["aliases"] = _dedupe([*existing["aliases"], *ent.aliases])
                existing["source_scenes"] = _dedupe(
                    [*existing["source_scenes"], *ent.source_scenes]
                )
                existing["bound_fields"] = _dedupe(
                    [*existing["bound_fields"], *ent.bound_fields]
                )
                if ev and ev not in existing["evidence"]:
                    existing["evidence"] = "；".join(
                        p for p in (existing["evidence"], ev) if p
                    )
                if not existing["definition"]:
                    existing["definition"] = ent.definition
                if not existing["business_analysis_role"]:
                    existing["business_analysis_role"] = ent.business_analysis_role
            else:
                entities_by_id[ent.id] = {
                    "id": ent.id,
                    "domain_id": ent.domain_id or "",
                    "name": ent.name,
                    "aliases": list(ent.aliases),
                    "definition": ent.definition,
                    "business_analysis_role": ent.business_analysis_role,
                    "source_scenes": list(ent.source_scenes),
                    "bound_fields": list(ent.bound_fields),
                    "evidence": ev,
                }
                entity_order.append(ent.id)

        for rel in delta.relations:
            if rel.id not in relations_by_id:
                relations_by_id[rel.id] = {
                    "id": rel.id,
                    "source_entity_id": rel.source_entity_id,
                    "relation": rel.relation,
                    "target_entity_id": rel.target_entity_id,
                    "cardinality": rel.cardinality or "",
                    "analysis_meaning": rel.analysis_meaning,
                    "description": _evidence(rel.evidence),
                }
                relation_order.append(rel.id)

        for met in delta.metrics:
            if met.id in metrics_by_id:
                existing = metrics_by_id[met.id]
                existing["source_scenes"] = _dedupe(
                    [*existing["source_scenes"], *met.source_scenes]
                )
                if met.conflict_note and met.conflict_note != "无":
                    existing["conflict_note"] = met.conflict_note
            else:
                metrics_by_id[met.id] = {
                    "id": met.id,
                    "name": met.name,
                    "domain_id": met.domain_id or "",
                    "entity_id": met.entity_id,
                    "unit": met.unit or "",
                    "aggregation": met.aggregation or "",
                    "grain": list(met.grain),
                    "time_basis": met.time_basis or "",
                    "comparability": met.comparability or "",
                    "formula": met.formula or "",
                    "zero_policy": "",
                    "analysis_meaning": met.analysis_meaning,
                    "interpretation": _metric_interpretation(met),
                    "source_scenes": list(met.source_scenes),
                    "conflict_note": met.conflict_note or "无",
                }
                metric_order.append(met.id)

            for sref in met.source_metric_refs:
                for ev in sref.evidence:
                    row = [
                        met.id,
                        sref.scene_id,
                        sref.metric_id,
                        sref.semantic_key or "",
                        sref.section or "场景语义文档",
                        ev.quote,
                    ]
                    key = tuple(row)
                    if key not in source_ref_seen:
                        source_ref_seen.add(key)
                        source_ref_rows.append(row)

            for binding in met.scene_bindings:
                row = [binding.scene, met.id, binding.semantic_key]
                key = tuple(row)
                if key not in binding_seen:
                    binding_seen.add(key)
                    binding_rows.append(row)

        for mrel in delta.metric_relations:
            if mrel.id not in metric_rels_by_id:
                metric_rels_by_id[mrel.id] = {
                    "id": mrel.id,
                    "primary_metric_id": mrel.primary_metric_id,
                    "relation": mrel.relation,
                    "related_metric_id": mrel.related_metric_id,
                    "analysis_usage": mrel.analysis_usage,
                }
                metric_rel_order.append(mrel.id)

        for dim in delta.analysis_dimensions:
            if dim.name in dims_by_name:
                existing = dims_by_name[dim.name]
                existing["applicable_entities"] = _dedupe(
                    [*existing["applicable_entities"], *dim.applicable_entities]
                )
                existing["applicable_metrics"] = _dedupe(
                    [*existing["applicable_metrics"], *dim.applicable_metrics]
                )
                existing["caveats"] = _dedupe([*existing["caveats"], *dim.caveats])
            else:
                dims_by_name[dim.name] = {
                    "id": dim.id,
                    "name": dim.name,
                    "applicable_entities": list(dim.applicable_entities),
                    "applicable_metrics": list(dim.applicable_metrics),
                    "analysis_usage": dim.analysis_usage,
                    "caveats": list(dim.caveats),
                }
                dim_order.append(dim.name)

        for path in delta.cross_scene_analysis_paths:
            if path.id not in paths_by_id:
                paths_by_id[path.id] = {
                    "id": path.id,
                    "status": path.status,
                    "relation_type": path.relation_type,
                    "topic": path.topic,
                    "scenes": list(path.scenes),
                    "entities": list(path.entities),
                    "join_keys": list(path.join_keys),
                    "mapping_source": path.mapping_source or "",
                    "left_time_basis": path.left_time_basis or "",
                    "right_time_basis": path.right_time_basis or "",
                    "time_alignment_conditions": list(path.time_alignment_conditions),
                    "grain_alignment": list(path.grain_alignment),
                    "recommended_analysis": path.recommended_analysis,
                    "allowed_analyses": list(path.allowed_analyses),
                    "forbidden_inferences": list(path.forbidden_inferences),
                    "caveats": list(path.caveats),
                    "evidence": _evidence(path.evidence),
                }
                path_order.append(path.id)

        for join_row in _cross_scene_join_rows(delta):
            join_id = join_row[0]
            if join_id not in joins_by_id:
                joins_by_id[join_id] = join_row
                join_order.append(join_id)

        for rule in delta.result_analysis_rules:
            key = (rule.trigger.strip(), rule.guidance.strip())
            if key not in rule_seen:
                rule_seen.add(key)
                rules.append(
                    {
                        "rule_type": str(rule.rule_type or ""),
                        "trigger": rule.trigger,
                        "trigger_keywords": list(rule.trigger_keywords),
                        "applies_to_entities": list(rule.applies_to_entities),
                        "applies_to_metrics": list(rule.applies_to_metrics),
                        "guidance": rule.guidance,
                    }
                )

        for item in delta.clarification_rules:
            text = str(item or "").strip()
            if text and text not in clarification_seen:
                clarification_seen.add(text)
                clarifications.append(text)

    has_zero_policy = any(
        metrics_by_id[mid].get("zero_policy") for mid in metric_order
    )
    metric_headers = [
        "ID",
        "名称",
        "领域",
        "所属实体",
        "单位",
        "聚合方式",
        "统计粒度",
        "时间依据",
        "可比性",
        "计算公式",
        *(["零值处理"] if has_zero_policy else []),
        "分析含义",
        "常见解读",
        "来源场景",
        "冲突说明",
    ]
    metric_rows = []
    for mid in metric_order:
        m = metrics_by_id[mid]
        row = [
            m["id"],
            m["name"],
            m["domain_id"],
            m["entity_id"],
            m["unit"],
            m["aggregation"],
            _join(m["grain"]),
            m["time_basis"],
            m["comparability"],
            m["formula"],
            *([m["zero_policy"]] if has_zero_policy else []),
            m["analysis_meaning"],
            m["interpretation"],
            _join(m["source_scenes"]),
            m["conflict_note"] or "无",
        ]
        metric_rows.append(row)

    rule_section_lines = (
        [
            _table(
                ["类型", "触发条件", "触发词", "适用实体", "适用指标", "分析指导"],
                [
                    [
                        _RULE_TYPE_LABELS.get(str(r.get("rule_type") or ""), ""),
                        r["trigger"],
                        _join(r["trigger_keywords"]),
                        _join(r["applies_to_entities"]),
                        _join(r["applies_to_metrics"]),
                        r["guidance"],
                    ]
                    for r in rules
                ],
            )
        ]
        if rules
        else [
            "- 当查询结果返回后，先回答用户问题，再结合指标含义解释总量、结构、异常和建议。"
        ]
    )
    clarification_lines = (
        [f"- {item}" for item in clarifications]
        if clarifications
        else ["- 当用户问题缺少指标口径、时间口径或归属口径时，先澄清再分析。"]
    )

    sections = [
        "# 企业业务本体",
        "",
        "## 业务实体",
        "",
        _table(
            ["ID", "领域", "名称", "别名", "定义", "业务分析角色", "来源场景", "映射字段", "证据"],
            [
                [
                    entities_by_id[eid]["id"],
                    entities_by_id[eid]["domain_id"],
                    entities_by_id[eid]["name"],
                    _join(entities_by_id[eid]["aliases"]),
                    entities_by_id[eid]["definition"],
                    entities_by_id[eid]["business_analysis_role"],
                    _join(entities_by_id[eid]["source_scenes"]),
                    _join(entities_by_id[eid]["bound_fields"]),
                    entities_by_id[eid]["evidence"],
                ]
                for eid in entity_order
            ],
        ),
        "",
        "## 实体关系",
        "",
        _table(
            ["ID", "主体", "关系", "客体", "基数", "分析含义", "说明"],
            [
                [
                    relations_by_id[rid]["id"],
                    relations_by_id[rid]["source_entity_id"],
                    relations_by_id[rid]["relation"],
                    relations_by_id[rid]["target_entity_id"],
                    relations_by_id[rid]["cardinality"],
                    relations_by_id[rid]["analysis_meaning"],
                    relations_by_id[rid]["description"],
                ]
                for rid in relation_order
            ],
        ),
        "",
        "## 指标",
        "",
        _table(metric_headers, metric_rows),
        "",
        "## 指标来源追溯",
        "",
        _table(
            ["全局指标", "场景", "场景级指标", "语义键", "语义文档区段", "证据"],
            source_ref_rows,
        ),
        "",
        "## 指标关系",
        "",
        _table(
            ["ID", "主指标", "关系", "关联指标", "分析用途"],
            [
                [
                    metric_rels_by_id[mrid]["id"],
                    metric_rels_by_id[mrid]["primary_metric_id"],
                    metric_rels_by_id[mrid]["relation"],
                    metric_rels_by_id[mrid]["related_metric_id"],
                    metric_rels_by_id[mrid]["analysis_usage"],
                ]
                for mrid in metric_rel_order
            ],
        ),
        "",
        "## 分析维度",
        "",
        _table(
            ["维度", "适用实体", "适用指标", "分析用途", "注意事项"],
            [
                [
                    dims_by_name[name]["name"],
                    _join(dims_by_name[name]["applicable_entities"]),
                    _join(dims_by_name[name]["applicable_metrics"]),
                    dims_by_name[name]["analysis_usage"],
                    _join(dims_by_name[name]["caveats"]),
                ]
                for name in dim_order
            ],
        ),
        "",
        "## 场景绑定",
        "",
        _table(["场景", "Ontology 对象", "场景语义键"], binding_rows),
        "",
        "## 跨场景分析路径",
        "",
        _table(
            [
                "ID",
                "状态",
                "关系类型",
                "分析主题",
                "涉及场景",
                "关联实体",
                "关联键",
                "映射依据",
                "左侧时间依据",
                "右侧时间依据",
                "时间对齐条件",
                "粒度对齐条件",
                "推荐分析方式",
                "允许分析",
                "禁止推断",
                "注意事项",
                "证据",
            ],
            [
                [
                    paths_by_id[pid]["id"],
                    paths_by_id[pid]["status"],
                    paths_by_id[pid]["relation_type"],
                    paths_by_id[pid]["topic"],
                    _join(paths_by_id[pid]["scenes"]),
                    _join(paths_by_id[pid]["entities"]),
                    _join(paths_by_id[pid]["join_keys"]),
                    paths_by_id[pid]["mapping_source"],
                    paths_by_id[pid]["left_time_basis"],
                    paths_by_id[pid]["right_time_basis"],
                    _join(paths_by_id[pid]["time_alignment_conditions"]),
                    _join(paths_by_id[pid]["grain_alignment"]),
                    paths_by_id[pid]["recommended_analysis"],
                    _join(paths_by_id[pid]["allowed_analyses"]),
                    _join(paths_by_id[pid]["forbidden_inferences"]),
                    _join(paths_by_id[pid]["caveats"]),
                    paths_by_id[pid]["evidence"],
                ]
                for pid in path_order
            ],
        ),
        "",
        "## 跨场景关联",
        "",
        _table(
            [
                "ID",
                "状态",
                "关系类型",
                "左侧场景",
                "右侧场景",
                "业务实体",
                "关联键",
                "映射依据",
                "左侧时间依据",
                "右侧时间依据",
                "时间对齐条件",
                "粒度",
                "粒度对齐条件",
                "业务含义",
                "允许分析",
                "禁止推断",
                "证据",
            ],
            [joins_by_id[jid] for jid in join_order],
        ),
        "",
        "## 查询结果分析规则",
        "",
        *rule_section_lines,
        "",
        "## 需求澄清规则",
        "",
        *clarification_lines,
        "",
    ]

    counts = {
        "entity_count": len(entity_order),
        "metric_count": len(metric_order),
        "relation_count": len(relation_order),
        "analysis_rule_count": len(rules),
    }
    return with_managed_frontmatter("\n".join(sections), revision), counts


__all__ = [
    "BaseOntologyState",
    "build_existing_catalog",
    "merge_base_and_delta_markdown",
    "parse_base_ontology_state",
    "prune_scenes_from_base",
]
