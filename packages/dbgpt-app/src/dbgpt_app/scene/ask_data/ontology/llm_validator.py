"""Validation for LLM-generated Ontology JSON."""

from __future__ import annotations

import json

import re

from ..scene.markdown import SemanticMarkdownParser, split_scene_documents
from .generator import scene_semantic_keys_from_source
from .llm_schemas import (
    GlobalOntologySynthesis,
    OntologySceneSource,
    SceneOntologyExtraction,
)


class OntologyLLMValidationError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def validate_sources_have_semantic_md(sources: list[OntologySceneSource]) -> None:
    missing = [source.scene_id for source in sources if not source.semantic_md.strip()]
    if missing:
        raise OntologyLLMValidationError(
            "ONTOLOGY_SOURCE_SEMANTIC_MD_MISSING",
            f"场景语义文档缺失，无法生成本体：{', '.join(sorted(missing))}",
        )


def validate_scene_extraction(
    extraction: SceneOntologyExtraction,
    source: OntologySceneSource,
) -> list[str]:
    warnings: list[str] = []
    if extraction.scene_id != source.scene_id:
        raise OntologyLLMValidationError(
            "ONTOLOGY_LLM_REFERENCE_INVALID",
            f"模型输出的 scene_id 与输入不一致：{extraction.scene_id}",
        )
    if extraction.domain_id != source.domain_id:
        raise OntologyLLMValidationError(
            "ONTOLOGY_LLM_DOMAIN_INVALID",
            f"场景 {source.scene_id} 的抽取结果必须保留 domain_id={source.domain_id!r}。",
        )
    entity_ids = {entity.local_id for entity in extraction.entities}
    for metric in extraction.metrics:
        _assert_metric_evidence(metric.evidence, source, metric_name=metric.name)
        if (
            metric.owner_entity_local_id
            and metric.owner_entity_local_id not in entity_ids
        ):
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                (
                    f"指标 {metric.local_id} 引用了不存在的实体："
                    f"{metric.owner_entity_local_id}"
                ),
            )
    for relation in extraction.relations:
        if relation.source_entity_local_id not in entity_ids:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                (
                    f"关系 {relation.local_id} 的主体不存在："
                    f"{relation.source_entity_local_id}"
                ),
            )
        if relation.target_entity_local_id not in entity_ids:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                (
                    f"关系 {relation.local_id} 的客体不存在："
                    f"{relation.target_entity_local_id}"
                ),
            )
    for quote in _evidence_quotes(extraction):
        if not _quote_matches(quote, _source_corpus(source)):
            warnings.append(
                f"场景 {source.scene_id} 的证据片段未在场景原材料中直接命中：{quote[:32]}"
            )
    return warnings


