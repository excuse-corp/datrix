"""AST-scoped text predicate analysis and zero-result fallback rewriting.

Phase 1 replacement for blind pre-execution LLM SQL retries:
1. Layer 1 (Syntax & Contract Invariants): only inspect non-negated WHERE/HAVING
   filter equalities, never SELECT projection bucketing (FILTER / CASE) or JOIN
   conditions, and exempt identifiers, code-paired dictionary columns, status /
   level / grade / type / category enums, documented semantic literals, and
   person-name columns (unless fuzzy name search is explicitly requested).
2. Layer 2 (Execution-Driven Deterministic Fallback): only when initial SQL
   execution returns an effectively empty result (0 rows, or 0 unfiltered count /
   all-NULL ungrouped aggregates under a WHERE filter), deterministically relax
   eligible WHERE equalities into case-insensitive contains predicates via
   sqlglot AST without paying an extra LLM round-trip.
"""

from __future__ import annotations

import re
from typing import Any

import sqlglot
from sqlglot import exp

from ..schemas.snapshot import Snapshot
from .ast_validator import QueryAstValidator

_TEXT_DATA_TYPE_HINTS = ("char", "clob", "string", "text", "varchar", "nvarchar")
_FIXED_CHAR_RE = re.compile(r"^\s*n?char\s*\(\s*(\d+)\s*\)\s*$", re.IGNORECASE)

_EXACT_MATCH_QUESTION_HINTS = (
    "exact",
    "完全一致",
    "完全匹配",
    "完全等于",
    "精确",
    "严格等于",
    "一字不差",
    "等于",
    "编号",
    "编码",
    "唯一标识",
    "主键",
)

_FUZZY_PERSON_QUESTION_HINTS = (
    "姓",
    "名字含",
    "名字包含",
    "名字带",
    "名字里",
    "姓名含",
    "姓名包含",
    "姓名带",
    "模糊",
)

_IDENTIFIER_OR_STRUCTURED_TOKENS = frozenset(
    {
        "id",
        "ids",
        "no",
        "num",
        "number",
        "uuid",
        "code",
        "codes",
        "flag",
        "flags",
        "bool",
        "boolean",
        "order",
        "seq",
        "rank",
        "year",
        "years",
        "date",
        "time",
        "timestamp",
        "amount",
        "count",
        "qty",
        "status",
        "state",
        "phase",
        "stage",
        "type",
        "types",
        "category",
        "categories",
        "level",
        "levels",
        "grade",
        "grades",
        "tier",
    }
)

_STRUCTURED_METADATA_HINTS = (
    "主键",
    "编号",
    "编码",
    "代码",
    "工号",
    "职工号",
    "学号",
    "序号",
    "排序",
    "顺序",
    "年份",
    "年度",
    "日期",
    "时间",
    "金额",
    "数量",
    "字数",
    "是否",
    "状态",
    "状况",
    "阶段",
    "类型",
    "类别",
    "级别",
    "等级",
    "等次",
    "门类",
)

_PERSON_COLUMN_EXACT_NAMES = frozenset(
    {
        "person_name",
        "recipient_name",
        "director_name",
        "author_name",
        "first_author_name",
        "leader_name",
        "project_leader_name",
        "platform_executive_director_name",
        "user_name",
        "username",
        "teacher_name",
        "student_name",
        "employee_name",
        "staff_name",
        "contact_name",
        "manager_name",
        "project_contact",
        "project_manager",
        "project_grid_manager",
    }
)

_PERSON_COLUMN_SUFFIXES = (
    "_person_name",
    "_author_name",
    "_leader_name",
    "_director_name",
    "_recipient_name",
    "_manager_name",
    "_contact_name",
    "_teacher_name",
    "_employee_name",
)

_PERSON_METADATA_HINTS = (
    "姓名",
    "负责人",
    "联系人",
    "第一作者",
    "作者姓名",
    "完成人",
    "获奖人",
)

_LABEL_SUFFIXES = ("_name", "_label", "_text", "_title", "_desc", "_cn", "_zh")

_NUMERIC_OR_DATE_LITERAL_RE = re.compile(r"^\d+(?:[-/.:]\d+)*$")
_BOOLEAN_LITERALS = frozenset({"true", "false", "yes", "no", "null", "none", "y", "n"})

