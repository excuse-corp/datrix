from __future__ import annotations

from sqlalchemy import create_engine, text

from dbgpt_app.scene.ask_data.query import QuerySpec
from dbgpt_app.scene.ask_data.query_service import SceneQueryService
from dbgpt_app.tests.scene.ask_data.test_query import _snapshot


def test_scene_query_service_returns_scene_result():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE vw_contracts ("
                "department_id TEXT, contract_amount INTEGER, signed_date TEXT)"
            )
        )
        connection.execute(
            text("INSERT INTO vw_contracts VALUES ('D1', 10, '2026-01-01')")
        )
    snapshot = _snapshot().model_copy(
        update={
            "runtime_config": {
                **_snapshot().runtime_config,
                "view": "vw_contracts",
            }
        }
    )
    result = SceneQueryService().execute(
        task_id="task-1",
        spec=QuerySpec(dimensions=["department"], metrics=["contract_amount"], limit=2),
        snapshot=snapshot,
        engine=engine,
    )

    assert result.status == "succeeded"
    assert result.row_count == 1
    assert result.rows[0]["contract_amount"] == 10
    columns = {column.key: column for column in result.columns}
    assert columns["contract_amount"].type == "metric"
    assert columns["contract_amount"].semantic_key == "contract_amount"
    assert columns["contract_amount"].aggregation == "sum"
    assert columns["department"].type == "dimension"
    assert result.time_basis is None
    lineage = {item.source_field: item for item in result.field_lineage}
    assert lineage["department_id"].roles == ["select", "group_by"]
    assert lineage["contract_amount"].roles == ["aggregate"]
    assert lineage["contract_amount"].aggregation == "sum"
    assert lineage["contract_amount"].result_keys == ["contract_amount"]
    assert lineage["contract_amount"].field_ref == (
        "contracts@snap_contracts:contract_amount"
    )
    assert result.sql and "vw_contracts" in result.sql
    assert result.sql_explanation and result.sql_explanation["source"] == "vw_contracts"


def test_numeric_result_dimension_is_not_inferred_as_metric():
    snapshot = _snapshot().model_copy(
        update={
            "runtime_config": {
                **_snapshot().runtime_config,
                "query_model": {
                    **_snapshot().runtime_config["query_model"],
                    "dimensions": [{"key": "fiscal_year", "field": "fiscal_year"}],
                },
            }
        }
    )

    column = SceneQueryService._result_column(snapshot, "fiscal_year")

    assert column.type == "dimension"


def test_result_column_uses_custom_semantic_key_from_scene_dictionary():
    semantic_md = """---
schema_version: "1"
scene_id: contracts
name: 合同分析
data_source: test
view: dbo.vw_contracts
---
<!-- dataman:document=data-dictionary -->
# 数据字典

| 字段 | 业务名称 | 语义键 | 单位 | 聚合方式 |
| --- | --- | --- | --- | --- |
| contract_amount | 合同金额 | finance.contract.signed_amount | 元 | sum |

<!-- dataman:document=business-semantics -->
# 业务语义说明

合同金额按合同签订口径统计。
"""
    base = _snapshot()
    snapshot = base.model_copy(
        update={
            "runtime_config": {
                **base.runtime_config,
                "documents": {"semantic_md": semantic_md},
            }
        }
    )

    column = SceneQueryService._result_column(snapshot, "contract_amount")

    assert column.type == "metric"
    assert column.semantic_key == "finance.contract.signed_amount"
    assert column.label == "合同金额"
    assert column.source_field == "contract_amount"
    assert column.aggregation == "sum"
    assert column.unit == "元"


def test_execute_sql_records_exact_field_uses_and_time_profile():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE vw_contracts ("
                "department_id TEXT, contract_amount INTEGER, signed_date TEXT)"
            )
        )
        connection.execute(
            text("INSERT INTO vw_contracts VALUES ('D1', 10, '2026-01-01')")
        )
    base = _snapshot()
    snapshot = base.model_copy(
        update={"runtime_config": {**base.runtime_config, "view": "vw_contracts"}}
    )
    sql = (
        "SELECT department_id AS department, SUM(contract_amount) AS total "
        "FROM vw_contracts WHERE signed_date >= '2026-01-01' "
        "AND signed_date < '2026-04-01' GROUP BY department_id"
    )

    result = SceneQueryService().execute_sql(
        task_id="task-sql",
        sql=sql,
        snapshot=snapshot,
        engine=engine,
    )

    lineage = {item.source_field: item for item in result.field_lineage}
    assert lineage["department_id"].roles == ["select", "group_by"]
    assert lineage["contract_amount"].aggregation == "sum"
    assert lineage["contract_amount"].result_keys == ["total"]
    assert lineage["signed_date"].roles == ["filter", "time_filter"]
    assert result.grain == ["department"]
    assert result.time_range is not None
    assert result.time_range.start.isoformat() == "2026-01-01T00:00:00"
    assert result.time_range.end_exclusive.isoformat() == "2026-04-01T00:00:00"


