"""Natural-language planning shared by AskData HTTP and chat entry points."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..query.capabilities import query_metrics
from ..schemas.plan import CombinePlan, MainAgentPlan, PlanTask
from ..schemas.snapshot import Snapshot

if TYPE_CHECKING:
    from ..agents.scene_query_agent import SceneQueryAgent


async def route_sql_plan(
    question: str,
    *,
    snapshots: list[Snapshot],
    scene_query_agent: "SceneQueryAgent | None",
    max_scenes: int,
) -> "MainAgentPlan":
    """Select scenes from the caller's authorized snapshots without generating SQL."""
    normalized_question = question.strip()
    if not normalized_question:
        return MainAgentPlan(
            action="reject",
            reason_code="EMPTY_QUESTION",
            message="Question is empty",
        )
    if scene_query_agent is None:
        return MainAgentPlan(
            action="reject",
            reason_code="SCENE_ROUTER_UNAVAILABLE",
            message="场景路由 Agent 暂时不可用。",
        )

    if not snapshots:
        return MainAgentPlan(
            action="reject",
            reason_code="NO_MATCHING_SCENE",
            message="No active Scene matches the question",
        )
    try:
        scene_ids = await scene_query_agent.select_scenes(
            snapshots, normalized_question, max_scenes=max_scenes
        )
    except Exception as exc:
        return MainAgentPlan(
            action="reject",
            reason_code="SCENE_ROUTER_UNAVAILABLE",
            message=f"Scene router failed: {exc}",
        )
    if not scene_ids:
        return MainAgentPlan(
            action="reject",
            reason_code="NO_MATCHING_SCENE",
            message="No active Scene matches the question",
        )
    snapshots_by_id = {snapshot.scene_id: snapshot for snapshot in snapshots}
    tasks = []
    for scene_id in scene_ids[:max_scenes]:
        snapshot = snapshots_by_id[scene_id]
        metrics = query_metrics(snapshot)
        metric_key = (
            metrics[0].get("key")
            if metrics and isinstance(metrics[0], dict) and metrics[0].get("key")
            else "count_rows"
        )
        tasks.append(
            PlanTask(
                task_id=f"route_{scene_id}",
                scene_id=scene_id,
                question=normalized_question,
                metrics=[metric_key],
            )
        )
    return MainAgentPlan(
        action="execute",
        combine=CombinePlan(mode="separate"),
        tasks=tasks,
    )
