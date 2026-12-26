"""Bounded asynchronous orchestration for validated main-agent plans."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from ..planning.validator import PlanValidator
from ..query.query_spec import SceneResult
from ..query_service import SceneQueryService
from ..result import ResultBundleBuilder
from ..schemas.plan import MainAgentPlan
from ..schemas.snapshot import Snapshot
from .scene_query_agent import SceneQueryAgent
from .scene_task import EngineResolver, EventHandler, SceneTask


class QueryRunResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    results: list[SceneResult] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    snapshot_ids: list[str] = Field(default_factory=list)
    combine: dict[str, Any] | None = None
    bundle: dict[str, Any] | None = None
    clarification: dict[str, Any] | None = None
    duration_ms: int = 0
    # Deprecated compatibility field.  New orchestration leaves this empty;
    # post-query analysis owns the global Ontology snapshot.
    ontology_snapshot_id: str | None = None


class AskDataOrchestrator:
    def __init__(
        self,
        plan_validator: PlanValidator,
        query_service: SceneQueryService,
        *,
        max_parallel_tasks: int = 5,
        max_parallel_per_datasource: int = 3,
        max_concurrent_queries: int = 10,
        query_queue_timeout_seconds: float = 30,
        task_timeout_seconds: float = 30,
        total_timeout_seconds: float = 120,
        result_builder: ResultBundleBuilder | None = None,
    ):
        self.plan_validator = plan_validator
        self.query_service = query_service
        self.max_parallel_tasks = max(1, min(max_parallel_tasks, 10))
        self.max_parallel_per_datasource = max(1, min(max_parallel_per_datasource, 10))
        self.max_concurrent_queries = max(1, min(max_concurrent_queries, 100))
        self.query_queue_timeout_seconds = max(0, query_queue_timeout_seconds)
        self._query_semaphore = asyncio.Semaphore(self.max_concurrent_queries)
        self.task_timeout_seconds = task_timeout_seconds
        self.total_timeout_seconds = total_timeout_seconds
        self.result_builder = result_builder or ResultBundleBuilder()

    async def execute(
        self,
        *,
        plan: MainAgentPlan,
        engine_resolver: EngineResolver,
        max_agents: int | None = None,
        sql_by_task: dict[str, str] | None = None,
        sql_agent: SceneQueryAgent | None = None,
        on_plan_validated: Callable[[dict[str, Snapshot]], None] | None = None,
        on_task_event: EventHandler | None = None,
        on_combine_event: EventHandler | None = None,
        authorized_scene_ids: list[str] | None = None,
        is_platform_admin: bool = True,
    ) -> QueryRunResult:
        started = monotonic()
        if plan.action == "clarify":
            return QueryRunResult(
                status="clarification_required",
                clarification=plan.clarification.model_dump(mode="json")
                if plan.clarification
                else None,
            )
        if plan.action == "reject":
            return QueryRunResult(
                status="rejected",
                errors=[
                    {
                        "code": plan.reason_code or "REJECTED",
                        "message": plan.message or "Rejected",
                    }
                ],
            )
        if authorized_scene_ids is not None and not is_platform_admin:
            allowed_scene_ids = {str(scene_id) for scene_id in authorized_scene_ids}
            unauthorized = [
                task.scene_id
                for task in plan.tasks
                if task.scene_id not in allowed_scene_ids
            ]
            if unauthorized:
                return QueryRunResult(
                    status="rejected",
                    errors=[
                        {
                            "code": "SCENE_ACCESS_FORBIDDEN",
                            "message": "The query plan contains an unauthorized Scene",
                        }
                    ],
                )
        agent_limit = min(
            max_agents
            or getattr(self.plan_validator, "max_tasks", self.max_parallel_tasks),
            10,
        )
        if len(plan.tasks) > agent_limit:
            return QueryRunResult(
                status="rejected",
                errors=[
                    {
                        "code": "MAX_AGENTS_EXCEEDED",
                        "message": f"At most {agent_limit} tasks are allowed",
                    }
                ],
            )

        if sql_agent is not None and sql_by_task is not None:
            raise ValueError("Specify either a SQL agent or prebuilt SQL")
        supplied = sql_by_task or {}
        if any(not sql or not sql.strip() for sql in supplied.values()):
            raise ValueError("Prebuilt SQL must not be empty")
        sql_ids = (
            {task.task_id for task in plan.tasks}
            if sql_agent is not None
            else set(supplied)
        )
        snapshots = self.plan_validator.validate(
            plan, skip_query_spec_for_task_ids=sql_ids
        )
        tasks = [
            SceneTask(
                task=task,
                snapshot=snapshots[task.task_id],
                on_event=on_task_event,
                sql=supplied.get(task.task_id),
            )
            for task in plan.tasks
        ]

        try:
            await asyncio.wait_for(
                self._query_semaphore.acquire(),
                timeout=self.query_queue_timeout_seconds,
            )
        except asyncio.TimeoutError:
            return QueryRunResult(
                status="rejected",
                errors=[
                    {
                        "code": "QUERY_QUEUE_TIMEOUT",
                        "message": "Query concurrency limit is temporarily full",
                    }
                ],
            )

        try:
            if on_plan_validated:
                on_plan_validated(snapshots)
            if sql_agent is not None:
                await self._generate_sql(tasks, sql_agent)
            # The database timeout budget starts after model inference.
            timed_out = await self._execute_queries(
                tasks, engine_resolver, sql_agent=sql_agent
            )
        finally:
            self._query_semaphore.release()

        # Read outcomes in plan order, including tasks that failed before dispatch.
        results = [task.result for task in tasks if task.result is not None]
        errors = [task.error for task in tasks if task.error is not None]
        if timed_out:
            errors.append(
                {
                    "task_id": "_run",
                    "code": "QUERY_TOTAL_TIMEOUT",
                    "message": "Query run timed out",
                }
            )
        status = (
            "succeeded"
            if results and not errors
            else "partial_succeeded"
            if results
            else "failed"
        )
        report_combine = on_combine_event if len(plan.tasks) > 1 and results else None
        counts = {
            "task_count": len(plan.tasks),
            "result_count": len(results),
            "error_count": len(errors),
        }
        if report_combine:
            await report_combine({"status": "running", "result": counts})
        try:
            bundle = self.result_builder.build(
                results=results,
                snapshots={
                    snapshot.scene_id: snapshot for snapshot in snapshots.values()
                },
                mode=plan.combine.mode if plan.combine and not errors else "separate",
                keys=plan.combine.keys if plan.combine else None,
                derived_metrics=plan.combine.derived_metrics if plan.combine else None,
                status=status,
            )
        except Exception:
            if report_combine:
                await report_combine({"status": "failed", "result": counts})
            raise
        if report_combine:
            await report_combine(
                {
                    "status": "done",
                    "result": {
                        **counts,
                        "mode": bundle.combined.mode if bundle.combined else "separate",
                    },
                }
            )
        return QueryRunResult(
            status=status,
            results=results,
            errors=errors,
            snapshot_ids=[snapshot.snapshot_id for snapshot in snapshots.values()],
            combine=plan.combine.model_dump(mode="json") if plan.combine else None,
            bundle=bundle.model_dump(mode="json"),
            duration_ms=int((monotonic() - started) * 1000),
        )

    async def _generate_sql(
        self, tasks: list[SceneTask], agent: SceneQueryAgent
    ) -> None:
        limit = asyncio.Semaphore(self.max_parallel_tasks)

        async def generate(task: SceneTask) -> None:
            async with limit:
                await task.generate(agent)

        await asyncio.gather(*(generate(task) for task in tasks))

    async def _execute_queries(
        self,
        tasks: list[SceneTask],
        resolve: EngineResolver,
        *,
        sql_agent: SceneQueryAgent | None = None,
    ) -> bool:
        """Run only prepared tasks. Return whether the database budget expired."""
        limit = asyncio.Semaphore(self.max_parallel_tasks)
        sources: dict[str, asyncio.Semaphore] = {}

        async def execute(task: SceneTask) -> None:
            source = task.snapshot.runtime_config.get("data_source", "")
            per_source = sources.setdefault(
                source, asyncio.Semaphore(self.max_parallel_per_datasource)
            )
            async with per_source, limit:
                await task.execute(
                    self.query_service,
                    resolve,
                    self.task_timeout_seconds,
                    sql_agent=sql_agent,
                )

        pending = [execute(task) for task in tasks if task.error is None]
        if not pending:
            return False
        try:
            await asyncio.wait_for(
                asyncio.gather(*pending), timeout=self.total_timeout_seconds
            )
        except asyncio.TimeoutError:
            return True
        return False


__all__ = ["AskDataOrchestrator", "QueryRunResult"]
