"""HTTP management surface for the global business Ontology."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from dbgpt_app.openapi.api_view_model import Result

from ..ontology.fragments import scene_snapshot, source_snapshot_refs
from ..ontology.markdown import with_managed_frontmatter
from ..ontology.service import (
    OntologyConflictError,
    OntologyLifecycleService,
    OntologyServiceError,
    create_default_ontology_service,
)
from ..security import AskDataPrincipal
from .scenes import _require_admin, get_principal

router = APIRouter(prefix="/api/v1/ask-data/ontology", tags=["AskData Ontology"])
_service: OntologyLifecycleService = create_default_ontology_service()


class OntologyDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    markdown: str = Field(min_length=1)
    expected_revision: int | None = Field(default=None, ge=1)


class OntologyPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    markdown: str = Field(min_length=1)


class OntologyLayoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layout: dict[str, Any] = Field(default_factory=dict)


class OntologyDraftFromScenesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int | None = Field(default=None, ge=1)
    apply: bool = False
    mode: Literal["llm", "rules"] | None = None
    strategy: Literal["incremental", "full"] = "incremental"
    base_source: Literal["draft", "active"] = "draft"
    force_reextract: bool = False


class OntologyGenerationJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int | None = Field(default=None, ge=1)
    mode: Literal["llm", "rules"] | None = None
    strategy: Literal["incremental", "full"] = "incremental"
    base_source: Literal["draft", "active"] = "draft"
    force_reextract: bool = False


class OntologyPublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)


class OntologyReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: Literal["node", "edge"]
    target_id: str = Field(min_length=1, max_length=128)
    decision: Literal["confirmed", "rejected", "candidate"]
    expected_fingerprint: str = Field(min_length=1, max_length=128)
    comment: str = Field(default="", max_length=2000)


class OntologyBatchReviewItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: Literal["node", "edge"]
    target_id: str = Field(min_length=1, max_length=128)
    expected_fingerprint: str = Field(min_length=1, max_length=128)


class OntologyBatchReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[OntologyBatchReviewItem] = Field(min_length=1, max_length=500)
    decision: Literal["confirmed", "rejected", "candidate"] = "confirmed"
    comment: str = Field(default="", max_length=2000)


class OntologyExcludeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_type: Literal["node", "edge"]
    target_id: str = Field(min_length=1, max_length=128)
    expected_fingerprint: str = Field(min_length=1, max_length=128)
    comment: str = Field(min_length=1, max_length=2000)


class OntologyApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_content_hash: str = Field(min_length=1, max_length=128)


class OntologyMetricCleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=1)


class DefaultModelRequest(BaseModel):
    model_name: str = Field(min_length=1)


def configure_ontology_service(service: OntologyLifecycleService) -> None:
    global _service
    _service = service


def get_ontology_service() -> OntologyLifecycleService:
    return _service


def _default_model_path():
    from pathlib import Path

    return Path("pilot/meta_data/default_model.json")


@router.get("/default-model")
def get_default_model():
    import json

    path = _default_model_path()
    if not path.exists():
        return Result.succ({"model_name": None})
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("model_name")
    except Exception:
        value = None
    return Result.succ({"model_name": value})


@router.put("/default-model")
def set_default_model(
    payload: DefaultModelRequest,
    principal: AskDataPrincipal = Depends(get_principal),
):
    import json

    _require_admin(principal)
    path = _default_model_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"model_name": payload.model_name}), encoding="utf-8")
    return Result.succ({"model_name": payload.model_name})


def _known_scene_names(principal: AskDataPrincipal | None = None) -> dict[str, str]:
    names: dict[str, str] = {}
    if principal is not None:
        try:
            for item in _source_scene_display_refs(principal):
                if item.get("scene_id") and item.get("scene_name"):
                    names[str(item["scene_id"])] = str(item["scene_name"])
        except Exception:
            pass
    try:
        from . import scenes

        repo = scenes.get_scene_service().repository
        list_scenes = getattr(repo, "list_scenes", None)
        if callable(list_scenes):
            for scene in list_scenes():
                scene_id = str(getattr(scene, "scene_id", "") or "")
                scene_name = str(getattr(scene, "name", "") or "")
                if scene_id and scene_name and scene_id not in names:
                    names[scene_id] = scene_name
    except Exception:
        pass
    return names


def _with_scene_names(
    refs: list[dict[str, Any]] | None,
    scene_names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    lookup = scene_names if scene_names is not None else _known_scene_names()
    enriched: list[dict[str, Any]] = []
    for item in refs or []:
        if not isinstance(item, dict):
            continue
        copy_item = dict(item)
        scene_id = str(copy_item.get("scene_id") or "")
        if scene_id and not copy_item.get("scene_name") and scene_id in lookup:
            copy_item["scene_name"] = lookup[scene_id]
        enriched.append(copy_item)
    return enriched


def _revision_payload(revision) -> dict[str, Any]:
    markdown = with_managed_frontmatter(revision.ontology_md, revision.revision)
    return {
        "ontology_id": revision.ontology_id,
        "revision": revision.revision,
        "status": revision.status.value,
        "markdown": markdown,
        "content_hash": revision.content_hash,
        "source_scene_snapshots": revision.source_scene_snapshots,
        "validation_issues": revision.validation_issues,
        "created_by": revision.created_by,
        "created_at": revision.created_at.isoformat(),
        "updated_at": revision.updated_at.isoformat(),
    }


def _snapshot_payload(snapshot) -> dict[str, Any]:
    return {
        "snapshot_id": snapshot.snapshot_id,
        "ontology_id": snapshot.ontology_id,
        "revision": snapshot.revision,
        "status": snapshot.status,
        "content_hash": snapshot.content_hash,
        "source_scene_snapshots": snapshot.source_scene_snapshots,
        "created_at": snapshot.created_at.isoformat(),
        "activated_at": snapshot.activated_at.isoformat()
        if snapshot.activated_at
        else None,
    }


def _authorized_scene_snapshots(principal: AskDataPrincipal) -> list[Any]:
    """Bind a publish to exactly the authorized active Scene versions."""
    from . import scenes

    snapshots = []
    snapshot_service = scenes.get_publish_service().snapshot_service
    authorizer = getattr(scenes, "_authorizer", None)
    for snapshot in snapshot_service.active_snapshots():
        if (
            authorizer is not None
            and not principal.can_manage_ask_data
            and not principal.can_access_scene(snapshot.scene_id)
        ):
            continue
        snapshots.append(snapshot)
    return snapshots


def _authorized_scene_sources(principal: AskDataPrincipal) -> list[dict[str, Any]]:
    from . import scenes

    repository = scenes.get_scene_service().repository
    sources: list[dict[str, Any]] = []
    for snapshot in _authorized_scene_snapshots(principal):
        semantic_md = _semantic_md_from_snapshot(snapshot)
        try:
            revision = repository.get_revision(
                snapshot.scene_id, int(snapshot.revision_id)
            )
            if revision.semantic_md:
                semantic_md = revision.semantic_md
        except Exception:
            pass
        sources.append({"snapshot": snapshot, "semantic_md": semantic_md})
    return sources


def _semantic_md_from_snapshot(snapshot: Any) -> str | None:
    runtime_config = getattr(snapshot, "runtime_config", {}) or {}
    if not isinstance(runtime_config, dict):
        return None
    documents = runtime_config.get("documents", {})
    if not isinstance(documents, dict):
        return None
    semantic_md = documents.get("semantic_md")
    return semantic_md if isinstance(semantic_md, str) and semantic_md.strip() else None


def _source_scene_snapshots(principal: AskDataPrincipal) -> list[dict[str, str]]:
    return source_snapshot_refs(_authorized_scene_sources(principal))


def _source_scene_display_refs(principal: AskDataPrincipal) -> list[dict[str, str]]:
    sources = _authorized_scene_sources(principal)
    refs = source_snapshot_refs(sources)
    names: dict[str, str] = {}
    for source in sources:
        snapshot = scene_snapshot(source)
        if snapshot is None:
            continue
        projection = getattr(snapshot, "routing_projection", {}) or {}
        name = projection.get("name") if isinstance(projection, dict) else None
        if name:
            names[str(snapshot.scene_id)] = str(name)
    for item in refs:
        scene_name = names.get(item["scene_id"])
        if scene_name:
            item["scene_name"] = scene_name
    return refs


def _source_manifest_payload(revision, principal: AskDataPrincipal) -> dict[str, Any]:
    active_sources = _source_scene_display_refs(principal)
    names = _known_scene_names(principal)
    for item in active_sources:
        if item.get("scene_id") and item.get("scene_name"):
            names[str(item["scene_id"])] = str(item["scene_name"])
    return {
        "ontology_id": revision.ontology_id,
        "revision": revision.revision,
        "source_type": "active_scenes",
        "sources": _with_scene_names(revision.source_scene_snapshots, scene_names=names),
        "active_sources": active_sources,
    }


def _http_error(exc: OntologyServiceError) -> HTTPException:
    status = (
        409
        if isinstance(exc, OntologyConflictError)
        or exc.code in {"ONTOLOGY_REVIEW_INCOMPLETE", "ONTOLOGY_APPROVAL_REQUIRED"}
        else 400
    )
    if exc.code.endswith("NOT_FOUND"):
        status = 404
    return HTTPException(
        status_code=status, detail={"code": exc.code, "message": str(exc)}
    )


@router.get("")
def get_ontology(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    draft = service.draft(user_id=principal.user_id)
    active = service.active_snapshot()
    return {
        "status": "succeeded",
        "data": {
            "draft": _revision_payload(draft),
            "active_snapshot": _snapshot_payload(active) if active else None,
            "source_scenes": _source_scene_display_refs(principal),
            "scene_names": _known_scene_names(principal),
        },
    }


@router.get("/draft")
def get_draft(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    return {
        "status": "succeeded",
        "data": _revision_payload(service.draft(user_id=principal.user_id)),
    }


@router.put("/draft")
def save_draft(
    payload: OntologyDraftRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        revision = service.save_draft(
            markdown=payload.markdown,
            user_id=principal.user_id,
            expected_revision=payload.expected_revision,
        )
        return {"status": "succeeded", "data": _revision_payload(revision)}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/compile-preview")
def compile_preview(
    payload: OntologyPreviewRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        preview = service.preview(payload.markdown)
        preview["graph"] = service.display_graph(
            preview["graph"], scene_snapshots=_authorized_scene_sources(principal)
        )
        return {"status": "succeeded", "data": preview}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "INVALID_ONTOLOGY_MARKDOWN", "message": str(exc)},
        ) from exc


@router.post("/compile")
def compile_ontology(
    payload: OntologyPreviewRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    return compile_preview(payload, service, principal)


@router.post("/revisions/{revision}/validate")
def validate_revision(
    revision: int,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        result = service.validate(revision, _authorized_scene_sources(principal))
        return {
            "status": "succeeded",
            "data": {
                "valid": result["valid"],
                "issues": result["issues"],
                "revision": _revision_payload(result["revision"]),
            },
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/revisions/{revision}/reviews")
def get_revision_reviews(
    revision: int,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        return {
            "status": "succeeded",
            "data": service.review_state(
                revision,
                user_id=principal.user_id,
                scene_snapshots=_authorized_scene_sources(principal),
            ),
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/revisions/{revision}/reviews")
def review_revision_object(
    revision: int,
    payload: OntologyReviewRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        result = service.review_object(
            revision,
            target_type=payload.target_type,
            target_id=payload.target_id,
            decision=payload.decision,
            comment=payload.comment,
            actor_id=principal.user_id,
            expected_fingerprint=payload.expected_fingerprint,
            scene_snapshots=_authorized_scene_sources(principal),
        )
        return {"status": "succeeded", "data": result}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/revisions/{revision}/reviews/batch")
def batch_review_revision_objects(
    revision: int,
    payload: OntologyBatchReviewRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        result = service.batch_review_objects(
            revision,
            items=[item.model_dump() for item in payload.items],
            decision=payload.decision,
            comment=payload.comment,
            actor_id=principal.user_id,
            scene_snapshots=_authorized_scene_sources(principal),
        )
        return {"status": "succeeded", "data": result}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/revisions/{revision}/reviews/exclude")
def exclude_revision_object(
    revision: int,
    payload: OntologyExcludeRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        result = service.exclude_review_object(
            revision,
            target_type=payload.target_type,
            target_id=payload.target_id,
            comment=payload.comment,
            actor_id=principal.user_id,
            expected_fingerprint=payload.expected_fingerprint,
            scene_snapshots=_authorized_scene_sources(principal),
        )
        return {
            "status": "succeeded",
            "data": {
                "event": result["event"],
                "revision": _revision_payload(result["revision"]),
                "removed_target_type": result["removed_target_type"],
                "removed_target_id": result["removed_target_id"],
                "review_state": result["review_state"],
            },
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/revisions/{revision}/clean-invalid-metrics")
def clean_invalid_metrics(
    revision: int,
    payload: OntologyMetricCleanupRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    if payload.expected_revision != revision:
        raise HTTPException(
            status_code=409,
            detail={"code": "ONTOLOGY_REVISION_CONFLICT", "message": "草稿版本已变化，请刷新后重试。"},
        )
    try:
        result = service.clean_invalid_metric_sources(
            revision,
            actor_id=principal.user_id,
            scene_snapshots=_authorized_scene_sources(principal),
        )
        return {
            "status": "succeeded",
            "data": {
                "removed_metric_ids": result["removed_metric_ids"],
                "removed_count": result["removed_count"],
                "revision": _revision_payload(result["revision"]),
                "review_state": result["review_state"],
            },
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/revisions/{revision}/approve")
def approve_revision(
    revision: int,
    payload: OntologyApproveRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        result = service.approve_revision(
            revision,
            actor_id=principal.user_id,
            expected_content_hash=payload.expected_content_hash,
            scene_snapshots=_authorized_scene_sources(principal),
        )
        return {"status": "succeeded", "data": result}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/revisions/{revision}/build-snapshot")
def build_snapshot(
    revision: int,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        snapshot = service.build_snapshot(
            revision,
            _authorized_scene_sources(principal),
            actor_id=principal.user_id,
        )
        return {"status": "succeeded", "data": _snapshot_payload(snapshot)}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/publish")
def publish_snapshot(
    payload: OntologyPublishRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        snapshot = service.build_snapshot(
            payload.revision,
            _authorized_scene_sources(principal),
            actor_id=principal.user_id,
        )
        active = service.activate(snapshot.snapshot_id, actor_id=principal.user_id)
        return {"status": "succeeded", "data": _snapshot_payload(active)}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/snapshots/{snapshot_id}/activate")
def activate_snapshot(
    snapshot_id: str,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        return {
            "status": "succeeded",
            "data": _snapshot_payload(
                service.activate(snapshot_id, actor_id=principal.user_id)
            ),
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/neo4j/health")
def neo4j_health(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        return {"status": "succeeded", "data": service.neo4j_health()}
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/snapshots/{snapshot_id}/sync-status")
def ontology_snapshot_sync_status(
    snapshot_id: str,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        return {
            "status": "succeeded",
            "data": service.neo4j_snapshot_status(snapshot_id),
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/snapshots/{snapshot_id}/sync")
def sync_ontology_snapshot(
    snapshot_id: str,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        return {
            "status": "succeeded",
            "data": service.sync_snapshot_to_neo4j(
                snapshot_id, actor_id=principal.user_id
            ),
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


def _graph_payload_for_principal(
    service: OntologyLifecycleService,
    principal: AskDataPrincipal,
    revision: int | None = None,
) -> dict[str, Any] | None:
    if not principal.can_manage_ask_data:
        active = service.active_snapshot()
        if active is None:
            return None
        from ..ontology.context import relevant_ontology_projection

        projection = relevant_ontology_projection(
            active,
            authorized_scene_ids=sorted(principal.scene_ids),
            is_platform_admin=principal.is_platform_admin,
        )
        return {
            "revision": active.revision,
            "valid": True,
            "graph": service.display_graph(
                {"nodes": projection["nodes"], "edges": projection["edges"]},
                include_rule_mentions=False,
            ),
            "prompt_projection": {
                key: projection[key]
                for key in (
                    "entities",
                    "metrics",
                    "analysis_dimensions",
                    "metric_relations",
                    "cross_scene_analysis_paths",
                    "result_analysis_rules",
                    "clarification_rules",
                )
            },
            "issues": [],
            "layout": {},
        }
    payload = service.graph(
        revision=revision,
        user_id=principal.user_id,
        scene_snapshots=_authorized_scene_sources(principal),
    )
    payload["graph"] = service.display_graph(payload["graph"], revision=payload["revision"])
    return payload


@router.get("/graph")
def get_graph(
    revision: int | None = None,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    try:
        return {
            "status": "succeeded",
            "data": _graph_payload_for_principal(service, principal, revision),
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/graph/neighborhood")
def get_graph_neighborhood(
    node_id: str,
    revision: int | None = None,
    node_limit: int = Query(default=120, ge=1, le=300),
    edge_limit: int = Query(default=300, ge=1, le=1000),
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    try:
        payload = _graph_payload_for_principal(service, principal, revision)
        if payload is None:
            raise HTTPException(status_code=404, detail="本体图谱不存在")
        graph = payload["graph"]
        graph_revision = payload["revision"]

        nodes = graph.get("nodes", [])
        edges = graph.get("edges", [])
        nodes_by_id = {str(node["id"]): node for node in nodes}
        center_id = str(node_id)
        if center_id not in nodes_by_id:
            raise HTTPException(status_code=404, detail="未找到本体节点")

        neighbor_ids: set[str] = set()
        node_degree: dict[str, int] = {}
        center_edges = []
        for edge in edges:
            source = str(edge.get("source", ""))
            target = str(edge.get("target", ""))
            node_degree[source] = node_degree.get(source, 0) + 1
            node_degree[target] = node_degree.get(target, 0) + 1
            if source == center_id:
                neighbor_ids.add(target)
                center_edges.append(edge)
            elif target == center_id:
                neighbor_ids.add(source)
                center_edges.append(edge)

        neighbor_ids.discard(center_id)
        selected_neighbor_ids = sorted(
            (neighbor_id for neighbor_id in neighbor_ids if neighbor_id in nodes_by_id),
            key=lambda item: (-node_degree.get(item, 0), item),
        )[: max(0, node_limit - 1)]
        included_ids = {center_id, *selected_neighbor_ids}
        selected_nodes = [nodes_by_id[center_id]] + [nodes_by_id[item] for item in selected_neighbor_ids]
        selected_edges = [
            edge
            for edge in edges
            if str(edge.get("source", "")) in included_ids
            and str(edge.get("target", "")) in included_ids
        ]
        included_center_edges = [
            edge
            for edge in center_edges
            if str(edge.get("source", "")) in included_ids
            and str(edge.get("target", "")) in included_ids
        ]
        center_edge_ids = {id(edge) for edge in included_center_edges}
        ordered_edges = included_center_edges + [
            edge for edge in selected_edges if id(edge) not in center_edge_ids
        ]
        selected_edges = ordered_edges[:edge_limit]
        return {
            "status": "succeeded",
            "data": {
                "revision": graph_revision,
                "center_node_id": center_id,
                "total_node_count": len(nodes),
                "total_edge_count": len(edges),
                "graph": {"nodes": selected_nodes, "edges": selected_edges},
            },
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/revisions")
def list_revisions(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    service.draft(user_id=principal.user_id)
    return {
        "status": "succeeded",
        "data": {
            "items": [_revision_payload(item) for item in service.list_revisions()]
        },
    }


@router.get("/snapshots")
def list_snapshots(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    service.draft(user_id=principal.user_id)
    return {
        "status": "succeeded",
        "data": {
            "items": [_snapshot_payload(item) for item in service.list_snapshots()]
        },
    }


@router.get("/revisions/{revision}/diff")
def revision_scene_diff(
    revision: int,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        return {
            "status": "succeeded",
            "data": service.generate_from_active_scenes(
                scene_snapshots=_authorized_scene_sources(principal),
                user_id=principal.user_id,
                expected_revision=revision,
            ),
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/generate-from-scenes")
async def generate_from_scenes(
    payload: OntologyDraftFromScenesRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    return await draft_from_active_scenes(payload, service, principal)


def _hydrate_job_payload(
    service: OntologyLifecycleService, job: dict[str, Any] | None
) -> dict[str, Any] | None:
    if job is None:
        return None
    payload = dict(job)
    result = payload.get("result")
    if isinstance(result, dict) and result.get("revision_number") is not None:
        hydrated = dict(result)
        try:
            rev = service.repository.get_revision(int(result["revision_number"]))
            hydrated["revision"] = _revision_payload(rev)
        except Exception:
            pass
        payload["result"] = hydrated
    return payload


@router.post("/draft/from-active-scenes")
async def draft_from_active_scenes(
    payload: OntologyDraftFromScenesRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        result = await service.generate_from_active_scenes_async(
            scene_snapshots=_authorized_scene_sources(principal),
            user_id=principal.user_id,
            expected_revision=payload.expected_revision,
            apply=payload.apply,
            mode=payload.mode,
            strategy=payload.strategy,
            base_source=payload.base_source,
            force_reextract=payload.force_reextract,
        )
        return {
            "status": "succeeded",
            "data": {
                "pending_count": result["pending_count"],
                "changes": result["changes"],
                "base_revision": result.get("base_revision"),
                "base_source": result.get("base_source"),
                "generation": result.get("generation"),
                "revision": _revision_payload(result["revision"]),
            },
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.post("/draft/generation-jobs")
async def start_generation_job(
    payload: OntologyGenerationJobRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        job = service.start_generation_job(
            scene_snapshots=_authorized_scene_sources(principal),
            user_id=principal.user_id,
            expected_revision=payload.expected_revision,
            mode=payload.mode,
            strategy=payload.strategy,
            base_source=payload.base_source,
            force_reextract=payload.force_reextract,
        )
        return {
            "status": "succeeded",
            "data": _hydrate_job_payload(service, job),
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/draft/generation-jobs/current")
def get_current_generation_job(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    job = service.get_generation_job()
    return {
        "status": "succeeded",
        "data": _hydrate_job_payload(service, job),
    }


@router.get("/draft/generation-jobs/{job_id}")
def get_generation_job(
    job_id: str,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    job = service.get_generation_job(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "ONTOLOGY_JOB_NOT_FOUND", "message": "未找到对应的本体生成任务。"},
        )
    return {
        "status": "succeeded",
        "data": _hydrate_job_payload(service, job),
    }


@router.get("/draft/source-manifest")
def draft_source_manifest(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    revision = service.draft(user_id=principal.user_id)
    return {
        "status": "succeeded",
        "data": _source_manifest_payload(revision, principal),
    }


@router.put("/revisions/{revision}/layout")
def save_layout(
    revision: int,
    payload: OntologyLayoutRequest,
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    try:
        return {
            "status": "succeeded",
            "data": {
                "layout": service.save_layout(
                    revision, payload.layout, principal.user_id
                )
            },
        }
    except OntologyServiceError as exc:
        raise _http_error(exc) from exc


@router.get("/source-scenes")
def source_scenes(
    principal: AskDataPrincipal = Depends(get_principal),
):
    return {
        "status": "succeeded",
        "data": {"items": _source_scene_display_refs(principal)},
    }


@router.get("/snapshot/latest")
def latest_snapshot(
    service: OntologyLifecycleService = Depends(get_ontology_service),
    principal: AskDataPrincipal = Depends(get_principal),
):
    _require_admin(principal)
    snapshot = service.active_snapshot()
    return {
        "status": "succeeded",
        "data": _snapshot_payload(snapshot) if snapshot else None,
    }


__all__ = ["configure_ontology_service", "get_ontology_service", "router"]