# Extract documented literals from SQL IN/equality snippets or enum descriptions in Markdown
_DOC_SQL_EQ_LITERAL_RE = re.compile(r"""(?:=|!=|<>)\s*'([^'\n]{1,64})'""")
_DOC_SQL_IN_BLOCK_RE = re.compile(r"""\bIN\s*\(([^)\n]{1,400})\)""", re.IGNORECASE)
_DOC_SINGLE_QUOTED_RE = re.compile(r"""'([^'\n]{1,64})'""")
_DOC_BACKTICK_RE = re.compile(r"""`([^`\n]{1,64})`""")
_DOC_ENUM_LINE_HINTS = ("枚举", "可选值", "取值范围", "常见取值", "字典值", "固定值")


def question_requests_exact_match(question: str | None) -> bool:
    normalized = str(question or "").lower()
    if not normalized:
        return False
    return any(hint in normalized for hint in _EXACT_MATCH_QUESTION_HINTS) or bool(
        re.search(r"\b(?:id|uuid)\b", normalized)
    )


def question_requests_fuzzy_person_match(question: str | None) -> bool:
    normalized = str(question or "").lower()
    if not normalized:
        return False
    return any(hint in normalized for hint in _FUZZY_PERSON_QUESTION_HINTS)


def snapshot_column_metadata(snapshot: Snapshot) -> dict[str, dict[str, Any]]:
    schema = snapshot.runtime_config.get("schema", {})
    columns = schema.get("columns") if isinstance(schema, dict) else None
    if not isinstance(columns, list):
        return {}
    metadata: dict[str, dict[str, Any]] = {}
    for column in columns:
        if not isinstance(column, dict):
            continue
        name = str(column.get("name") or "").strip()
        if name:
            metadata[name.lower()] = column
    return metadata


def extract_documented_enum_literals(snapshot: Snapshot) -> set[str]:
    """Extract canonical enum/caliber string literals declared in Scene Markdown."""
    documents = snapshot.runtime_config.get("documents", {})
    if not isinstance(documents, dict):
        return set()
    texts = [
        str(documents.get(key) or "")
        for key in ("business_semantics_md", "data_dictionary_md", "semantic_md")
    ]
    combined = "\n".join(part for part in texts if part)
    if not combined:
        return set()

    literals: set[str] = set()
    for match in _DOC_SQL_EQ_LITERAL_RE.finditer(combined):
        val = match.group(1).strip()
        if val and "%" not in val:
            literals.add(val)
    for block_match in _DOC_SQL_IN_BLOCK_RE.finditer(combined):
        for lit_match in _DOC_SINGLE_QUOTED_RE.finditer(block_match.group(1)):
            val = lit_match.group(1).strip()
            if val and "%" not in val:
                literals.add(val)
    for line in combined.splitlines():
        if any(hint in line for hint in _DOC_ENUM_LINE_HINTS):
            for pattern in (_DOC_BACKTICK_RE, _DOC_SINGLE_QUOTED_RE):
                for match in pattern.finditer(line):
                    val = match.group(1).strip()
                    if (
                        val
                        and "%" not in val
                        and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", val)
                    ):
                        literals.add(val)
    return literals


def _column_tokens(column_name: str) -> list[str]:
    return [token for token in re.split(r"[^a-z0-9]+", column_name.lower()) if token]


def _has_paired_code_column(
    column_name: str, column_metadata: dict[str, dict[str, Any]]
) -> bool:
    """Return True if a sibling `<stem>_code` column exists in the bound view."""
    if not column_metadata:
        return False
    normalized = column_name.lower()
    stems = {normalized}
    for suffix in _LABEL_SUFFIXES:
        if normalized.endswith(suffix) and len(normalized) > len(suffix):
            stems.add(normalized[: -len(suffix)])
    return any(f"{stem}_code" in column_metadata for stem in stems)


def _is_person_column(
    column_name: str, metadata: dict[str, Any]
) -> bool:
    normalized = column_name.lower()
    if normalized in _PERSON_COLUMN_EXACT_NAMES:
        return True
    if any(normalized.endswith(suffix) for suffix in _PERSON_COLUMN_SUFFIXES):
        return True
    combined_meta = " ".join(
        str(metadata.get(key) or "")
        for key in ("comment", "label", "description", "semantic_type")
    )
    return any(hint in combined_meta for hint in _PERSON_METADATA_HINTS)


def _is_text_like_column(
    column_name: str, column_metadata: dict[str, dict[str, Any]]
) -> bool:
    if not column_metadata or column_name.lower() not in column_metadata:
        # CTE alias or schema without explicit column list: defer to name/literal checks
        return True
    metadata = column_metadata[column_name.lower()]
    data_type = str(metadata.get("data_type") or "").strip().lower()
    normalized_type = str(metadata.get("normalized_type") or "").strip().lower()

    fixed_char = _FIXED_CHAR_RE.match(data_type)
    if fixed_char and int(fixed_char.group(1)) <= 16:
        # Short fixed-width CHAR(n) columns (e.g., CHAR(2), CHAR(12)) are codes
        return False

    if normalized_type and normalized_type not in {"string", "text"}:
        return False
    if data_type and not any(hint in data_type for hint in _TEXT_DATA_TYPE_HINTS):
        return normalized_type in {"string", "text"}
    return True