def validate_global_synthesis(
    synthesis: GlobalOntologySynthesis,
    sources: list[OntologySceneSource],
    extractions: list[SceneOntologyExtraction] | None = None,
    *,
    existing_entity_ids: set[str] | None = None,
    existing_metric_ids: set[str] | None = None,
) -> list[str]:
    scene_ids = {source.scene_id for source in sources}
    source_by_scene = {source.scene_id: source for source in sources}
    warnings: list[str] = []

    entity_ids = {entity.id for entity in synthesis.entities} | set(
        existing_entity_ids or ()
    )
    metric_ids = {metric.id for metric in synthesis.metrics} | set(
        existing_metric_ids or ()
    )
    domain_by_scene = {source.scene_id: source.domain_id for source in sources}
    extraction_by_scene = {
        extraction.scene_id: extraction for extraction in extractions or []
    }

    def assert_domain_namespace(object_id: str, domain_id: str | None) -> None:
        if domain_id and not object_id.startswith(f"{domain_id}."):
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_DOMAIN_INVALID",
                f"本体对象 {object_id} 必须使用领域命名空间 {domain_id}.。",
            )

    for entity in synthesis.entities:
        _assert_scenes(entity.source_scenes, scene_ids, entity.id)
        source_domains = {
            domain_by_scene[scene_id]
            for scene_id in entity.source_scenes
            if domain_by_scene.get(scene_id)
        }
        if len(source_domains) > 1:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_DOMAIN_INVALID",
                f"实体 {entity.id} 合并了多个领域的来源，必须拆分为领域内概念。",
            )
        effective_domain = entity.domain_id
        if source_domains and effective_domain not in source_domains:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_DOMAIN_INVALID",
                f"实体 {entity.id} 的领域与来源场景不一致。",
            )
        assert_domain_namespace(entity.id, effective_domain)
        warnings.extend(_evidence_warnings(entity.evidence, source_by_scene))
        for raw_bf in entity.bound_fields:
            cleaned_bf = str(raw_bf or "").strip().strip("`")
            if not cleaned_bf:
                continue
            normalized_bf = cleaned_bf.replace(":", ".", 1) if ":" in cleaned_bf and "." not in cleaned_bf else cleaned_bf
            if "." in normalized_bf:
                bf_scene, bf_field = normalized_bf.split(".", 1)
                _assert_scenes([bf_scene], scene_ids, entity.id)
                src_obj = source_by_scene.get(bf_scene)
                if src_obj is not None:
                    haystack = "\n".join(
                        [
                            src_obj.data_dictionary_md or "",
                            src_obj.semantic_md or "",
                            json.dumps(src_obj.query_capabilities or {}, ensure_ascii=False),
                        ]
                    )
                    if bf_field and bf_field not in haystack:
                        warnings.append(
                            f"实体 {entity.id} 的映射字段 {normalized_bf} 未在场景 {bf_scene} 的数据字典或语义文档中直接出现。"
                        )

    for metric in synthesis.metrics:
        _assert_scenes(metric.source_scenes, scene_ids, metric.id)
        source_domains = {
            domain_by_scene[scene_id]
            for scene_id in metric.source_scenes
            if domain_by_scene.get(scene_id)
        }
        if len(source_domains) > 1:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_DOMAIN_INVALID",
                f"指标 {metric.id} 合并了多个领域的来源，必须拆分为领域内指标。",
            )
        effective_domain = metric.domain_id
        if source_domains and effective_domain not in source_domains:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_DOMAIN_INVALID",
                f"指标 {metric.id} 的领域与来源场景不一致。",
            )
        assert_domain_namespace(metric.id, effective_domain)
        if not metric.source_metric_refs:
            raise OntologyLLMValidationError(
                "ONTOLOGY_METRIC_SOURCE_INVALID",
                f"指标 {metric.id} 缺少场景级指标来源追溯，不能发布。",
            )
        ref_scenes: set[str] = set()
        for source_ref in metric.source_metric_refs:
            _assert_scenes([source_ref.scene_id], scene_ids, metric.id)
            ref_scenes.add(source_ref.scene_id)
            extraction = extraction_by_scene.get(source_ref.scene_id)
            candidate = (
                next(
                    (
                        item
                        for item in extraction.metrics
                        if item.local_id == source_ref.metric_id
                    ),
                    None,
                )
                if extraction
                else None
            )
            if extractions is not None and candidate is None:
                raise OntologyLLMValidationError(
                    "ONTOLOGY_METRIC_SOURCE_INVALID",
                    (
                        f"指标 {metric.id} 的来源引用 {source_ref.scene_id}/"
                        f"{source_ref.metric_id} 不存在于对应场景级抽取结果。"
                    ),
                )
            if (
                candidate
                and source_ref.semantic_key
                and candidate.semantic_key != source_ref.semantic_key
            ):
                raise OntologyLLMValidationError(
                    "ONTOLOGY_METRIC_SOURCE_INVALID",
                    f"指标 {metric.id} 的来源语义键与场景级指标定义不一致。",
                )
            source_quotes = (
                {
                    _normalize_quote(item.quote)
                    for item in candidate.evidence
                    if item.quote
                }
                if candidate
                else set()
            )
            if not source_ref.evidence or (
                candidate
                and any(
                    evidence.scene_id != source_ref.scene_id
                    or _normalize_quote(evidence.quote) not in source_quotes
                    for evidence in source_ref.evidence
                )
            ):
                raise OntologyLLMValidationError(
                    "ONTOLOGY_METRIC_SOURCE_INVALID",
                    f"指标 {metric.id} 的来源证据必须引用场景级指标中的原始证据。",
                )
            if not str(source_ref.section or "").strip():
                raise OntologyLLMValidationError(
                    "ONTOLOGY_METRIC_SOURCE_INVALID",
                    f"指标 {metric.id} 缺少来源语义文档区段。",
                )
            candidate_sections = (
                {item.section for item in candidate.evidence if item.section}
                if candidate
                else set()
            )
            if candidate_sections and source_ref.section not in candidate_sections:
                raise OntologyLLMValidationError(
                    "ONTOLOGY_METRIC_SOURCE_INVALID",
                    f"指标 {metric.id} 的来源语义文档区段与场景级证据不一致。",
                )
        if not ref_scenes.issubset(set(metric.source_scenes)):
            raise OntologyLLMValidationError(
                "ONTOLOGY_METRIC_SOURCE_INVALID",
                f"指标 {metric.id} 的 source_scenes 未包含全部场景级来源。",
            )
        if metric.entity_id not in entity_ids:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                f"指标 {metric.id} 引用了不存在的所属实体：{metric.entity_id}",
            )
        for related_metric in metric.related_metrics:
            if related_metric not in metric_ids:
                raise OntologyLLMValidationError(
                    "ONTOLOGY_LLM_REFERENCE_INVALID",
                    f"指标 {metric.id} 引用了不存在的关联指标：{related_metric}",
                )
        for binding in metric.scene_bindings:
            if binding.scene not in scene_ids:
                raise OntologyLLMValidationError(
                    "ONTOLOGY_LLM_REFERENCE_INVALID",
                    f"指标 {metric.id} 绑定了不存在的场景：{binding.scene}",
                )
            keys = scene_semantic_keys_from_source(
                source_by_scene[binding.scene].model_dump(mode="json")
            )
            if binding.semantic_key not in keys:
                warnings.append(
                    (
                        f"指标 {metric.id} 的语义键 {binding.semantic_key} "
                        f"未在场景 {binding.scene} 中直接命中"
                    )
                )
        if not metric.evidence:
            raise OntologyLLMValidationError(
                "ONTOLOGY_METRIC_SOURCE_INVALID",
                f"指标 {metric.id} 缺少语义文档证据，不能作为本体指标。",
            )
        metric_sources = [
            source_by_scene[scene_id]
            for scene_id in metric.source_scenes
            if scene_id in source_by_scene
        ]
        if not any(
            _metric_name_is_declared(source, metric.name) for source in metric_sources
        ):
            raise OntologyLLMValidationError(
                "ONTOLOGY_METRIC_SOURCE_INVALID",
                f"指标 {metric.id} 的名称未在来源场景语义文档中明确出现，不能通过归纳或推导新增。",
            )
        for evidence in metric.evidence:
            source = source_by_scene.get(evidence.scene_id)
            if source is None:
                raise OntologyLLMValidationError(
                    "ONTOLOGY_LLM_REFERENCE_INVALID",
                    f"指标 {metric.id} 的证据引用了不存在的场景：{evidence.scene_id}",
                )
            _assert_metric_evidence([evidence], source, metric_id=metric.id)

    for relation in synthesis.relations:
        if relation.source_entity_id not in entity_ids:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                f"关系 {relation.id} 的主体不存在：{relation.source_entity_id}",
            )
        if relation.target_entity_id not in entity_ids:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                f"关系 {relation.id} 的客体不存在：{relation.target_entity_id}",
            )
        warnings.extend(_evidence_warnings(relation.evidence, source_by_scene))

    for relation in synthesis.metric_relations:
        if relation.primary_metric_id not in metric_ids:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                f"指标关系 {relation.id} 的主指标不存在：{relation.primary_metric_id}",
            )
        if relation.related_metric_id not in metric_ids:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                f"指标关系 {relation.id} 的关联指标不存在：{relation.related_metric_id}",
            )

    for dimension in synthesis.analysis_dimensions:
        unknown_entities = [
            item for item in dimension.applicable_entities if item not in entity_ids
        ]
        unknown_metrics = [
            item for item in dimension.applicable_metrics if item not in metric_ids
        ]
        if unknown_entities or unknown_metrics:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                (
                    f"分析维度 {dimension.id} 引用了不存在的实体或指标："
                    f"{', '.join(unknown_entities + unknown_metrics)}"
                ),
            )

    for path in synthesis.cross_scene_analysis_paths:
        _assert_scenes(path.scenes, scene_ids, path.id)
        if len(set(path.scenes)) < 2:
            warnings.append(
                f"跨场景路径 {path.id} 必须至少明确两个不同的来源场景；当前保持候选状态。"
            )
        if path.relation_type == "not_comparable":
            if not path.forbidden_inferences:
                warnings.append(
                    f"不可直接关联边界 {path.id} 缺少禁止推断说明，保持候选状态。"
                )
        else:
            if not path.mapping_source:
                warnings.append(f"跨场景路径 {path.id} 缺少业务映射依据，保持候选状态。")
            if (
                path.relation_type != "related_but_not_equivalent"
                and not path.join_keys
            ):
                warnings.append(f"跨场景路径 {path.id} 未提供关联键，不能作为桥接使用。")
        unknown_entities = [item for item in path.entities if item not in entity_ids]
        if unknown_entities:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                f"跨场景路径 {path.id} 引用了不存在的实体：{', '.join(unknown_entities)}",
            )
        warnings.extend(_evidence_warnings(path.evidence, source_by_scene))

    for rule in synthesis.result_analysis_rules:
        unknown_entities = [
            item for item in rule.applies_to_entities if item not in entity_ids
        ]
        unknown_metrics = [
            item for item in rule.applies_to_metrics if item not in metric_ids
        ]
        if unknown_entities or unknown_metrics:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                (
                    f"分析规则 {rule.id} 引用了不存在的实体或指标："
                    f"{', '.join(unknown_entities + unknown_metrics)}"
                ),
            )
    return warnings


