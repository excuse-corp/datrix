"""One validated scene and its progress through SQL generation and execution."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from inspect import isawaitable
from time import monotonic
from typing import Any

from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    DisconnectionError,
    InterfaceError,
    InternalError,
    OperationalError,
    ProgrammingError,
)

from ..query.ast_validator import QuerySafetyError
from ..query.executor import QueryTimeoutError, QueryTooBroadError
from ..query.query_spec import SceneResult
from ..query_service import SceneQueryService
from ..schemas.plan import PlanTask
from ..schemas.snapshot import Snapshot
from .scene_query_agent import SceneQueryAgent, SceneQueryAgentError

logger = logging.getLogger(__name__)

_REPAIRABLE_OPERATIONAL_HINTS = (
    "no such column",
    "no such function",
    "syntax error",
    "misuse of aggregate",
    "ambiguous column",
    "does not exist",
)


def _is_repairable_execution_error(exc: Exception) -> bool:
    """Return True for DB SQL errors (syntax/function/column/type) worth 1 LLM repair."""
    if isinstance(
        exc,
        (
            asyncio.CancelledError,
            asyncio.TimeoutError,
            QueryTimeoutError,
            QueryTooBroadError,
            QuerySafetyError,
            SceneQueryAgentError,
            DisconnectionError,
            InterfaceError,
        ),
    ):
        return False
    if isinstance(exc, (ProgrammingError, DataError, InternalError)):
        return not bool(getattr(exc, "connection_invalidated", False))
    if isinstance(exc, OperationalError):
        if getattr(exc, "connection_invalidated", False):
            return False
        message = str(exc).lower()
        return any(hint in message for hint in _REPAIRABLE_OPERATIONAL_HINTS)
    if isinstance(exc, DBAPIError):
        if getattr(exc, "connection_invalidated", False):
            return False
        message = str(exc).lower()
        return any(hint in message for hint in _REPAIRABLE_OPERATIONAL_HINTS)
    return False

EventHandler = Callable[[dict[str, Any]], Awaitable[None]]
EngineResolver = Callable[[str], Any | Awaitable[Any]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _error_details(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, QueryTooBroadError):
        return {
            "code": exc.code,
            "message": exc.user_message,
            "scene_name": exc.scene_name,
            "estimated_rows": exc.estimated_rows,
            "threshold": exc.threshold,
            "suggestions": exc.suggestions,
        }
    # The driver's statement timeout is a subclass of TimeoutError.
    if isinstance(exc, QueryTimeoutError):
        return {
            "code": exc.code,
            "message": exc.user_message,
            "timeout_seconds": exc.timeout_seconds,
        }
    if isinstance(exc, asyncio.TimeoutError):
        return {"code": "AGENT_TIMEOUT", "message": "Task timed out"}
    if isinstance(exc, SceneQueryAgentError):
        return {"code": exc.code, "message": exc.message}
    return {"code": type(exc).__name__, "message": str(exc)}


@dataclass
class SceneTask:
    task: PlanTask
    snapshot: Snapshot
    on_event: EventHandler | None = None
    sql: str | None = None
    result: SceneResult | None = None
    error: dict[str, Any] | None = None

    async def generate(self, agent: SceneQueryAgent) -> None:
        async with self._stage("sql_gen"):
            schema = self.snapshot.runtime_config.get("schema")
            dialect = schema.get("dialect") if isinstance(schema, dict) else None
            sql = await agent.build_sql(
                self.snapshot, self.task.question, dialect=dialect
            )
            if not sql or not sql.strip():
                raise SceneQueryAgentError("SCENE_SQL_INVALID", "场景未返回查询语句。")
            self.sql = sql

    async def execute(
        self,
        service: SceneQueryService,
        resolve: EngineResolver,
        timeout: float,
        *,
        sql_agent: SceneQueryAgent | None = None,
    ) -> None:
        async with self._stage("sql_exec"):
            engine = resolve(self.snapshot.runtime_config["data_source"])
            if isawaitable(engine):
                engine = await engine
            common = dict(
                task_id=self.task.task_id,
                snapshot=self.snapshot,
                engine=engine,
                rag={"question": self.task.question},
            )
            if self.sql is None:
                work = asyncio.to_thread(
                    service.execute, spec=self.task.query_spec(), **common
                )
                self.result = await asyncio.wait_for(work, timeout=timeout)
                return

            try:
                work = asyncio.to_thread(service.execute_sql, sql=self.sql, **common)
                self.result = await asyncio.wait_for(work, timeout=timeout)
            except Exception as exc:
                repair_fn = getattr(sql_agent, "repair_sql", None)
                if not callable(repair_fn) or not _is_repairable_execution_error(exc):
                    raise
                schema = self.snapshot.runtime_config.get("schema")
                dialect = getattr(getattr(engine, "dialect", None), "name", None) or (
                    schema.get("dialect") if isinstance(schema, dict) else None
                )
                logger.warning(
                    "AskData SQL execution failed; repairing SQL scene_id=%s error_type=%s",
                    self.task.scene_id,
                    type(exc).__name__,
                )
                repaired_sql = await repair_fn(
                    self.snapshot,
                    self.task.question,
                    failed_sql=self.sql,
                    error_message=str(exc),
                    dialect=dialect,
                )
                if not repaired_sql or not repaired_sql.strip():
                    raise
                self.sql = repaired_sql
                retry_work = asyncio.to_thread(
                    service.execute_sql, sql=self.sql, **common
                )
                self.result = await asyncio.wait_for(retry_work, timeout=timeout)

    @asynccontextmanager
    async def _stage(self, name: str) -> AsyncIterator[None]:
        """Record a scene-local failure once. Cancellation still stops the run."""
        started = monotonic()
        started_at = _utc_now()

        async def emit(status: str) -> None:
            if self.on_event is None:
                return
            terminal = status != "running"
            duration = int((monotonic() - started) * 1000) if terminal else None
            result = None
            if status == "done":
                if self.result is None:
                    result = {"generated": True, "validated": True}
                else:
                    duration = self.result.duration_ms
                    result = {
                        "row_count": self.result.row_count,
                        "truncated": self.result.truncated,
                    }
            await self.on_event(
                {
                    "stage": name,
                    "task_id": self.task.task_id,
                    "scene_id": self.task.scene_id,
                    "status": status,
                    "started_at": started_at,
                    "ended_at": _utc_now() if terminal else None,
                    "duration_ms": duration,
                    "result": result,
                    "error": self.error,
                }
            )

        await emit("running")
        try:
            yield
        except asyncio.CancelledError:
            await emit("cancelled")
            raise
        except Exception as exc:
            self.error = {
                "task_id": self.task.task_id,
                "scene_id": self.task.scene_id,
                **_error_details(exc),
            }
            await emit("failed")
        else:
            await emit("done")
