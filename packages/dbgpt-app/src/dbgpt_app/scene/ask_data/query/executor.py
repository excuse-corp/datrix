"""Bounded read-only execution for compiled scene queries."""

from __future__ import annotations

import json
import logging
import re
from contextlib import nullcontext
from time import monotonic
from typing import Any

from sqlalchemy import text

from ..schemas.snapshot import Snapshot
from .ast_validator import QueryAstValidator
from .capabilities import query_limits
from .compiler import CompiledQuery

logger = logging.getLogger(__name__)

DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD = 10_000
DEFAULT_SQL_HARD_ROW_LIMIT = 10_000
DEFAULT_SQL_STATEMENT_TIMEOUT_SECONDS = 15

_GROUP_BY_RE = re.compile(r"\bgroup\s+by\b", re.IGNORECASE)
_SELECT_CLAUSE_RE = re.compile(
    r"^\s*(?:with\b.*?\)\s*)?select\b(?P<select_clause>.*?)\bfrom\b",
    re.IGNORECASE | re.DOTALL,
)
_AGG_FUNC_RE = re.compile(r"\b(?:count|sum|avg|min|max)\s*\(", re.IGNORECASE)
_LIMIT_RE = re.compile(r"\blimit\s+(\d+)\b", re.IGNORECASE)
_TOP_RE = re.compile(r"\bselect\s+(?:distinct\s+)?top\s*\(?\s*(\d+)\s*\)?\b", re.IGNORECASE)
_FETCH_FIRST_RE = re.compile(
    r"\bfetch\s+(?:first|next)\s+(\d+)\s+rows?\s+only\b", re.IGNORECASE
)


class QueryTooBroadError(ValueError):
    """Raised when an unaggregated, unbounded detail query is estimated to exceed the safe row cap."""

    def __init__(
        self,
        *,
        estimated_rows: int,
        threshold: int = DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD,
        scene_id: str = "",
        scene_name: str = "",
    ) -> None:
        self.code = "QUERY_TOO_BROAD"
        self.estimated_rows = int(estimated_rows)
        self.threshold = int(threshold)
        self.scene_id = scene_id
        self.scene_name = scene_name
        label = scene_name or scene_id or "当前业务场景"
        self.suggestions = [
            "改查汇总统计（例如按部门、时间、类型等维度分组统计总数或总额）",
            "缩小查询筛选条件（例如限定年份、时间范围、具体部门或业务状态）",
            "仅查看前 100 条样例明细，先确认数据结构与关注范围",
        ]
        self.user_message = (
            f"本次查询在「{label}」中预计涉及约 {self.estimated_rows:,} 条明细记录，"
            f"超过单次明细安全上限（{self.threshold:,} 行）。直接拉取全量明细可能导致数据库负载过高、"
            f"查询超时或结果被截断而无法准确分析。建议您：\n"
            f"1. {self.suggestions[0]}；\n"
            f"2. {self.suggestions[1]}；\n"
            f"3. {self.suggestions[2]}。"
        )
        super().__init__(self.user_message)


class QueryTimeoutError(TimeoutError):
    """Raised when the database cancels a query due to server-side statement timeout."""

    def __init__(self, *, timeout_seconds: float, detail: str = "") -> None:
        self.code = "QUERY_TIMEOUT"
        self.timeout_seconds = timeout_seconds
        self.detail = detail
        self.user_message = (
            f"数据库查询超过安全限时（{int(timeout_seconds)} 秒）已被自动熔断。"
            "建议缩小时间/部门等筛选范围，或改为按维度汇总统计。"
        )
        super().__init__(self.user_message)


def _extract_explicit_row_limit(sql: str) -> int | None:
    candidates: list[int] = []
    for pattern in (_LIMIT_RE, _TOP_RE, _FETCH_FIRST_RE):
        for match in pattern.finditer(sql or ""):
            try:
                candidates.append(int(match.group(1)))
            except (TypeError, ValueError):
                continue
    return min(candidates) if candidates else None