def _assert_scenes(values: list[str], scene_ids: set[str], object_id: str) -> None:
    unknown = [scene_id for scene_id in values if scene_id not in scene_ids]
    if unknown:
        raise OntologyLLMValidationError(
            "ONTOLOGY_LLM_REFERENCE_INVALID",
            f"{object_id} 引用了不存在的场景：{', '.join(unknown)}",
        )


def _evidence_warnings(evidence, source_by_scene: dict[str, OntologySceneSource]):
    warnings: list[str] = []
    for item in evidence:
        source = source_by_scene.get(item.scene_id)
        if source is None:
            raise OntologyLLMValidationError(
                "ONTOLOGY_LLM_REFERENCE_INVALID",
                f"证据引用了不存在的场景：{item.scene_id}",
            )
        if not _quote_matches(item.quote, _source_corpus(source)):
            warnings.append(
                f"场景 {item.scene_id} 的证据片段未在场景原材料中直接命中：{item.quote[:32]}"
            )
    return warnings


def _source_corpus(source: OntologySceneSource) -> str:
    return "\n\n".join(
        value
        for value in (
            source.semantic_md,
            source.data_dictionary_md,
            source.business_semantics_md,
        )
        if value
    )


def _metric_source_corpus(source: OntologySceneSource) -> str:
    """Only the semantic document can substantiate a business metric."""
    front_matter = re.match(
        r"\A(?:\ufeff)?---[ \t]*\r?\n(?P<yaml>.*?)(?:\r?\n)"
        r"(?:---|\.\.\.)[ \t]*(?:\r?\n|\Z)",
        source.semantic_md,
        re.DOTALL,
    )
    business_semantics = _business_semantics_document(source)
    parts = [business_semantics]
    if front_matter:
        parts.append(front_matter.group("yaml"))
    return "\n\n".join(part for part in parts if part)


