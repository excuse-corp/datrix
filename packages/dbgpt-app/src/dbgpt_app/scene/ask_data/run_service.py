"""Execution service that persists QueryRun and AgentRun audit records."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4

from .agents.orchestrator import AskDataOrchestrator, QueryRunResult
from .agents.scene_query_agent import SceneQueryAgent
from .agents.scene_task import EngineResolver, EventHandler
from .models import AgentRun, InMemoryRunRepository, QueryRun, RunStatus
from .models.run_repository import RunRepositoryError
from .schemas.plan import MainAgentPlan
from .schemas.snapshot import Snapshot


class RunExecutionService:
    def __init__(
        self,
        orchestrator: AskDataOrchestrator,
        repository: InMemoryRunRepository | None = None,
    ):
        self.orchestrator = orchestrator
        self.repository = repository or InMemoryRunRepository()

    def reset_conversation(
        self, conversation_id: str, user_id: str | None = None
    ) -> int:
        return self.repository.reset_conversation(conversation_id, user_id=user_id)

    async def execute(
        self,
        *,
        question: str,
        plan: MainAgentPlan,
        user_id: str,
        request_id: str,
        engine_resolver: EngineResolver,
        conversation_id: str | None = None,
        idempotency_key: str | None = None,
        query_id: str | None = None,
        max_agents: int | None = None,
        entry_type: str = "main_agent",
        sql_by_task: dict[str, str] | None = None,
        sql_agent: SceneQueryAgent | None = None,
        on_task_event: EventHandler | None = None,
        on_combine_event: EventHandler | None = None,
        authorized_scene_ids: list[str] | None = None,
        is_platform_admin: bool = True,
        authz_version: int = 0,
    ) -> tuple[QueryRun, QueryRunResult]:
        if (
            plan.action == "execute"
            and authorized_scene_ids is not None
            and not is_platform_admin
        ):
            allowed_scene_ids = {str(scene_id) for scene_id in authorized_scene_ids}
            if any(task.scene_id not in allowed_scene_ids for task in plan.tasks):
                raise ValueError("SCENE_ACCESS_FORBIDDEN")
        plan_json = plan.model_dump(mode="json")
        if idempotency_key:
            idempotency_key = f"{idempotency_key}:authz-{authz_version}"

        def replay() -> tuple[QueryRun, QueryRunResult] | None:
            if not idempotency_key:
                return None
            previous = self.repository.find_by_idempotency(user_id, idempotency_key)
            if previous is None:
                return None
            if (previous.question, previous.plan_json, previous.entry_type) != (
                question,
                plan_json,
                entry_type,
            ):
                raise ValueError("IDEMPOTENCY_KEY_CONFLICT")
            return previous, self._replay_result(previous)

        if cached := replay():
            return cached

        existing = None
        if query_id:
            try:
                existing = self.repository.get_query(query_id)
            except RunRepositoryError as exc:
                if str(exc) != "QUERY_NOT_FOUND":
                    raise
        query_id = query_id or f"qry_{uuid4().hex}"
        run = QueryRun(
            query_id=query_id,
            request_id=request_id,
            conversation_id=conversation_id,
            user_id=user_id,
            entry_type=entry_type,
            question=question,
            plan_json=plan_json,
            combine_mode=plan.combine.mode if plan.combine else None,
            idempotency_key=idempotency_key,
            status=RunStatus.RUNNING,
            started_at=datetime.now(timezone.utc),
            clarification_round=existing.clarification_round if existing else 0,
        )
        if existing is not None:
            if existing.status != RunStatus.CLARIFICATION_REQUIRED:
                raise ValueError("QUERY_NOT_CLARIFICATION_REQUIRED")
            run = self.repository.save_query(run)
        else:
            try:
                run = self.repository.create_query(run)
            except Exception:
                # Another caller may have won the insert after the initial lookup.
                if cached := replay():
                    return cached
                raise
        started = monotonic()
        snapshot_ids: list[str] = []

        def record_agents(snapshots: dict[str, Snapshot]) -> None:
            snapshot_ids.extend(snapshot.snapshot_id for snapshot in snapshots.values())
            for task in plan.tasks:
                snapshot = snapshots[task.task_id]
                self.repository.create_agent(
                    AgentRun(
                        agent_run_id=f"agr_{uuid4().hex}",
                        query_id=query_id,
                        task_id=task.task_id,
                        scene_id=task.scene_id,
                        revision_id=snapshot.revision_id,
                        snapshot_id=snapshot.snapshot_id,
                        knowledge_space_name=snapshot.runtime_config.get("rag", {}).get(
                            "knowledge_space"
                        ),
                        status=RunStatus.RUNNING,
                        started_at=datetime.now(timezone.utc),
                    )
                )

        try:
            result = await self.orchestrator.execute(
                plan=plan,
                engine_resolver=engine_resolver,
                max_agents=max_agents,
                sql_agent=sql_agent,
                sql_by_task=sql_by_task,
                on_plan_validated=record_agents,
                on_task_event=on_task_event,
                on_combine_event=on_combine_event,
                authorized_scene_ids=authorized_scene_ids,
                is_platform_admin=is_platform_admin,
            )
        except asyncio.CancelledError:
            self._finish_run(
                run,
                QueryRunResult(
                    status="failed",
                    errors=[{"code": "QUERY_CANCELLED", "message": "Query cancelled"}],
                    snapshot_ids=snapshot_ids,
                ),
                started,
            )
            raise
        except Exception as exc:
            result = QueryRunResult(
                status="failed",
                errors=[{"code": type(exc).__name__, "message": str(exc)}],
                snapshot_ids=snapshot_ids,
            )
        return self._finish_run(run, result, started), result

    def _finish_run(
        self, run: QueryRun, result: QueryRunResult, started: float
    ) -> QueryRun:
        finished = datetime.now(timezone.utc)
        duration_ms = int((monotonic() - started) * 1000)
        status = RunStatus(result.status)
        warnings = [warning for item in result.results for warning in item.warnings]
        for warning in (result.bundle or {}).get("warnings", []):
            if isinstance(warning, dict):
                value = warning.get("code") or warning.get("message")
            else:
                value = str(warning)
            if value and value not in warnings:
                warnings.append(value)
        updated = run.model_copy(
            update={
                "status": status,
                "snapshot_ids": result.snapshot_ids,
                "errors": result.errors,
                "warnings": warnings,
                "result_json": result.model_dump(mode="json"),
                "ontology_snapshot_id": None,
                "finished_at": finished,
                "duration_ms": duration_ms,
                "clarification": result.clarification,
                "clarification_expires_at": (
                    finished + timedelta(minutes=10)
                    if result.status == "clarification_required"
                    else None
                ),
                "clarification_round": (
                    run.clarification_round + 1
                    if result.status == "clarification_required"
                    else run.clarification_round
                ),
            }
        )
        self.repository.save_query(updated)
        self._finish_agents(run.query_id, result, finished, duration_ms)
        return updated

    @staticmethod
    def _replay_result(run: QueryRun) -> QueryRunResult:
        if run.result_json:
            return QueryRunResult.model_validate(run.result_json)
        return QueryRunResult(
            status=run.status.value,
            errors=run.errors,
            snapshot_ids=run.snapshot_ids,
            combine={"mode": run.combine_mode} if run.combine_mode else None,
            duration_ms=run.duration_ms or 0,
            clarification=run.clarification,
        )

    def _finish_agents(
        self,
        query_id: str,
        result: QueryRunResult,
        finished: datetime,
        duration_ms: int,
    ) -> None:
        errors_by_task = {item.get("task_id"): item for item in result.errors}
        results_by_task = {item.task_id: item for item in result.results}
        run_error = errors_by_task.get("_run") or errors_by_task.get(None)
        for agent in self.repository.agents_for_query(query_id):
            scene_result = results_by_task.get(agent.task_id)
            error = errors_by_task.get(agent.task_id) or run_error
            if scene_result:
                updated = agent.model_copy(
                    update={
                        "status": RunStatus.SUCCEEDED,
                        "query_spec_hash": scene_result.query_spec_hash,
                        "compiler_version": scene_result.compiler_version,
                        "sql_hash": scene_result.sql_hash,
                        "finished_at": finished,
                        "duration_ms": scene_result.duration_ms,
                    }
                )
            else:
                updated = agent.model_copy(
                    update={
                        "status": RunStatus.FAILED,
                        "error_code": error.get("code") if error else "QUERY_FAILED",
                        "error_message": error.get("message")
                        if error
                        else "Query task did not produce a result",
                        "finished_at": finished,
                        "duration_ms": duration_ms,
                    }
                )
            self.repository.save_agent(updated)


__all__ = ["RunExecutionService"]
