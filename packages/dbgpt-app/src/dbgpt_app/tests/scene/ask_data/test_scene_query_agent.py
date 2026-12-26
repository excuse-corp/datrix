import pytest

from dbgpt_app.scene.ask_data.agents import SceneQueryAgent, SceneQueryAgentError
from dbgpt_app.scene.ask_data.schemas.snapshot import SnapshotStatus
from dbgpt_app.scene.ask_data.testsupport import build_test_snapshot


@pytest.mark.asyncio
async def test_scene_selector_prompt_uses_scene_snapshots():
    snapshot = build_test_snapshot("contracts", "rev-1").model_copy(
        update={
            "routing_projection": {
                "scene_id": "contracts",
                "name": "合同分析",
                "description": "用于回答合同金额、合同项目和部门归属问题",
                "keywords": ["合同", "项目"],
            },
            "runtime_config": {
                **build_test_snapshot("contracts", "rev-1").runtime_config,
                "documents": {
                    "business_semantics_md": "国拨经费项目属于信息化项目合同分析范围。"
                },
            },
        }
    )
    prompts: list[str] = []

    async def generate(prompt: str) -> str:
        prompts.append(prompt)
        return '{"scene_ids":["contracts"],"reason":"合同金额问题"}'

    scene_ids = await SceneQueryAgent(generate).select_scenes(
        [snapshot], "国拨经费项目有哪些", max_scenes=3
    )

    assert scene_ids == ["contracts"]
    assert "## Available Scene Snapshots" in prompts[0]
    assert "snapshot_id" in prompts[0]
    assert "routing_projection" in prompts[0]
    assert "business_semantics_excerpt" in prompts[0]
    assert "国拨经费项目属于信息化项目合同分析范围" in prompts[0]
    assert "Do not perform keyword-only matching" in prompts[0]


@pytest.mark.asyncio
async def test_scene_query_agent_uses_full_documents_and_returns_valid_spec():
    snapshot = build_test_snapshot("contracts", "rev-1")
    snapshot = snapshot.model_copy(
        update={
            "status": SnapshotStatus.ACTIVE,
            "runtime_config": {
                **snapshot.runtime_config,
                "documents": {
                    "data_dictionary_md": "| amount | decimal | 合同金额 |",
                    "business_semantics_md": "金额为空时不可当作零。",
                },
            },
        }
    )
    prompts: list[str] = []

    async def generate(prompt: str) -> str:
        prompts.append(prompt)
        return '{"metrics":["contract_amount"],"limit":2}'

    spec = await SceneQueryAgent(generate).build_query_spec(snapshot, "查询合同金额")

    assert spec.metrics == ["contract_amount"]
    assert "| amount | decimal | 合同金额 |" in prompts[0]
    assert "金额为空时不可当作零。" in prompts[0]


@pytest.mark.asyncio
async def test_scene_query_agent_rejects_spec_outside_snapshot_allowlist():
    snapshot = build_test_snapshot("contracts", "rev-1").model_copy(
        update={"status": SnapshotStatus.ACTIVE}
    )

    async def generate(_: str) -> str:
        return '{"metrics":["unapproved_metric"]}'

    with pytest.raises(SceneQueryAgentError) as exc_info:
        await SceneQueryAgent(generate).build_query_spec(snapshot, "查询金额")

    assert exc_info.value.code == "SCENE_QUERY_SPEC_INVALID"


