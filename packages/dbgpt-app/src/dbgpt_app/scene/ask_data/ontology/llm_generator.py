"""LLM-backed analysis Ontology generator."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from typing import Any, Callable

from pydantic import ValidationError

from ..query.capabilities import build_query_capabilities
from ..scene.markdown import SemanticMarkdownParser, split_scene_documents
from .generator import _normalize_source
from .incremental import (
    build_existing_catalog,
    merge_base_and_delta_markdown,
    parse_base_ontology_state,
    prune_scenes_from_base,
)
from .llm_prompts import (
    build_global_synthesis_prompt,
    build_incremental_synthesis_prompt,
    build_scene_extraction_prompt,
)
from .llm_renderer import render_ontology_markdown_from_synthesis
from .llm_schemas import (
    Evidence,
    GenerateFn,
    GlobalOntologySynthesis,
    OntologyGenerationResult,
    OntologySceneSource,
    SceneBinding,
    SceneOntologyExtraction,
    SourceMetricRef,
)
from .llm_validator import (
    OntologyLLMValidationError,
    validate_global_synthesis,
    validate_scene_extraction,
    validate_sources_have_semantic_md,
)

EXTRACTOR_VERSION = "1"


class OntologyLLMGenerationError(ValueError):
    def __init__(self, code: str, message: str, *, error_pos: int | None = None):
        self.code = code
        self.error_pos = error_pos
        super().__init__(message)


def _source_semantic_hash(source: OntologySceneSource) -> str:
    if source.semantic_md_hash and source.semantic_md_hash.strip():
        return source.semantic_md_hash.strip()
    digest = hashlib.sha256(source.semantic_md.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def _default_extract_concurrency() -> int:
    raw = os.getenv("DATAMAN_ONTOLOGY_EXTRACT_CONCURRENCY", "2").strip()
    try:
        return max(1, min(8, int(raw)))
    except ValueError:
        return 2


def _emit_progress(
    callback: Callable[[dict[str, Any]], None] | None, payload: dict[str, Any]
) -> None:
    if callback is None:
        return
    try:
        callback(payload)
    except Exception:
        pass


class OntologyLLMGenerator:
    """Run LLM understanding first; render Markdown only after schema validation."""

    def __init__(self, generate: GenerateFn):
        self._generate = generate

    async def extract_scenes(
        self,
        sources: list[OntologySceneSource],
        *,
        cache_get: Callable[[str, str, str], dict[str, Any] | None] | None = None,
        cache_set: Callable[..., Any] | None = None,
        force_reextract: bool = False,
        max_concurrency: int | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[list[SceneOntologyExtraction], list[str], dict[str, int]]:
        validate_sources_have_semantic_md(sources)
        if not sources:
            return [], [], {"cached_scene_count": 0, "extracted_scene_count": 0}

        concurrency = max(1, max_concurrency or _default_extract_concurrency())
        semaphore = asyncio.Semaphore(concurrency)
        results: list[tuple[SceneOntologyExtraction, list[str], bool] | None] = [
            None
        ] * len(sources)

        async def _extract_one(index: int, source: OntologySceneSource) -> None:
            sem_hash = _source_semantic_hash(source)
            scene_label = source.name or source.scene_id
            if not force_reextract and cache_get is not None:
                try:
                    cached = cache_get(
                        scene_id=source.scene_id,
                        semantic_md_hash=sem_hash,
                        extractor_version=EXTRACTOR_VERSION,
                    )
                except Exception:
                    cached = None
                if isinstance(cached, dict) and cached.get("extraction"):
                    try:
                        extraction = SceneOntologyExtraction.model_validate(
                            cached["extraction"]
                        )
                        if (
                            extraction.scene_id == source.scene_id
                            and extraction.domain_id == source.domain_id
                        ):
                            cached_warnings = list(cached.get("warnings") or [])
                            _emit_progress(
                                progress_callback,
                                {
                                    "event": "scene_cached",
                                    "scene_id": source.scene_id,
                                    "scene_name": scene_label,
                                },
                            )
                            results[index] = (extraction, cached_warnings, True)
                            return
                    except ValidationError:
                        pass

            async with semaphore:
                _emit_progress(
                    progress_callback,
                    {
                        "event": "scene_extracting",
                        "scene_id": source.scene_id,
                        "scene_name": scene_label,
                    },
                )
                prompt = build_scene_extraction_prompt(source)
                extraction, scene_warnings = await self._generate_scene_extraction(
                    prompt, source, progress_callback=progress_callback
                )
                if cache_set is not None:
                    try:
                        cache_set(
                            scene_id=source.scene_id,
                            semantic_md_hash=sem_hash,
                            extractor_version=EXTRACTOR_VERSION,
                            snapshot_id=source.snapshot_id,
                            extraction=extraction.model_dump(mode="json"),
                            warnings=scene_warnings,
                        )
                    except Exception:
                        pass
                _emit_progress(
                    progress_callback,
                    {
                        "event": "scene_extracted",
                        "scene_id": source.scene_id,
                        "scene_name": scene_label,
                    },
                )
                results[index] = (extraction, scene_warnings, False)

        await asyncio.gather(
            *(_extract_one(idx, src) for idx, src in enumerate(sources))
        )

        extractions: list[SceneOntologyExtraction] = []
        warnings: list[str] = []
        cached_count = 0
        extracted_count = 0
        for entry in results:
            assert entry is not None
            extraction, scene_warnings, from_cache = entry
            extractions.append(extraction)
            warnings.extend(scene_warnings)
            if from_cache:
                cached_count += 1
            else:
                extracted_count += 1

        return (
            extractions,
            warnings,
            {
                "cached_scene_count": cached_count,
                "extracted_scene_count": extracted_count,
            },
        )

    async def generate(
        self,
        sources: list[OntologySceneSource],
        *,
        revision: int,
        base_revision: int | None = None,
        cache_get: Callable[[str, str, str], dict[str, Any] | None] | None = None,
        cache_set: Callable[..., Any] | None = None,
        force_reextract: bool = False,
        max_concurrency: int | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> OntologyGenerationResult:
        extractions, warnings, stats = await self.extract_scenes(
            sources,
            cache_get=cache_get,
            cache_set=cache_set,
            force_reextract=force_reextract,
            max_concurrency=max_concurrency,
            progress_callback=progress_callback,
        )

        _emit_progress(
            progress_callback,
            {"event": "synthesizing_global", "strategy": "full"},
        )
        prompt = build_global_synthesis_prompt(extractions)
        synthesis, global_warnings = await self._generate_global_synthesis(
            prompt,
            sources,
            extractions,
            progress_callback=progress_callback,
        )
        warnings.extend(global_warnings)
        warnings.extend(
            f"未确认事项：{item}"
            for item in synthesis.unresolved_questions
            if str(item).strip()
        )
        markdown = render_ontology_markdown_from_synthesis(synthesis, revision=revision)
        return OntologyGenerationResult(
            markdown=markdown,
            synthesis=synthesis,
            mode="llm",
            strategy="full",
            base_revision=base_revision,
            source_count=len(sources),
            cached_scene_count=stats["cached_scene_count"],
            extracted_scene_count=stats["extracted_scene_count"],
            entity_count=len(synthesis.entities),
            metric_count=len(synthesis.metrics),
            relation_count=len(synthesis.relations),
            analysis_rule_count=len(synthesis.result_analysis_rules),
            warnings=sorted(set(warnings)),
            raw={
                "scene_extractions": [
                    item.model_dump(mode="json") for item in extractions
                ],
                "synthesis": synthesis.model_dump(mode="json"),
            },
        )

    async def generate_incremental(
        self,
        sources: list[OntologySceneSource],
        *,
        revision: int,
        base_markdown: str,
        base_revision: int | None,
        base_source_snapshots: list[dict[str, Any]],
        excluded_events: list[dict[str, Any]] | None = None,
        cache_get: Callable[[str, str, str], dict[str, Any] | None] | None = None,
        cache_set: Callable[..., Any] | None = None,
        force_reextract: bool = False,
        max_concurrency: int | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> OntologyGenerationResult:
        validate_sources_have_semantic_md(sources)
        base_state = parse_base_ontology_state(base_markdown)
        previous_by_id = {
            str(item.get("scene_id")): item
            for item in (base_source_snapshots or [])
            if isinstance(item, dict) and item.get("scene_id")
        }
        incoming_by_id = {src.scene_id: src for src in sources}

        added_ids: set[str] = set()
        changed_ids: set[str] = set()
        removed_ids: set[str] = set()
        unchanged_ids: set[str] = set()

        for scene_id in sorted(set(previous_by_id) | set(incoming_by_id)):
            before = previous_by_id.get(scene_id)
            after = incoming_by_id.get(scene_id)
            if before is None and after is not None:
                added_ids.add(scene_id)
            elif before is not None and after is None:
                removed_ids.add(scene_id)
            elif before is not None and after is not None:
                before_snap = str(before.get("snapshot_id") or "")
                before_hash = str(before.get("semantic_md_hash") or "")
                after_snap = str(after.snapshot_id or "")
                after_hash = _source_semantic_hash(after)
                if (before_snap and after_snap and before_snap != after_snap) or (
                    before_hash and after_hash and before_hash != after_hash
                ):
                    changed_ids.add(scene_id)
                else:
                    unchanged_ids.add(scene_id)

        # Fallback to full synthesis when there is no reusable base or nothing changed.
        if (
            base_state.is_empty()
            or not unchanged_ids
            or not (added_ids or changed_ids or removed_ids)
        ):
            return await self.generate(
                sources,
                revision=revision,
                base_revision=base_revision,
                cache_get=cache_get,
                cache_set=cache_set,
                force_reextract=force_reextract,
                max_concurrency=max_concurrency,
                progress_callback=progress_callback,
            )

        for sid in sorted(unchanged_ids):
            src = incoming_by_id[sid]
            _emit_progress(
                progress_callback,
                {
                    "event": "scene_reused",
                    "scene_id": sid,
                    "scene_name": src.name or sid,
                },
            )

        pruned_state = prune_scenes_from_base(base_state, removed_ids | changed_ids)
        target_ids = added_ids | changed_ids

        # Removal-only incremental update: deterministic prune without LLM calls.
        if not target_ids:
            markdown, counts = merge_base_and_delta_markdown(
                pruned_state, None, revision=revision
            )
            return OntologyGenerationResult(
                markdown=markdown,
                synthesis=None,
                mode="llm",
                strategy="incremental",
                base_revision=base_revision,
                source_count=len(sources),
                cached_scene_count=len(unchanged_ids),
                extracted_scene_count=0,
                entity_count=counts["entity_count"],
                metric_count=counts["metric_count"],
                relation_count=counts["relation_count"],
                analysis_rule_count=counts["analysis_rule_count"],
                warnings=[],
                raw={"removed_scene_ids": sorted(removed_ids)},
            )

        target_sources = [src for src in sources if src.scene_id in target_ids]
        target_extractions, warnings, stats = await self.extract_scenes(
            target_sources,
            cache_get=cache_get,
            cache_set=cache_set,
            force_reextract=force_reextract,
            max_concurrency=max_concurrency,
            progress_callback=progress_callback,
        )

        _emit_progress(
            progress_callback,
            {"event": "synthesizing_global", "strategy": "incremental"},
        )
        existing_catalog = build_existing_catalog(
            pruned_state,
            kept_scene_ids=sorted(unchanged_ids),
            excluded_events=excluded_events,
        )
        prompt = build_incremental_synthesis_prompt(
            existing_catalog=existing_catalog,
            changed_extractions=target_extractions,
            allowed_scene_ids=sorted(incoming_by_id),
        )
        delta, global_warnings = await self._generate_global_synthesis(
            prompt,
            sources,
            target_extractions,
            existing_entity_ids=pruned_state.entity_ids(),
            existing_metric_ids=pruned_state.metric_ids(),
            progress_callback=progress_callback,
        )
        warnings.extend(global_warnings)
        warnings.extend(
            f"未确认事项：{item}"
            for item in delta.unresolved_questions
            if str(item).strip()
        )
        markdown, counts = merge_base_and_delta_markdown(
            pruned_state, delta, revision=revision
        )
        return OntologyGenerationResult(
            markdown=markdown,
            synthesis=delta,
            mode="llm",
            strategy="incremental",
            base_revision=base_revision,
            source_count=len(sources),
            cached_scene_count=len(unchanged_ids) + stats["cached_scene_count"],
            extracted_scene_count=stats["extracted_scene_count"],
            entity_count=counts["entity_count"],
            metric_count=counts["metric_count"],
            relation_count=counts["relation_count"],
            analysis_rule_count=counts["analysis_rule_count"],
            warnings=sorted(set(warnings)),
            raw={
                "kept_scene_ids": sorted(unchanged_ids),
                "changed_scene_ids": sorted(target_ids),
                "removed_scene_ids": sorted(removed_ids),
                "scene_extractions": [
                    item.model_dump(mode="json") for item in target_extractions
                ],
                "delta_synthesis": delta.model_dump(mode="json"),
            },
        )

    async def _generate_scene_extraction(
        self,
        prompt: str,
        source: OntologySceneSource,
        *,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[SceneOntologyExtraction, list[str]]:
        allowed_scenes = [source.scene_id]
        current_prompt = prompt
        last_text = ""
        for attempt in range(2):
            if attempt > 0:
                _emit_progress(
                    progress_callback,
                    {
                        "event": "scene_retrying",
                        "scene_id": source.scene_id,
                        "scene_name": source.name or source.scene_id,
                        "attempt": attempt + 1,
                    },
                )
            text = await self._safe_generate(current_prompt, "ONTOLOGY_LLM_UNAVAILABLE")
            last_text = text
            try:
                extraction = _parse_model_json(
                    text, SceneOntologyExtraction, "ONTOLOGY_LLM_INVALID_JSON"
                )
                return extraction, validate_scene_extraction(extraction, source)
            except (OntologyLLMGenerationError, OntologyLLMValidationError) as exc:
                if attempt >= 1 or not _retryable_generation_error(exc):
                    raise
                current_prompt = _repair_prompt(
                    prompt,
                    last_text,
                    exc,
                    allowed_scenes=allowed_scenes,
                    hint="单场景抽取只能引用当前输入场景。",
                )
        raise OntologyLLMGenerationError(
            "ONTOLOGY_GENERATION_VALIDATION_FAILED",
            "模型生成内容未通过校验。",
        )

    async def _generate_global_synthesis(
        self,
        prompt: str,
        sources: list[OntologySceneSource],
        extractions: list[SceneOntologyExtraction],
        *,
        existing_entity_ids: set[str] | None = None,
        existing_metric_ids: set[str] | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[GlobalOntologySynthesis, list[str]]:
        allowed_scenes = sorted(source.scene_id for source in sources)
        current_prompt = prompt
        last_text = ""
        for attempt in range(2):
            if attempt > 0:
                _emit_progress(
                    progress_callback,
                    {
                        "event": "global_retrying",
                        "attempt": attempt + 1,
                    },
                )
            text = await self._safe_generate(current_prompt, "ONTOLOGY_LLM_UNAVAILABLE")
            last_text = text
            try:
                synthesis = _parse_model_json(
                    text, GlobalOntologySynthesis, "ONTOLOGY_LLM_INVALID_JSON"
                )
                _backfill_from_scene_extractions(synthesis, extractions)
                return synthesis, validate_global_synthesis(
                    synthesis,
                    sources,
                    extractions,
                    existing_entity_ids=existing_entity_ids,
                    existing_metric_ids=existing_metric_ids,
                )
            except (OntologyLLMGenerationError, OntologyLLMValidationError) as exc:
                if attempt >= 1 or not _retryable_generation_error(exc):
                    raise
                current_prompt = _repair_prompt(
                    prompt,
                    last_text,
                    exc,
                    allowed_scenes=allowed_scenes,
                    hint=(
                        "全局归并只能引用 allowed_scene_ids 中的场景；"
                        "不要新增未输入的业务系统或场景。"
                    ),
                )
        raise OntologyLLMGenerationError(
            "ONTOLOGY_GENERATION_VALIDATION_FAILED",
            "模型生成内容未通过校验。",
        )

    async def _safe_generate(self, prompt: str, code: str) -> str:
        try:
            return await self._generate(prompt)
        except OntologyLLMGenerationError:
            raise
        except OntologyLLMValidationError:
            raise
        except Exception as exc:
            raise OntologyLLMGenerationError(
                code, f"模型暂时不可用，未生成草稿：{exc}"
            ) from exc


def normalize_scene_sources(scene_sources: list[Any]) -> list[OntologySceneSource]:
    sources: list[OntologySceneSource] = []
    for source in scene_sources:
        normalized = _normalize_source(source)
        scene_id = str(normalized.get("scene_id") or "")
        if not scene_id:
            continue
        semantic_md = str(normalized.get("semantic_md") or "")
        parsed = None
        try:
            parsed = (
                SemanticMarkdownParser().parse(semantic_md)
                if semantic_md.strip()
                else None
            )
        except Exception:
            parsed = None
        documents = normalized.get("documents") or {}
        split_documents = split_scene_documents(parsed.body_markdown) if parsed else {}
        documents = {
            **split_documents,
            **{
                key: value
                for key, value in documents.items()
                if isinstance(value, str) and value.strip()
            },
        }
        config = parsed.config if parsed else None
        capability_snapshot = {
            "runtime_config": {
                "documents": {
                    **documents,
                    "semantic_md": semantic_md,
                }
            }
        }
        capabilities = build_query_capabilities(capability_snapshot)
        query_capabilities = {
            "dimensions": [
                {
                    "key": item.get("key"),
                    "name": item.get("name") or item.get("key"),
                    "semantic_key": item.get("semantic_key") or item.get("key"),
                    "aliases": list(item.get("aliases") or []),
                }
                for item in capabilities.dimensions
            ],
            "metrics": [
                {
                    "key": item.get("key"),
                    "name": item.get("name") or item.get("key"),
                    "semantic_key": item.get("semantic_key") or item.get("key"),
                    "aggregation": item.get("aggregation"),
                    "unit": item.get("unit"),
                    "grain": item.get("grain"),
                    "time_basis": item.get("time_basis"),
                }
                for item in capabilities.metrics
            ],
            "time": {
                "name": capabilities.time.get("name"),
                "granularities": list(capabilities.time.get("granularities") or []),
            }
            if config or capabilities.time
            else {},
        }
        sources.append(
            OntologySceneSource(
                scene_id=scene_id,
                domain_id=normalized.get("domain_id"),
                snapshot_id=str(normalized.get("snapshot_id") or ""),
                revision_id=str(normalized.get("revision_id") or ""),
                semantic_md_hash=str(normalized.get("semantic_md_hash") or ""),
                semantic_md=semantic_md,
                data_dictionary_md=str(documents.get("data_dictionary_md") or ""),
                business_semantics_md=str(documents.get("business_semantics_md") or ""),
                query_capabilities=query_capabilities,
                name=str(normalized.get("name") or "") or None,
                description=str(normalized.get("description") or "") or None,
            )
        )
    return sorted(sources, key=lambda item: item.scene_id)


def _parse_model_json(text: str, model, error_code: str):
    extracted = _extract_json(text)
    try:
        payload = json.loads(extracted)
    except json.JSONDecodeError as exc:
        raise OntologyLLMGenerationError(
            error_code,
            f"模型输出格式不合法，请重试：{exc}",
            error_pos=exc.pos,
        ) from exc
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise OntologyLLMGenerationError(
            "ONTOLOGY_LLM_SCHEMA_INVALID", f"模型输出字段不符合 schema：{exc}"
        ) from exc


def _extract_json(text: str) -> str:
    value = str(text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", value, flags=re.DOTALL)
    if fenced:
        value = fenced.group(1).strip()
    if value.startswith("{") and value.endswith("}"):
        return value
    start = value.find("{")
    end = value.rfind("}")
    if start >= 0 and end > start:
        return value[start : end + 1]
    return value


def _retryable_generation_error(
    exc: OntologyLLMGenerationError | OntologyLLMValidationError,
) -> bool:
    code = getattr(exc, "code", "")
    return code in {
        "ONTOLOGY_LLM_INVALID_JSON",
        "ONTOLOGY_LLM_SCHEMA_INVALID",
        "ONTOLOGY_LLM_REFERENCE_INVALID",
        "ONTOLOGY_LLM_EVIDENCE_INVALID",
        "ONTOLOGY_METRIC_SOURCE_INVALID",
    }


def _dedupe_evidence(items: list[Evidence]) -> list[Evidence]:
    seen: set[tuple[str, str]] = set()
    result: list[Evidence] = []
    for item in items:
        key = (item.scene_id, item.quote.strip())
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _strip_domain_prefix(object_id: str, domain_id: str | None) -> str:
    if domain_id and object_id.startswith(f"{domain_id}."):
        return object_id[len(domain_id) + 1 :]
    return object_id


def _backfill_from_scene_extractions(
    synthesis: GlobalOntologySynthesis,
    extractions: list[SceneOntologyExtraction],
) -> None:
    """Deterministically backfill Stage-1 validated evidence, sections, and bindings.

    Only fills empty fields so explicit invalid quotes supplied by a model or
    test are still caught by ``validate_global_synthesis``.
    """
    extraction_by_scene = {item.scene_id: item for item in extractions}

    # 1. Entities: resolve source_entity_refs (or exact local_id/name match) for evidence & bound_fields.
    for entity in synthesis.entities:
        matched_entities: list[tuple[str, Any]] = []
        if entity.source_entity_refs:
            for ref in entity.source_entity_refs:
                ext = extraction_by_scene.get(ref.scene_id)
                if ext is None:
                    continue
                cand = next(
                    (e for e in ext.entities if e.local_id == ref.local_id), None
                )
                if cand is not None:
                    matched_entities.append((ref.scene_id, cand))
                    if ref.scene_id not in entity.source_scenes:
                        entity.source_scenes.append(ref.scene_id)
        elif not entity.evidence or not entity.bound_fields:
            bare_id = _strip_domain_prefix(entity.id, entity.domain_id)
            for sid in entity.source_scenes:
                ext = extraction_by_scene.get(sid)
                if ext is None:
                    continue
                cand = next(
                    (
                        e
                        for e in ext.entities
                        if e.local_id == entity.id
                        or e.local_id == bare_id
                        or e.name == entity.name
                    ),
                    None,
                )
                if cand is not None:
                    matched_entities.append((sid, cand))

        if matched_entities:
            if not entity.evidence:
                collected: list[Evidence] = []
                for _, cand in matched_entities:
                    collected.extend(cand.evidence)
                entity.evidence = _dedupe_evidence(collected)
            if not entity.bound_fields:
                fields: list[str] = []
                for sid, cand in matched_entities:
                    for raw_field in cand.bound_fields:
                        f = str(raw_field or "").strip()
                        if not f:
                            continue
                        if "." not in f:
                            f = f"{sid}.{f}"
                        if f not in fields:
                            fields.append(f)
                entity.bound_fields = fields

    # 2. Relations: resolve source_relation_refs (or exact local_id match) for evidence.
    for relation in synthesis.relations:
        if relation.evidence:
            continue
        matched_rels: list[Any] = []
        if relation.source_relation_refs:
            for ref in relation.source_relation_refs:
                ext = extraction_by_scene.get(ref.scene_id)
                if ext is None:
                    continue
                cand = next(
                    (r for r in ext.relations if r.local_id == ref.local_id), None
                )
                if cand is not None:
                    matched_rels.append(cand)
        else:
            for ext in extractions:
                cand = next(
                    (r for r in ext.relations if r.local_id == relation.id), None
                )
                if cand is not None:
                    matched_rels.append(cand)
        if matched_rels:
            collected_rel_ev: list[Evidence] = []
            for cand in matched_rels:
                collected_rel_ev.extend(cand.evidence)
            relation.evidence = _dedupe_evidence(collected_rel_ev)

    # 3. Metrics: legacy exact binding fallback + deterministic Stage-1 ref backfill.
    for metric in synthesis.metrics:
        if not metric.source_metric_refs:
            refs: list[SourceMetricRef] = []
            for binding in metric.scene_bindings:
                extraction = extraction_by_scene.get(binding.scene)
                if extraction is None:
                    continue
                candidate = next(
                    (
                        item
                        for item in extraction.metrics
                        if item.local_id == binding.semantic_key
                        or item.semantic_key == binding.semantic_key
                    ),
                    None,
                )
                if candidate is None or not candidate.evidence:
                    continue
                section = (
                    next((ev.section for ev in candidate.evidence if ev.section), None)
                    or "场景语义文档"
                )
                refs.append(
                    SourceMetricRef(
                        scene_id=binding.scene,
                        metric_id=candidate.local_id,
                        semantic_key=candidate.semantic_key,
                        section=section,
                        evidence=list(candidate.evidence),
                    )
                )
            metric.source_metric_refs = refs

        for sref in metric.source_metric_refs:
            extraction = extraction_by_scene.get(sref.scene_id)
            if extraction is None:
                continue
            candidate = next(
                (item for item in extraction.metrics if item.local_id == sref.metric_id),
                None,
            )
            if candidate is None:
                candidate = next(
                    (
                        item
                        for item in extraction.metrics
                        if item.semantic_key and item.semantic_key == sref.metric_id
                    ),
                    None,
                )
                if candidate is not None:
                    sref.metric_id = candidate.local_id
            if candidate is None:
                continue
            if not sref.semantic_key and candidate.semantic_key:
                sref.semantic_key = candidate.semantic_key
            if not sref.section:
                sref.section = (
                    next((ev.section for ev in candidate.evidence if ev.section), None)
                    or "场景语义文档"
                )
            if not sref.evidence and candidate.evidence:
                sref.evidence = list(candidate.evidence)
            if sref.scene_id not in metric.source_scenes:
                metric.source_scenes.append(sref.scene_id)

        if not metric.evidence:
            collected_metric_ev: list[Evidence] = []
            for sref in metric.source_metric_refs:
                collected_metric_ev.extend(sref.evidence)
            metric.evidence = _dedupe_evidence(collected_metric_ev)

        if not metric.scene_bindings:
            seen_bindings: set[tuple[str, str]] = set()
            for sref in metric.source_metric_refs:
                if sref.semantic_key:
                    bkey = (sref.scene_id, sref.semantic_key)
                    if bkey not in seen_bindings:
                        seen_bindings.add(bkey)
                        metric.scene_bindings.append(
                            SceneBinding(scene=sref.scene_id, semantic_key=sref.semantic_key)
                        )


# Backward-compatible alias for any external caller or test.
_backfill_exact_metric_sources = _backfill_from_scene_extractions


def _repair_prompt(
    original_prompt: str,
    previous_output: str,
    exc: OntologyLLMGenerationError | OntologyLLMValidationError,
    *,
    allowed_scenes: list[str],
    hint: str,
) -> str:
    error_pos = getattr(exc, "error_pos", None)
    excerpt = _format_previous_output_excerpt(previous_output, error_pos=error_pos)
    return f"""{original_prompt}

