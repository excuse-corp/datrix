"""Bounded asynchronous orchestration for validated main-agent plans."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from time import monotonic
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field

from ..planning.validator import PlanValidator
from ..query.executor import QueryTimeoutError, QueryTooBroadError
from ..query.query_spec import QuerySpec, SceneResult
from ..query_service import SceneQueryService
from ..result import ResultBundleBuilder
from ..schemas.plan import MainAgentPlan, PlanTask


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
        self.max_parallel_tasks = min(max_parallel_tasks, 10)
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
        engine_resolver: Callable[[str], Any | Awaitable[Any]],
        max_agents: int | None = None,
        sql_by_task: dict[str, str] | None = None,
        on_task_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_combine_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        authorized_scene_ids: list[str] | None = None,
        is_platform_admin: bool = True,
    ) -> QueryRunResult:
        acquired = False
        try:
            await asyncio.wait_for(
                self._query_semaphore.acquire(),
                timeout=self.query_queue_timeout_seconds,
            )
            acquired = True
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
            return await self._execute(
                plan=plan,
                engine_resolver=engine_resolver,
                max_agents=max_agents,
                sql_by_task=sql_by_task,
                on_task_event=on_task_event,
                on_combine_event=on_combine_event,
                authorized_scene_ids=authorized_scene_ids,
                is_platform_admin=is_platform_admin,
            )
        finally:
            if acquired:
                self._query_semaphore.release()

    async def _execute(
        self,
        *,
        plan: MainAgentPlan,
        engine_resolver: Callable[[str], Any | Awaitable[Any]],
        max_agents: int | None = None,
        sql_by_task: dict[str, str] | None = None,
        on_task_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_combine_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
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
        sql_by_task = sql_by_task or {}
        if sql_by_task:
            snapshots = self.plan_validator.validate(
                plan,
                skip_query_spec_for_task_ids=set(sql_by_task),
            )
        else:
            snapshots = self.plan_validator.validate(plan)
        task_semaphore = asyncio.Semaphore(self.max_parallel_tasks)
        datasource_semaphores: dict[str, asyncio.Semaphore] = {}
        results: list[SceneResult] = []
        errors: list[dict[str, Any]] = []

        async def run_task(task: PlanTask) -> None:
            snapshot = snapshots[task.task_id]
            data_source = snapshot.runtime_config["data_source"]
            datasource_semaphore = datasource_semaphores.setdefault(
                data_source, asyncio.Semaphore(self.max_parallel_per_datasource)
            )
            task_started: float | None = None
            task_started_at: str | None = None

            async def report_task_event(
                status: str,
                *,
                duration_ms: int | None = None,
                result: Any | None = None,
                error: dict[str, Any] | None = None,
            ) -> None:
                if (
                    on_task_event is None
                    or task_started is None
                    or task_started_at is None
                ):
                    return
                ended_at = (
                    datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    if status != "running"
                    else None
                )
                await on_task_event(
                    {
                        "task_id": task.task_id,
                        "scene_id": task.scene_id,
                        "status": status,
                        "started_at": task_started_at,
                        "ended_at": ended_at,
                        "duration_ms": duration_ms,
                        "result": result,
                        "error": error,
                    }
                )

            try:
                async with task_semaphore, datasource_semaphore:
                    engine = engine_resolver(data_source)
                    if asyncio.iscoroutine(engine):
                        engine = await engine
                    task_started = monotonic()
                    task_started_at = (
                        datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                    )
                    await report_task_event("running")
                    sql = sql_by_task.get(task.task_id)
                    if sql:
                        result = await asyncio.wait_for(
                            asyncio.to_thread(
                                self.query_service.execute_sql,
                                task_id=task.task_id,
                                sql=sql,
                                snapshot=snapshot,
                                engine=engine,
                                rag={"question": task.question},
                            ),
                            timeout=self.task_timeout_seconds,
                        )
                        await report_task_event(
                            "done",
                            duration_ms=result.duration_ms,
                            result={
                                "row_count": result.row_count,
                                "truncated": result.truncated,
                            },
                        )
                        results.append(result)
                        return
                    spec = QuerySpec(
                        dimensions=task.dimensions,
                        metrics=task.metrics,
                        time_grain=task.time_grain,
                        time_range=task.time_range,
                        named_filters=task.named_filters,
                        filters=task.filters,
                        order_by=task.order_by,
                        limit=task.limit,
                    )
                    result = await asyncio.wait_for(
                        asyncio.to_thread(
                            self.query_service.execute,
                            task_id=task.task_id,
                            spec=spec,
                            snapshot=snapshot,
                            engine=engine,
                            rag={"question": task.question},
                        ),
                        timeout=self.task_timeout_seconds,
                    )
                    await report_task_event(
                        "done",
                        duration_ms=result.duration_ms,
                        result={
                            "row_count": result.row_count,
                            "truncated": result.truncated,
                        },
                    )
                    results.append(result)
            except asyncio.TimeoutError:
                duration_ms = (
                    max(0, int((monotonic() - task_started) * 1000))
                    if task_started is not None
                    else None
                )
                await report_task_event(
                    "failed",
                    duration_ms=duration_ms,
                    error={"code": "AGENT_TIMEOUT", "message": "Task timed out"},
                )
                errors.append(
                    {
                        "task_id": task.task_id,
                        "code": "AGENT_TIMEOUT",
                        "message": "Task timed out",
                    }
                )
            except asyncio.CancelledError:
                duration_ms = (
                    max(0, int((monotonic() - task_started) * 1000))
                    if task_started is not None
                    else None
                )
                await report_task_event("cancelled", duration_ms=duration_ms)
                raise
            except QueryTooBroadError as exc:
                duration_ms = (
                    max(0, int((monotonic() - task_started) * 1000))
                    if task_started is not None
                    else None
                )
                err_payload = {
                    "task_id": task.task_id,
                    "scene_id": exc.scene_id or task.scene_id,
                    "scene_name": exc.scene_name,
                    "code": exc.code,
                    "message": exc.user_message,
                    "estimated_rows": exc.estimated_rows,
                    "threshold": exc.threshold,
                    "suggestions": exc.suggestions,
                }
                await report_task_event(
                    "failed",
                    duration_ms=duration_ms,
                    error=err_payload,
                )
                errors.append(err_payload)
            except QueryTimeoutError as exc:
                duration_ms = (
                    max(0, int((monotonic() - task_started) * 1000))
                    if task_started is not None
                    else None
                )
                err_payload = {
                    "task_id": task.task_id,
                    "scene_id": task.scene_id,
                    "code": exc.code,
                    "message": exc.user_message,
                    "timeout_seconds": exc.timeout_seconds,
                }
                await report_task_event(
                    "failed",
                    duration_ms=duration_ms,
                    error=err_payload,
                )
                errors.append(err_payload)
            except Exception as exc:
                duration_ms = (
                    max(0, int((monotonic() - task_started) * 1000))
                    if task_started is not None
                    else None
                )
                await report_task_event(
                    "failed",
                    duration_ms=duration_ms,
                    error={"code": type(exc).__name__, "message": str(exc)},
                )
                errors.append(
                    {
                        "task_id": task.task_id,
                        "code": type(exc).__name__,
                        "message": str(exc),
                    }
                )

        tasks = [asyncio.create_task(run_task(task)) for task in plan.tasks]
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks), timeout=self.total_timeout_seconds
            )
        except asyncio.TimeoutError:
            for task in tasks:
                if not task.done():
                    task.cancel()
            errors.append(
                {
                    "task_id": "_run",
                    "code": "QUERY_TOTAL_TIMEOUT",
                    "message": "Query run timed out",
                }
            )
            await asyncio.gather(*tasks, return_exceptions=True)
        status = (
            "succeeded"
            if results and not errors
            else "partial_succeeded"
            if results
            else "failed"
        )
        # Task coroutines complete in arbitrary order. Use the validated plan
        # order in the response and in the deterministic result combiner.
        task_order = {task.task_id: index for index, task in enumerate(plan.tasks)}
        results.sort(key=lambda item: task_order[item.task_id])
        errors.sort(key=lambda item: task_order.get(item["task_id"], len(task_order)))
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


__all__ = ["AskDataOrchestrator", "QueryRunResult"]