def _is_unbounded_detail_sql(
    sql: str, *, threshold: int = DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD
) -> bool:
    """Return True when SQL is an unaggregated detail query without a small explicit row limit."""
    raw = str(sql or "").strip()
    if not raw:
        return False
    if _GROUP_BY_RE.search(raw):
        return False
    select_match = _SELECT_CLAUSE_RE.search(raw)
    if select_match and _AGG_FUNC_RE.search(select_match.group("select_clause")):
        return False
    explicit_limit = _extract_explicit_row_limit(raw)
    if explicit_limit is not None and explicit_limit <= threshold:
        return False
    return True


def _is_db_timeout_exception(exc: Exception) -> bool:
    text_msg = f"{type(exc).__name__}: {exc}".lower()
    return any(
        token in text_msg
        for token in (
            "querycanceled",
            "statement timeout",
            "canceling statement due to statement timeout",
            "lock request time out period exceeded",
            "timeout expired",
        )
    )


class SafeSceneQueryExecutor:
    def __init__(self, ast_validator: QueryAstValidator | None = None):
        self.ast_validator = ast_validator or QueryAstValidator()

    def _estimate_query_rows(
        self,
        connection: Any,
        dialect_name: str,
        compiled: CompiledQuery,
    ) -> int | None:
        """Estimate result row count using planner EXPLAIN without executing the query."""
        if dialect_name not in {"postgres", "postgresql"}:
            return None
        try:
            # Run EXPLAIN inside a SAVEPOINT so any planner/SQL error rolls back
            # only the EXPLAIN probe instead of aborting the outer PG transaction.
            savepoint = (
                connection.begin_nested()
                if hasattr(connection, "begin_nested")
                else nullcontext()
            )
            with savepoint:
                explain_sql = f"EXPLAIN (FORMAT JSON) {compiled.sql}"
                row = connection.execute(
                    text(explain_sql), compiled.parameters
                ).fetchone()
            if not row:
                return None
            raw_plan = row[0]
            plan_data = json.loads(raw_plan) if isinstance(raw_plan, str) else raw_plan
            if isinstance(plan_data, list) and plan_data:
                root_plan = plan_data[0].get("Plan") if isinstance(plan_data[0], dict) else None
                if isinstance(root_plan, dict) and root_plan.get("Plan Rows") is not None:
                    return int(round(float(root_plan["Plan Rows"])))
        except Exception:
            logger.debug("EXPLAIN row estimation skipped due to error", exc_info=True)
        return None

    def execute(
        self,
        engine: Any,
        compiled: CompiledQuery,
        snapshot: Snapshot,
        *,
        enforce_row_limit: bool = True,
    ) -> tuple[list[str], list[dict[str, Any]], bool, int]:
        dialect_name = engine.dialect.name.lower()
        self.ast_validator.validate(compiled.sql, snapshot, dialect=dialect_name)
        started = monotonic()
        limits = query_limits(snapshot)

        raw_max_rows = limits.get("max_rows", 1000)
        configured_max_rows = (
            int(raw_max_rows)
            if isinstance(raw_max_rows, (int, float)) and raw_max_rows > 0
            else None
        )
        if enforce_row_limit:
            max_rows = configured_max_rows
        else:
            max_rows = max(configured_max_rows or 0, DEFAULT_SQL_HARD_ROW_LIMIT)

        raw_block_threshold = limits.get(
            "max_detail_rows_before_block", DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD
        )
        detail_block_threshold = (
            int(raw_block_threshold)
            if isinstance(raw_block_threshold, (int, float)) and raw_block_threshold > 0
            else DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD
        )

        max_columns = limits.get("max_columns", 100)
        max_cell_bytes = limits.get("max_cell_bytes", 16384)
        max_result_bytes = limits.get("max_result_bytes", 4 * 1024 * 1024)
        raw_timeout = limits.get("timeout_seconds")
        timeout_seconds = (
            float(raw_timeout)
            if isinstance(raw_timeout, (int, float)) and raw_timeout > 0
            else float(DEFAULT_SQL_STATEMENT_TIMEOUT_SECONDS)
        )

        if dialect_name not in {"mssql", "sqlite", "postgres", "postgresql"}:
            raise ValueError("UNSUPPORTED_SQL_DIALECT")

        with engine.connect() as connection:
            tx_ctx = (
                connection.begin()
                if dialect_name in {"postgres", "postgresql"}
                else nullcontext()
            )
            with tx_ctx:
                timeout_ms = max(1000, int(timeout_seconds * 1000))
                if dialect_name in {"postgres", "postgresql"}:
                    try:
                        savepoint = (
                            connection.begin_nested()
                            if hasattr(connection, "begin_nested")
                            else nullcontext()
                        )
                        with savepoint:
                            connection.execute(
                                text(f"SET LOCAL statement_timeout = {timeout_ms}")
                            )
                    except Exception:
                        logger.debug(
                            "Failed to set PostgreSQL statement_timeout", exc_info=True
                        )
                elif dialect_name == "mssql":
                    try:
                        connection.execute(text(f"SET LOCK_TIMEOUT {timeout_ms}"))
                    except Exception:
                        logger.debug("Failed to set MSSQL LOCK_TIMEOUT", exc_info=True)

                # Pre-execution EXPLAIN gate for unbounded detail queries
                if _is_unbounded_detail_sql(
                    compiled.sql, threshold=detail_block_threshold
                ):
                    estimated_rows = self._estimate_query_rows(
                        connection, dialect_name, compiled
                    )
                    if (
                        estimated_rows is not None
                        and estimated_rows > detail_block_threshold
                    ):
                        scene_name = ""
                        if isinstance(snapshot.routing_projection, dict):
                            scene_name = str(
                                snapshot.routing_projection.get("name") or ""
                            )
                        raise QueryTooBroadError(
                            estimated_rows=estimated_rows,
                            threshold=detail_block_threshold,
                            scene_id=snapshot.scene_id,
                            scene_name=scene_name,
                        )

                options: dict[str, Any] = {"stream_results": True}
                if raw_timeout:
                    options["timeout"] = timeout_seconds
                try:
                    result = connection.execution_options(**options).execute(
                        text(compiled.sql), compiled.parameters
                    )
                    all_keys = list(result.keys())
                    keys = all_keys[:max_columns]
                    column_truncated = len(all_keys) > max_columns
                    rows = []
                    result_bytes = 0
                    cell_truncated = False
                    row_truncated = False
                    byte_truncated = False
                    for row in result.mappings():
                        current = {}
                        for key in keys:
                            value, was_truncated = self._bound_value(
                                row.get(key), max_cell_bytes
                            )
                            current[key] = value
                            cell_truncated = cell_truncated or was_truncated
                        result_bytes += sum(
                            len(str(value).encode("utf-8"))
                            for value in current.values()
                        )
                        if max_rows is not None and len(rows) >= max_rows:
                            row_truncated = True
                            break
                        if result_bytes > max_result_bytes:
                            byte_truncated = True
                            break
                        rows.append(current)
                except Exception as exc:
                    if _is_db_timeout_exception(exc):
                        raise QueryTimeoutError(
                            timeout_seconds=timeout_seconds, detail=str(exc)
                        ) from exc
                    raise

        truncated = (
            column_truncated
            or cell_truncated
            or row_truncated
            or byte_truncated
        )
        if truncated and max_rows is not None:
            rows = rows[:max_rows]
        return keys, rows, truncated, int((monotonic() - started) * 1000)

    @staticmethod
    def _bound_value(value: Any, max_cell_bytes: int) -> tuple[Any, bool]:
        if value is None:
            return None, False
        if isinstance(value, str):
            encoded = value.encode("utf-8")
            if len(encoded) > max_cell_bytes:
                return (
                    encoded[:max_cell_bytes].decode("utf-8", errors="ignore"),
                    True,
                )
        return value, False


__all__ = [
    "DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD",
    "DEFAULT_SQL_HARD_ROW_LIMIT",
    "DEFAULT_SQL_STATEMENT_TIMEOUT_SECONDS",
    "QueryTimeoutError",
    "QueryTooBroadError",
    "SafeSceneQueryExecutor",
]