@pytest.mark.asyncio
async def test_scene_sql_prompt_includes_general_predicate_matching_guidance():
    snapshot = build_test_snapshot("contracts", "rev-1")
    snapshot = snapshot.model_copy(
        update={
            "status": SnapshotStatus.ACTIVE,
            "runtime_config": {
                **snapshot.runtime_config,
                "schema": {
                    "dialect": "postgresql",
                    "columns": [
                        {
                            "name": "subject_name",
                            "data_type": "TEXT",
                            "nullable": True,
                            "comment": "业务对象名称",
                        },
                        {
                            "name": "amount",
                            "data_type": "NUMERIC",
                            "nullable": True,
                            "comment": "金额",
                        },
                    ],
                },
            },
        }
    )
    prompts: list[str] = []

    async def generate(prompt: str) -> str:
        prompts.append(prompt)
        return (
            "SELECT subject_name, amount FROM dbo.vw_contracts "
            "WHERE subject_name LIKE '%电子签章%'"
        )

    sql = await SceneQueryAgent(generate).build_sql(
        snapshot,
        "电子签章相关业务多少钱",
        dialect="postgresql",
    )

    assert "subject_name LIKE" in sql
    assert "## Predicate Matching Guidance" in prompts[0]
    assert "natural-language text fields" in prompts[0]
    assert "structured identifiers" in prompts[0]
    assert "query-intent words" in prompts[0]
    assert "never apply it blindly to IDs" in prompts[0]
    assert "Never use SELECT *" in prompts[0]


@pytest.mark.asyncio
async def test_scene_sql_agent_repairs_one_ast_rejection():
    snapshot = _snapshot_with_sql_schema()
    prompts: list[str] = []

    async def generate(prompt: str) -> str:
        prompts.append(prompt)
        if len(prompts) == 1:
            return "SELECT * FROM dbo.vw_contracts"
        return "SELECT project_name FROM dbo.vw_contracts"

    sql = await SceneQueryAgent(generate).build_sql(
        snapshot, "查询项目名称", dialect="postgresql"
    )

    assert sql == "SELECT project_name FROM dbo.vw_contracts"
    assert len(prompts) == 2
    assert "Previous Attempt Rejected" in prompts[1]
    assert "SELECT * is not allowed" in prompts[1]


@pytest.mark.asyncio
async def test_scene_sql_agent_stops_after_one_repair_attempt():
    snapshot = _snapshot_with_sql_schema()
    prompts: list[str] = []

    async def generate(prompt: str) -> str:
        prompts.append(prompt)
        return "SELECT * FROM dbo.vw_contracts"

    with pytest.raises(SceneQueryAgentError) as exc_info:
        await SceneQueryAgent(generate).build_sql(
            snapshot, "查询项目名称", dialect="postgresql"
        )

    assert exc_info.value.code == "SCENE_SQL_INVALID"
    assert len(prompts) == 2


@pytest.mark.asyncio
async def test_scene_sql_agent_skips_pre_execution_blind_retry_and_identifies_relaxable_filter():
    snapshot = _snapshot_with_sql_schema()
    prompts: list[str] = []

    async def generate(prompt: str) -> str:
        prompts.append(prompt)
        return (
            "SELECT project_name FROM dbo.vw_contracts "
            "WHERE department_name = '智慧校园建设办公室'"
        )

    sql = await SceneQueryAgent(generate).build_sql(
        snapshot,
        "智慧校园建设办公室有哪些项目",
        dialect="postgresql",
    )

    assert len(prompts) == 1
    assert "department_name = '智慧校园建设办公室'" in sql
    relaxed_sql, cols = SceneQueryAgent.relax_text_equality_sql(
        sql,
        snapshot,
        "智慧校园建设办公室有哪些项目",
        dialect="postgresql",
    )
    assert cols == ["department_name"]
    assert relaxed_sql is not None
    assert "ILIKE '%智慧校园建设办公室%'" in relaxed_sql


@pytest.mark.asyncio
async def test_scene_sql_agent_keeps_exact_match_when_user_requests_exact():
    snapshot = _snapshot_with_sql_schema()
    prompts: list[str] = []

    async def generate(prompt: str) -> str:
        prompts.append(prompt)
        return (
            "SELECT project_name FROM dbo.vw_contracts "
            "WHERE department_name = '智慧校园建设办公室'"
        )

    sql = await SceneQueryAgent(generate).build_sql(
        snapshot,
        "所属部门完全等于智慧校园建设办公室的项目有哪些",
        dialect="postgresql",
    )

    assert len(prompts) == 1
    assert "department_name =" in sql
    relaxed_sql, cols = SceneQueryAgent.relax_text_equality_sql(
        sql,
        snapshot,
        "所属部门完全等于智慧校园建设办公室的项目有哪些",
        dialect="postgresql",
    )
    assert relaxed_sql is None
    assert cols == []