def _is_relaxable_column_and_literal(
    column_name: str,
    literal_value: str,
    *,
    column_metadata: dict[str, dict[str, Any]],
    documented_literals: set[str],
    question: str | None,
) -> bool:
    val = str(literal_value or "").strip()
    if len(val) <= 1 or "%" in val or "_" in val:
        return False
    if _NUMERIC_OR_DATE_LITERAL_RE.fullmatch(val) or val.lower() in _BOOLEAN_LITERALS:
        return False
    if val in documented_literals:
        return False

    normalized = column_name.lower()
    if not _is_text_like_column(normalized, column_metadata):
        return False

    tokens = _column_tokens(normalized)
    if any(token in _IDENTIFIER_OR_STRUCTURED_TOKENS for token in tokens):
        return False

    if _has_paired_code_column(normalized, column_metadata):
        return False

    metadata = column_metadata.get(normalized, {})
    combined = " ".join(
        str(value or "")
        for value in (
            normalized,
            metadata.get("comment"),
            metadata.get("label"),
            metadata.get("description"),
            metadata.get("semantic_type"),
        )
    ).lower()
    if any(hint in combined for hint in _STRUCTURED_METADATA_HINTS):
        return False

    if _is_person_column(normalized, metadata) and not question_requests_fuzzy_person_match(
        question
    ):
        return False

    return True


def _string_literal_equality_pair(
    node: exp.EQ,
) -> tuple[exp.Column, exp.Literal] | None:
    left = node.args.get("this")
    right = node.args.get("expression")
    if (
        isinstance(left, exp.Column)
        and isinstance(right, exp.Literal)
        and right.is_string
    ):
        return left, right
    if (
        isinstance(right, exp.Column)
        and isinstance(left, exp.Literal)
        and left.is_string
    ):
        return right, left
    return None


def _is_in_non_negated_filter_scope(node: exp.EQ) -> bool:
    """Ensure `=` sits inside a SELECT's WHERE/HAVING filter, not FILTER/CASE/JOIN/NOT."""
    current: exp.Expression | None = node.parent
    saw_select_filter = False
    while current is not None:
        if isinstance(current, (exp.Filter, exp.Case, exp.Join, exp.Not)):
            return False
        if isinstance(current, (exp.Where, exp.Having)) and isinstance(
            current.parent, exp.Select
        ):
            saw_select_filter = True
        if isinstance(current, exp.Select):
            return saw_select_filter
        current = current.parent
    return False


def find_relaxable_filter_columns(
    sql: str,
    snapshot: Snapshot,
    question: str | None = None,
    *,
    dialect: str | None = None,
) -> list[str]:
    """Return ordered unique column names in WHERE/HAVING eligible for contains relaxation."""
    if question_requests_exact_match(question):
        return []
    read_dialect = QueryAstValidator._sqlglot_dialect(dialect)
    try:
        statements = sqlglot.parse(sql, read=read_dialect)
    except Exception:
        return []

    column_metadata = snapshot_column_metadata(snapshot)
    documented_literals = extract_documented_enum_literals(snapshot)
    columns: list[str] = []
    for statement in statements:
        if statement is None:
            continue
        for eq_node in statement.find_all(exp.EQ):
            if not _is_in_non_negated_filter_scope(eq_node):
                continue
            pair = _string_literal_equality_pair(eq_node)
            if pair is None:
                continue
            col_node, lit_node = pair
            if _is_relaxable_column_and_literal(
                col_node.name,
                str(lit_node.this),
                column_metadata=column_metadata,
                documented_literals=documented_literals,
                question=question,
            ):
                columns.append(col_node.name)
    return list(dict.fromkeys(columns))