def _contracts_matching_snapshot():
    base = _snapshot()
    return base.model_copy(
        update={
            "runtime_config": {
                **base.runtime_config,
                "view": "vw_contracts",
                "schema": {
                    "dialect": "sqlite",
                    "columns": [
                        {
                            "name": "department_name",
                            "data_type": "VARCHAR(255)",
                            "normalized_type": "string",
                            "comment": "所属部门",
                        },
                        {
                            "name": "winning_bidder",
                            "data_type": "VARCHAR(1000)",
                            "normalized_type": "string",
                            "comment": None,
                        },
                        {
                            "name": "person_name",
                            "data_type": "VARCHAR(255)",
                            "normalized_type": "string",
                            "comment": "负责人姓名",
                        },
                        {
                            "name": "project_status",
                            "data_type": "VARCHAR(64)",
                            "normalized_type": "string",
                            "comment": "项目状态",
                        },
                        {
                            "name": "contract_amount",
                            "data_type": "INTEGER",
                            "normalized_type": "number",
                            "comment": "合同金额",
                        },
                    ],
                },
            }
        }
    )


def test_execute_sql_relaxes_text_equality_only_on_zero_result():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE vw_contracts ("
                "department_name TEXT, winning_bidder TEXT, person_name TEXT, "
                "project_status TEXT, contract_amount INTEGER)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO vw_contracts VALUES "
                "('信息管理部（智慧校园建设办公室）', '武汉云智科技有限公司', '潘峣华', '进行中', 500), "
                "('经济学院', '光谷软件公司', '张伟', '已完成', 300), "
                "('数字经济学院', '光谷软件公司', '李四', '已完成', 200)"
            )
        )
    snapshot = _contracts_matching_snapshot()
    service = SceneQueryService()

    # 1. Detail query with partial department name -> 0 rows on `=`, auto-relaxed via AST to hit 1 row
    res_relaxed = service.execute_sql(
        task_id="t-relax-detail",
        sql="SELECT department_name, contract_amount FROM vw_contracts WHERE department_name = '智慧校园建设办公室'",
        snapshot=snapshot,
        engine=engine,
        rag={"question": "智慧校园建设办公室有哪些项目"},
    )
    assert res_relaxed.row_count == 1
    assert res_relaxed.rows[0]["contract_amount"] == 500
    assert "LIKE" in (res_relaxed.sql or "").upper()
    assert "自动按包含匹配放宽" in res_relaxed.sql_explanation["summary"]

    # 2. Exact match already hits ('经济学院' -> 1 row) -> MUST NOT broaden to include '数字经济学院'
    res_exact_hit = service.execute_sql(
        task_id="t-exact-hit",
        sql="SELECT department_name, contract_amount FROM vw_contracts WHERE department_name = '经济学院'",
        snapshot=snapshot,
        engine=engine,
        rag={"question": "经济学院有哪些项目"},
    )
    assert res_exact_hit.row_count == 1
    assert res_exact_hit.rows[0]["department_name"] == "经济学院"
    assert "LIKE" not in (res_exact_hit.sql or "").upper()

    # 3. Ungrouped aggregate query on uncommented winning_bidder returning COUNT=0 -> auto-relaxed
    res_agg = service.execute_sql(
        task_id="t-relax-agg",
        sql=(
            "SELECT COUNT(*) AS cnt, SUM(contract_amount) AS total "
            "FROM vw_contracts WHERE winning_bidder = '云智科技'"
        ),
        snapshot=snapshot,
        engine=engine,
        rag={"question": "云智科技中标了多少金额"},
    )
    assert res_agg.rows[0]["cnt"] == 1
    assert res_agg.rows[0]["total"] == 500
    assert "自动按包含匹配放宽" in res_agg.sql_explanation["summary"]

    # 4. Person name returning 0 rows ('潘峣' vs '潘峣华') -> protected, MUST NOT false-match '潘峣华'
    res_person = service.execute_sql(
        task_id="t-person-exact",
        sql="SELECT person_name, contract_amount FROM vw_contracts WHERE person_name = '潘峣'",
        snapshot=snapshot,
        engine=engine,
        rag={"question": "潘峣有哪些项目"},
    )
    assert res_person.row_count == 0
    assert "LIKE" not in (res_person.sql or "").upper()