def test_sql_matching_handles_uncommented_bidder_and_exempts_filter_buckets_enums_and_persons():
    base = build_test_snapshot("awards", "rev-1")
    snapshot = base.model_copy(
        update={
            "status": SnapshotStatus.ACTIVE,
            "runtime_config": {
                **base.runtime_config,
                "view": "reporting.vw_research_awards",
                "documents": {
                    "business_semantics_md": (
                        "常见业务枚举为 `国家级奖`、`省部级奖`、`副省级`。\n"
                        "COUNT(DISTINCT award_record_id) FILTER (WHERE award_level = '国家级奖')"
                    ),
                },
                "schema": {
                    "dialect": "postgresql",
                    "columns": [
                        {
                            "name": "affiliated_unit",
                            "data_type": "VARCHAR(1500)",
                            "normalized_type": "string",
                            "comment": "所属单位。",
                        },
                        {
                            "name": "award_level",
                            "data_type": "VARCHAR(600)",
                            "normalized_type": "string",
                            "comment": "获奖级别名称。",
                        },
                        {
                            "name": "award_level_code",
                            "data_type": "CHAR(2)",
                            "normalized_type": "string",
                            "comment": "获奖级别编码。",
                        },
                        {
                            "name": "award_grade",
                            "data_type": "VARCHAR(600)",
                            "normalized_type": "string",
                            "comment": "获奖等级。",
                        },
                        {
                            "name": "recipient_name",
                            "data_type": "VARCHAR(300)",
                            "normalized_type": "string",
                            "comment": "获奖人姓名。",
                        },
                        {
                            "name": "winning_bidder",
                            "data_type": "VARCHAR(1000)",
                            "normalized_type": "string",
                            "comment": None,
                        },
                    ],
                },
            },
        }
    )

    # 1. Exact regression case: FILTER (WHERE award_level = '国家级奖') + CASE WHEN must NOT trigger
    awards_sql = """
    SELECT
      COUNT(DISTINCT award_record_id) AS total_awards,
      COUNT(DISTINCT award_record_id) FILTER (WHERE award_level = '国家级奖') AS nat_cnt,
      SUM(CASE WHEN award_grade = '一等奖' THEN 1 ELSE 0 END) AS first_cnt
    FROM reporting.vw_research_awards
    WHERE affiliated_unit LIKE '%经济学院%'
    """
    assert (
        SceneQueryAgent._narrow_text_equality_columns(
            awards_sql, snapshot, "经济学院科研获奖情况", dialect="postgresql"
        )
        == []
    )

    # 2. Code-paired / enum column in WHERE must NOT be relaxed
    enum_where_sql = (
        "SELECT award_level FROM reporting.vw_research_awards "
        "WHERE award_level = '国家级奖'"
    )
    assert (
        SceneQueryAgent._narrow_text_equality_columns(
            enum_where_sql, snapshot, "国家级获奖有哪些", dialect="postgresql"
        )
        == []
    )

    # 3. Person name column protected by default, allowed only when user asks fuzzy name query
    person_sql = (
        "SELECT award_level FROM reporting.vw_research_awards "
        "WHERE recipient_name = '潘峣'"
    )
    assert (
        SceneQueryAgent._narrow_text_equality_columns(
            person_sql, snapshot, "潘峣有哪些获奖", dialect="postgresql"
        )
        == []
    )
    assert SceneQueryAgent._narrow_text_equality_columns(
        person_sql, snapshot, "名字包含潘峣的老师有哪些获奖", dialect="postgresql"
    ) == ["recipient_name"]

    # 4. Uncommented winning_bidder (comment=None in production) IS detected as relaxable
    bidder_sql = (
        "SELECT award_level FROM reporting.vw_research_awards "
        "WHERE winning_bidder = '科技公司'"
    )
    relaxed, cols = SceneQueryAgent.relax_text_equality_sql(
        bidder_sql, snapshot, "科技公司中标了哪些项目", dialect="postgresql"
    )
    assert cols == ["winning_bidder"]
    assert relaxed is not None and "winning_bidder ILIKE '%科技公司%'" in relaxed