def relax_filter_equalities_sql(
    sql: str,
    snapshot: Snapshot,
    question: str | None = None,
    *,
    dialect: str | None = None,
) -> tuple[str | None, list[str]]:
    """Deterministically rewrite eligible WHERE/HAVING `col = 'val'` into contains predicates."""
    if question_requests_exact_match(question):
        return None, []
    read_dialect = QueryAstValidator._sqlglot_dialect(dialect)
    try:
        statements = sqlglot.parse(sql, read=read_dialect)
    except Exception:
        return None, []
    if len(statements) != 1 or statements[0] is None:
        return None, []

    statement = statements[0].copy()
    column_metadata = snapshot_column_metadata(snapshot)
    documented_literals = extract_documented_enum_literals(snapshot)
    use_ilike = (read_dialect or "").lower() in {"postgres", "postgresql"}

    relaxed_columns: list[str] = []
    targets: list[tuple[exp.EQ, exp.Column, str]] = []
    for eq_node in statement.find_all(exp.EQ):
        if not _is_in_non_negated_filter_scope(eq_node):
            continue
        pair = _string_literal_equality_pair(eq_node)
        if pair is None:
            continue
        col_node, lit_node = pair
        raw_val = str(lit_node.this or "").strip()
        if _is_relaxable_column_and_literal(
            col_node.name,
            raw_val,
            column_metadata=column_metadata,
            documented_literals=documented_literals,
            question=question,
        ):
            targets.append((eq_node, col_node, raw_val))

    if not targets:
        return None, []

    for eq_node, col_node, raw_val in targets:
        pattern = f"%{raw_val}%"
        if use_ilike:
            replacement: exp.Expression = exp.ILike(
                this=col_node.copy(),
                expression=exp.Literal.string(pattern),
            )
        else:
            replacement = exp.Like(
                this=exp.Lower(this=col_node.copy()),
                expression=exp.Literal.string(pattern.lower()),
            )
        eq_node.replace(replacement)
        relaxed_columns.append(col_node.name)

    unique_columns = list(dict.fromkeys(relaxed_columns))
    rendered = statement.sql(dialect=read_dialect)
    return rendered, unique_columns


def _is_zero_number(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


def is_effectively_empty_sql_result(
    sql: str,
    keys: list[str],
    rows: list[dict[str, Any]],
    *,
    dialect: str | None = None,
) -> bool:
    """Return True when SQL matched zero underlying records.

    Handles both:
    - Detail or GROUP BY queries returning 0 rows.
    - Ungrouped aggregate SELECTs with a WHERE filter returning 1 summary row
      where an unfiltered COUNT is 0 (or unfiltered SUM/AVG/MIN/MAX are all NULL).
    """
    if not rows:
        return True
    if len(rows) != 1:
        return False

    read_dialect = QueryAstValidator._sqlglot_dialect(dialect)
    try:
        statements = sqlglot.parse(sql, read=read_dialect)
    except Exception:
        return False
    if len(statements) != 1 or statements[0] is None:
        return False

    statement = statements[0]
    select = statement if isinstance(statement, exp.Select) else statement.find(exp.Select)
    # For CTEs (`WITH ... SELECT ...`), inspect the outermost SELECT (`statement.this`)
    if isinstance(statement, exp.With) and isinstance(statement.this, exp.Select):
        select = statement.this
    if not isinstance(select, exp.Select):
        return False
    if select.args.get("group") is not None:
        return False
    has_any_where = any(
        sub_select.args.get("where") is not None
        and not isinstance(sub_select.parent, exp.Filter)
        for sub_select in statement.find_all(exp.Select)
    )
    if not has_any_where:
        return False

    row = rows[0] if isinstance(rows[0], dict) else {}
    unfiltered_count_values: list[Any] = []
    unfiltered_other_agg_values: list[Any] = []

    for idx, proj in enumerate(select.expressions):
        target = proj.this if isinstance(proj, exp.Alias) else proj
        # Skip conditional/filtered bucket projections (`FILTER (WHERE ...)` or `CASE WHEN ...`)
        if isinstance(target, exp.Filter) or target.find(exp.Filter) or target.find(exp.Case):
            continue
        aggs = list(target.find_all(exp.AggFunc))
        if not aggs:
            continue
        col_key = proj.alias_or_name or (keys[idx] if idx < len(keys) else None)
        if not col_key or col_key not in row:
            continue
        val = row[col_key]
        if any(isinstance(agg, exp.Count) for agg in aggs):
            # Ignore derived expressions dividing/subtracting counts; only direct/coalesced COUNT
            if isinstance(target, (exp.Count, exp.Coalesce)):
                unfiltered_count_values.append(val)
        else:
            unfiltered_other_agg_values.append(val)

    if unfiltered_count_values:
        return any(_is_zero_number(v) for v in unfiltered_count_values)
    if unfiltered_other_agg_values:
        return all(v is None for v in unfiltered_other_agg_values)
    return False


__all__ = [
    "extract_documented_enum_literals",
    "find_relaxable_filter_columns",
    "is_effectively_empty_sql_result",
    "question_requests_exact_match",
    "question_requests_fuzzy_person_match",
    "relax_filter_equalities_sql",
    "snapshot_column_metadata",
]