上一次输出没有通过后端校验，请只返回修正后的 JSON，不要解释。

校验错误：
- code: {getattr(exc, "code", type(exc).__name__)}
- message: {str(exc)}

硬性约束：
- {hint}
- allowed_scene_ids: {json.dumps(allowed_scenes, ensure_ascii=False)}
- source_scenes、scenes、Evidence.scene_id 必须来自 allowed_scene_ids。
- scene_bindings.scene 也必须来自 allowed_scene_ids。
- 无法确认跨场景路径时，将 cross_scene_analysis_paths 设为空数组。
- 不要编造其他系统或场景。

上一次输出：
{excerpt}
"""


def _format_previous_output_excerpt(
    value: str, *, max_chars: int = 20000, error_pos: int | None = None
) -> str:
    text = str(value or "")
    if len(text) <= max_chars:
        return text
    if error_pos is not None and error_pos > max_chars - 4000:
        head = text[:4000]
        win_start = max(4000, error_pos - 4000)
        win_end = min(len(text), error_pos + 4000)
        window = text[win_start:win_end]
        tail_start = max(win_end, len(text) - 4000)
        tail = text[tail_start:] if tail_start < len(text) else ""
        parts = [
            head,
            f"\n...<omitted {win_start - 4000} chars>...\n",
            f"<<<错误位置附近（char {win_start}..{win_end}）>>>\n{window}",
        ]
        if tail:
            parts.append(f"\n...<tail {len(text) - tail_start} chars>...\n{tail}")
        return "".join(parts)
    return text[:max_chars] + "\n...<truncated>..."


def _truncate(value: str, max_chars: int) -> str:
    return _format_previous_output_excerpt(value, max_chars=max_chars)


__all__ = [
    "EXTRACTOR_VERSION",
    "OntologyLLMGenerationError",
    "OntologyLLMGenerator",
    "normalize_scene_sources",
]