def _assert_metric_evidence(
    evidence, source, *, metric_id: str = "指标", metric_name: str | None = None
) -> None:
    corpus = _metric_source_corpus(source)
    if not evidence:
        raise OntologyLLMValidationError(
            "ONTOLOGY_METRIC_SOURCE_INVALID",
            f"{metric_id} 缺少语义文档证据，不能作为本体指标。",
        )
    invalid = [
        item.quote for item in evidence if not _quote_matches(item.quote, corpus)
    ]
    if invalid:
        raise OntologyLLMValidationError(
            "ONTOLOGY_METRIC_SOURCE_INVALID",
            f"{metric_id} 的证据未命中语义文档，指标不能由数据字典或查询能力推断。",
        )
    if metric_name and not _metric_name_is_declared(source, metric_name):
        raise OntologyLLMValidationError(
            "ONTOLOGY_METRIC_SOURCE_INVALID",
            f"指标 {metric_id} 的名称未在语义文档中明确出现，不能通过归纳或推导新增。",
        )


def _business_semantics_document(source: OntologySceneSource) -> str:
    if source.business_semantics_md.strip():
        return source.business_semantics_md
    try:
        parsed = SemanticMarkdownParser().parse(source.semantic_md)
        return split_scene_documents(parsed.body_markdown).get(
            "business_semantics_md", ""
        )
    except Exception:
        return ""


def _metric_name_is_declared(source: OntologySceneSource, name: str) -> bool:
    normalized_name = _normalize_quote(name)
    business_semantics = _normalize_quote(_business_semantics_document(source))
    if normalized_name and normalized_name in business_semantics:
        return True
    try:
        parsed = SemanticMarkdownParser().parse(source.semantic_md)
    except Exception:
        return False
    return any(
        normalized_name == _normalize_quote(metric.name or metric.key)
        or normalized_name == _normalize_quote(metric.key)
        for metric in parsed.config.metrics
    )


def _evidence_quotes(extraction: SceneOntologyExtraction) -> list[str]:
    quotes: list[str] = []
    for entity in extraction.entities:
        quotes.extend(item.quote for item in entity.evidence)
    for metric in extraction.metrics:
        quotes.extend(item.quote for item in metric.evidence)
    for relation in extraction.relations:
        quotes.extend(item.quote for item in relation.evidence)
    return quotes


def _quote_matches(quote: str, markdown: str) -> bool:
    quote = _normalize_quote(quote)
    markdown = _normalize_quote(markdown)
    if not quote:
        return True
    if quote in markdown:
        return True
    compact_quote = re.sub(r"\s+", "", quote)
    compact_markdown = re.sub(r"\s+", "", markdown)
    if compact_quote and compact_quote in compact_markdown:
        return True
    tokens = [token for token in re.split(r"[\s，。；、,.;:：|`]+", quote) if token]
    if not tokens:
        return True
    hits = sum(1 for token in tokens if token in markdown)
    return hits / len(tokens) >= 0.6


def _normalize_quote(value: str) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


__all__ = [
    "OntologyLLMValidationError",
    "validate_global_synthesis",
    "validate_scene_extraction",
    "validate_sources_have_semantic_md",
]