def _snapshot_with_sql_schema():
    snapshot = build_test_snapshot("contracts", "rev-1")
    return snapshot.model_copy(
        update={
            "status": SnapshotStatus.ACTIVE,
            "runtime_config": {
                **snapshot.runtime_config,
                "schema": {
                    "dialect": "postgresql",
                    "columns": [
                        {
                            "name": "department_name",
                            "data_type": "varchar(255)",
                            "nullable": True,
                            "comment": "所属部门",
                        },
                        {
                            "name": "project_name",
                            "data_type": "varchar(500)",
                            "nullable": True,
                            "comment": "项目名称",
                        },
                        {
                            "name": "project_contract_status",
                            "data_type": "varchar(255)",
                            "nullable": True,
                            "comment": "项目合同状态",
                        },
                        {
                            "name": "winning_bidder",
                            "data_type": "varchar(1000)",
                            "nullable": True,
                            "comment": "中标单位名称",
                        },
                    ],
                },
            },
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    ["SELECT project_name FROM other_view", "DELETE FROM dbo.vw_contracts", None],
)
async def test_sql_policy_and_provider_failures_do_not_trigger_repair(response):
    calls = []

    async def generate(prompt):
        calls.append(prompt)
        if response is None:
            raise RuntimeError("unavailable")
        return response

    with pytest.raises(SceneQueryAgentError) as error:
        await SceneQueryAgent(generate).build_sql(_snapshot_with_sql_schema(), "项目")
    assert not error.value.repairable
    assert len(calls) == 1


def test_sql_context_places_question_last_and_deduplicates_documented_columns():
    from copy import deepcopy
    from dbgpt_app.scene.ask_data.agents.context import build_scene_sql_context

    base = _snapshot_with_sql_schema()
    runtime = deepcopy(base.runtime_config)
    all_cols = runtime["schema"]["columns"]
    dict_lines = ["| 字段 | 类型 | 说明 |", "|---|---|---|"] + [
        f"| `{c['name']}` | {c['data_type']} | {c.get('comment') or ''} |"
        for c in all_cols
    ]
    runtime["documents"] = {
        "data_dictionary_md": "\n".join(dict_lines),
        "business_semantics_md": "开放格式语义说明，原样保留。",
    }
    covered = base.model_copy(update={"runtime_config": runtime})

    ctx_a = build_scene_sql_context(covered, "第一个问题", dialect="postgresql")
    ctx_b = build_scene_sql_context(covered, "第二个不同的问题", dialect="postgresql")
    marker = "## Scene SQL Agent Task\n"
    assert ctx_a.index("## Full Business Semantic Document") < ctx_a.index(marker)
    assert ctx_a.split(marker, 1)[0] == ctx_b.split(marker, 1)[0]
    assert "开放格式语义说明，原样保留。" in ctx_a
    assert "## Columns\n" not in ctx_a
    assert "## Additional Columns" not in ctx_a

    # Partially documented dictionary: keep only missing columns under Additional Columns
    partial_runtime = deepcopy(runtime)
    partial_runtime["documents"]["data_dictionary_md"] = (
        "| 字段 | 类型 | 说明 |\n"
        "|---|---|---|\n"
        "| `project_name` | varchar(255) | 项目名称 |\n"
    )
    partial = base.model_copy(update={"runtime_config": partial_runtime})
    ctx_partial = build_scene_sql_context(partial, "查询项目", dialect="postgresql")
    assert "## Columns\n" not in ctx_partial
    assert "## Additional Columns" in ctx_partial
    extra = ctx_partial.split("## Additional Columns", 1)[1].split(
        "## Full Business Semantic Document", 1
    )[0]
    assert "department_name" in extra
    assert "winning_bidder" in extra
    assert "project_name" not in extra

    # Empty or prose-only dictionary: preserve full ## Columns section
    prose_runtime = deepcopy(runtime)
    prose_runtime["documents"]["data_dictionary_md"] = "仅有一段无表格的说明。"
    prose = base.model_copy(update={"runtime_config": prose_runtime})
    ctx_prose = build_scene_sql_context(prose, "查询项目", dialect="postgresql")
    assert "## Columns\n" in ctx_prose
    assert "## Additional Columns" not in ctx_prose
    assert "project_name" in ctx_prose


@pytest.mark.asyncio
async def test_scene_sql_agent_disables_thinking_first_and_escalates_to_medium_on_retry():
    snapshot = _snapshot_with_sql_schema()
    recorded_efforts: list[str] = []

    async def generate_spec(prompt: str) -> str:
        raise AssertionError("generate_sql should be used instead of generate")

    async def generate_sql(prompt: str, *, reasoning_effort: str = "none") -> str:
        recorded_efforts.append(reasoning_effort)
        if len(recorded_efforts) == 1:
            return "SELECT * FROM dbo.vw_contracts"
        return "SELECT project_name FROM dbo.vw_contracts"

    sql = await SceneQueryAgent(
        generate_spec, generate_sql=generate_sql
    ).build_sql(snapshot, "查询项目名称", dialect="postgresql")

    assert sql == "SELECT project_name FROM dbo.vw_contracts"
    assert recorded_efforts == ["none", "medium"]


@pytest.mark.asyncio
async def test_scene_sql_agent_normalizes_postgres_ilike_function_call():
    snapshot = _snapshot_with_sql_schema()
    calls: list[str] = []

    async def generate_sql(prompt: str, *, reasoning_effort: str = "none") -> str:
        calls.append(reasoning_effort)
        return (
            "SELECT project_name FROM dbo.vw_contracts "
            "WHERE ILIKE(department_name, '%韩爱华%')"
        )

    sql = await SceneQueryAgent(generate_sql, generate_sql=generate_sql).build_sql(
        snapshot, "韩爱华项目", dialect="postgresql"
    )
    assert calls == ["none"]
    assert "ILIKE(" not in sql
    assert "department_name ILIKE '%韩爱华%'" in sql


@pytest.mark.asyncio
async def test_scene_sql_agent_repair_sql_uses_medium_effort_and_includes_db_error():
    snapshot = _snapshot_with_sql_schema()
    seen: list[tuple[str, str]] = []

    async def generate_sql(prompt: str, *, reasoning_effort: str = "none") -> str:
        seen.append((reasoning_effort, prompt))
        return "SELECT project_name FROM dbo.vw_contracts WHERE department_name ILIKE '%韩爱华%'"

    repaired = await SceneQueryAgent(
        generate_sql, generate_sql=generate_sql
    ).repair_sql(
        snapshot,
        "韩爱华项目",
        failed_sql="SELECT project_name FROM dbo.vw_contracts WHERE BAD_FN(department_name)",
        error_message="UndefinedFunction: function bad_fn(character varying) does not exist",
        dialect="postgresql",
    )
    assert "department_name ILIKE" in repaired
    assert len(seen) == 1
    assert seen[0][0] == "medium"
    assert "Previous SQL Execution Failed" in seen[0][1]
    assert "UndefinedFunction" in seen[0][1]


@pytest.mark.asyncio
async def test_scene_sql_agent_parses_fenced_json_and_dialect_blocks():
    snapshot = _snapshot_with_sql_schema()
    responses = [
        '```json\n{"sql": "SELECT project_name FROM dbo.vw_contracts WHERE department_name ILIKE \'%潘峣%\' ORDER BY project_name DESC"}\n```',
        '```postgresql\nSELECT project_name FROM dbo.vw_contracts WHERE department_name ILIKE \'%谢晋%\';\n```',
        '以下是生成的查询语句：\n```json\n{"sql": "```sql\\nSELECT project_name FROM dbo.vw_contracts\\n```"}\n```',
    ]
    for raw in responses:
        async def _gen(_prompt: str, *, _raw: str = raw, reasoning_effort: str = "none") -> str:
            return _raw

        sql = await SceneQueryAgent(_gen, generate_sql=_gen).build_sql(
            snapshot, "查询项目", dialect="postgresql"
        )
        assert sql.startswith("SELECT project_name FROM dbo.vw_contracts")
@pytest.mark.asyncio
async def test_scene_selector_prompt_places_sorted_snapshots_before_question_without_reason():
    snap_b = build_test_snapshot("zebra_scene", "rev-1")
    snap_a = build_test_snapshot("alpha_scene", "rev-1")
    prompts: list[str] = []

    async def generate(prompt: str, *, reasoning_effort: str = "none") -> str:
        prompts.append(prompt)
        return '{"scene_ids":["alpha_scene"]}'

    agent = SceneQueryAgent(generate)
    await agent.select_scenes([snap_b, snap_a], "问题一", max_scenes=5)
    await agent.select_scenes([snap_a, snap_b], "问题二", max_scenes=5)

    assert len(prompts) == 2
    p0, p1 = prompts
    assert p0.index("## Available Scene Snapshots") < p0.index("## User Question")
    assert p0.index('"alpha_scene"') < p0.index('"zebra_scene"')
    assert '"reason"' not in p0
    prefix0 = p0.split("## User Question", 1)[0]
    prefix1 = p1.split("## User Question", 1)[0]
    assert prefix0 == prefix1


@pytest.mark.asyncio
async def test_scene_selector_disables_thinking_by_default_and_succeeds_in_one_call():
    snapshot = build_test_snapshot("contracts", "rev-1")
    efforts: list[str] = []

    async def generate(_prompt: str, *, reasoning_effort: str = "none") -> str:
        efforts.append(reasoning_effort)
        return '{"scene_ids":["contracts"]}'

    selected = await SceneQueryAgent(generate).select_scenes(
        [snapshot], "查询合同金额", max_scenes=3
    )

    assert selected == ["contracts"]
    assert efforts == ["none"]


@pytest.mark.asyncio
async def test_scene_selector_escalates_to_medium_when_first_attempt_empty():
    snapshot = build_test_snapshot("contracts", "rev-1")
    efforts: list[str] = []
    responses = iter(['{"scene_ids":[]}', '{"scene_ids":["contracts"]}'])

    async def generate(_prompt: str, *, reasoning_effort: str = "none") -> str:
        efforts.append(reasoning_effort)
        return next(responses)

    selected = await SceneQueryAgent(generate).select_scenes(
        [snapshot], "模糊跨场景问题", max_scenes=3
    )

    assert selected == ["contracts"]
    assert efforts == ["none", "medium"]


@pytest.mark.asyncio
async def test_scene_selector_escalates_to_medium_when_first_attempt_invalid_json():
    snapshot = build_test_snapshot("contracts", "rev-1")
    efforts: list[str] = []
    responses = iter(["not valid json", '{"scene_ids":["contracts"]}'])

    async def generate(_prompt: str, *, reasoning_effort: str = "none") -> str:
        efforts.append(reasoning_effort)
        return next(responses)

    selected = await SceneQueryAgent(generate).select_scenes(
        [snapshot], "查询合同金额", max_scenes=3
    )

    assert selected == ["contracts"]
    assert efforts == ["none", "medium"]


@pytest.mark.asyncio
async def test_scene_selector_returns_empty_when_both_attempts_empty():
    snapshot = build_test_snapshot("contracts", "rev-1")
    efforts: list[str] = []

    async def generate(_prompt: str, *, reasoning_effort: str = "none") -> str:
        efforts.append(reasoning_effort)
        return '{"scene_ids":[]}'

    selected = await SceneQueryAgent(generate).select_scenes(
        [snapshot], "今天天气怎么样", max_scenes=3
    )

    assert selected == []
    assert efforts == ["none", "medium"]


@pytest.mark.asyncio
async def test_scene_selector_does_not_escalate_on_provider_error():
    snapshot = build_test_snapshot("contracts", "rev-1")
    efforts: list[str] = []

    async def generate(_prompt: str, *, reasoning_effort: str = "none") -> str:
        efforts.append(reasoning_effort)
        raise RuntimeError("upstream timeout")

    with pytest.raises(SceneQueryAgentError) as exc_info:
        await SceneQueryAgent(generate).select_scenes(
            [snapshot], "查询合同金额", max_scenes=3
        )

    assert exc_info.value.code == "SCENE_ROUTER_UNAVAILABLE"
    assert efforts == ["none"]
