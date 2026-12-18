"""Safe semantic query pipeline."""

from .ast_validator import QueryAstValidator, QuerySafetyError
from .compiler import CompiledQuery, QuerySpecCompiler
from .executor import (
    DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD,
    DEFAULT_SQL_HARD_ROW_LIMIT,
    DEFAULT_SQL_STATEMENT_TIMEOUT_SECONDS,
    QueryTimeoutError,
    QueryTooBroadError,
    SafeSceneQueryExecutor,
)
from .query_spec import (
    FieldLineage,
    OrderBy,
    QueryFilter,
    QuerySpec,
    SceneResult,
    TimeRange,
    build_field_ref,
)
from .repair import QuerySpecRepair, QuerySpecRepairError
from .validator import QuerySpecIssue, QuerySpecValidationError, QuerySpecValidator

__all__ = [
    "CompiledQuery",
    "FieldLineage",
    "OrderBy",
    "QueryAstValidator",
    "QueryFilter",
    "QuerySafetyError",
    "QuerySpec",
    "QuerySpecCompiler",
    "QuerySpecIssue",
    "QuerySpecValidationError",
    "QuerySpecValidator",
    "DEFAULT_DETAIL_ROW_BLOCK_THRESHOLD",
    "DEFAULT_SQL_HARD_ROW_LIMIT",
    "DEFAULT_SQL_STATEMENT_TIMEOUT_SECONDS",
    "QueryTimeoutError",
    "QueryTooBroadError",
    "SafeSceneQueryExecutor",
    "SceneResult",
    "TimeRange",
    "build_field_ref",
    "QuerySpecRepair",
    "QuerySpecRepairError",
]
