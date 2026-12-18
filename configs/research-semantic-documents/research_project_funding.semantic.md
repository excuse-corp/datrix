# 项目与经费场景业务语义说明

- **绑定视图**：`reporting.vw_research_project_funding`（数据源：`dataman_data`）
- **底层来源**：`sync.kyxt_kyxm_znws`（科研项目主表）左连接按 `XMID` 汇总后的 `sync.kypt_xmjf_znws`（项目经费到账表），关联键为 `XMID = XH`
- **建议领域标识（`domain_id`）**：`research`
- **主业务对象**：科研项目（及其项目级汇总经费到账摘要）

---

## 1. 业务范围与数据粒度

- **数据粒度**：每行严格代表 **1 个科研项目**。经费到账表的一项目多笔流水已在视图层按项目预先聚合为项目级汇总指标，不展开单笔到账流水。
- **主键与去重规则**：
  - 统计科研项目数必须以 `project_id`（`COUNT(DISTINCT project_id)` 或 `COUNT(*)`）为准。
  - `project_no`（项目业务编号）可能存在空值或非唯一情况，**不得用 `project_no` 去重统计项目总数**。
  - 统计涉及的项目负责人人数按 `COUNT(DISTINCT project_leader_employee_no)`（排除空值）。
- **时间维度与口径说明**：
  - **立项时间 `project_approved_at`**：主分析时间依据，用于按立项周期统计项目规模与结构；无法解析为有效日期的源记录该字段为 `NULL`，做时间序列分析时须显式排除 `project_approved_at IS NULL` 的记录，并过滤超出统计截止日的超前日期记录。
  - **到账时间摘要 `first_receipt_at` / `last_receipt_at`**：仅标识项目最早和最近一次到账时间，仅在有到账记录的项目中非空。
- **空值与数据质量口径提醒**：
  - `affiliated_research_institution_flag` 为空表示源数据未填报，不得等同于“未挂靠”。
  - 横向项目通常不设置 `project_level` 与 `research_project_recognition_level`；按项目级别筛选会天然过滤掉未设级别的横向项目。
  - 金额字段（`amount_received`、`amount_retained_at_school`、`amount_transferred_out`）为空表示源数据无到账记录或未提供，**不得自动补 0 参与均值计算**；须注意核查极端大值、负值及 `amount_received` 与 `amount_retained_at_school + amount_transferred_out` 的勾稽差异。

---

## 2. 业务对象与核心字段语义

### 2.1 核心业务实体与绑定字段

| 业务实体 | 同义称呼（aliases） | 核心绑定字段（bound_fields） | 说明 |
|---|---|---|---|
| 科研项目 | 项目、课题、科研课题、立项项目 | `project_id`, `project_no`, `project_name`, `project_source_and_type`, `project_approved_at`, `project_level`, `project_level_code`, `research_project_recognition_level`, `research_recognition_level_code` | 本场景主对象，一行一项目。 |
| 项目负责人 | 课题负责人、主持人、项目主持人 | `project_leader_employee_no`, `project_leader_name` | 项目责任人，职工号可用于跨场景人员关联线索。 |
| 项目经费到账摘要 | 到账经费、项目经费、留校经费、立项经费 | `project_approved_funding_amount_text`, `project_funding_status_amount`, `receipt_record_count`, `amount_received`, `amount_retained_at_school`, `amount_transferred_out`, `first_receipt_at`, `last_receipt_at`, `receipt_types` | 包含项目立项口径经费与累计到账汇总口径经费，含义严格区分。 |
| 挂靠科研机构 | 科研机构、挂靠平台、研究机构 | `affiliated_research_institution_flag`, `affiliated_research_institution_name` | 标识项目是否挂靠校内科研平台及具体机构名称。 |

### 2.2 关键字段语义、枚举与消歧规则

- **`project_source_and_type`（项目来源及类型）**：`char(12)` 定长字符串，**比较和分组前必须执行 `btrim(project_source_and_type)` 去除尾部空格**。标准业务分类为：`横向项目`、`纵向项目`、`校级项目`。
- **`project_level`（项目级别）**：常见取值为 `国家级`、`省部级`、`市厅级`、`校级`、`一般项目`；横向项目通常为空。
- **`research_project_recognition_level`（科研项目认定级别）**：细粒度等级，常见取值为 `国家级一类`、`国家级二类`、`国家级三类`、`省部级一类`、`省部级二类`、`省部级三类`、`市厅级`、`一般项目`、`校级`（主要覆盖纵向项目）。
- **`affiliated_research_institution_flag`（是否挂靠科研机构）**：取值为编码字符串 `'1'`（是）、`'0'`（否）或 `NULL`（未填报），**不要用 `'是'`/`'否'` 过滤**。
- **`receipt_types`（到账类型汇总）**：英文代码去重逗号拼接，常见值为 `mixed`、`direct`、`indirect` 及其组合，无到账时为空。
- **四类经费字段严格消歧（严禁混用）**：
  1. `project_approved_funding_amount_text`：项目主表 `LXJF`（**立项经费**），源字段为文本型，数值聚合前必须先通过正则 `btrim(project_approved_funding_amount_text) ~ '^-?\d+(\.\d+)?$'` 校验后再转为 `numeric`。
  2. `amount_received`：到账表 `DZJF` 按项目汇总（**累计到账金额**），无到账记录时为 `NULL`。
  3. `amount_retained_at_school`：到账表 `LXJF` 按项目汇总（**累计留校经费**），与项目表 `LXJF`（立项经费）源列名相同但语义完全不同，绝对不可混用。
  4. `amount_transferred_out`：到账表 `WBJF` 按项目汇总（**累计外拨经费**）；`project_funding_status_amount` 为项目表 `JFQK` 原始经费情况字段，仅在明确查询源表“经费情况”时使用。
  - **金额单位口径**：视图保留源系统原始金额数值（源口径惯例为万元），未在视图层做单位换算，查询结果不得擅自乘除换算。

---

## 3. 核心基础指标与派生指标口径

### 3.1 指标定义总表

| 指标语义键（`semantic_key`） | 业务名称 | 计算口径与公式 | 聚合方式 | 统计粒度 | 时间依据 | 单位 | 可比性条件 |
|---|---|---|---|---|---|---|---|
| `research.project_count` | 科研项目立项数 | `COUNT(DISTINCT project_id)` | `count_distinct` | 项目级 | `project_approved_at`（过滤非空） | 项 | 跨期对比须统一时间窗口长度与项目来源类型口径；排除 `project_approved_at IS NULL` 记录。 |
| `research.project_leader_count` | 活跃项目负责人数 | `COUNT(DISTINCT project_leader_employee_no)`（过滤非空） | `count_distinct` | 人员级 | `project_approved_at` | 人 | 同一负责人在不同周期立项会被分别计入各期活跃人数，跨期不可直接相加。 |
| `research.project_approved_funding_total` | 累计立项经费 | `SUM(CASE WHEN btrim(project_approved_funding_amount_text) ~ '^-?\d+(\.\d+)?$' THEN btrim(project_approved_funding_amount_text)::numeric END)` | `sum` | 项目级 | `project_approved_at` | 源口径金额 | 仅累加符合数字格式且非空的记录；警惕极端大值对总额的影响。 |
| `research.project_received_funding_total` | 项目累计到账经费 | `SUM(amount_received)` | `sum` | 项目级（立项归属口径） | `project_approved_at`（立项归属期）或 `first_receipt_at`（首笔到账期，须显式声明） | 源口径金额 | **本指标按立项时间分组表示“该批立项项目至今累计到账”，并非该期间实际财务入账流水**；新立项项目因拨款滞后天然偏低。 |
| `research.project_retained_funding_total` | 项目累计留校经费 | `SUM(amount_retained_at_school)` | `sum` | 项目级 | 同 `project_received_funding_total` | 源口径金额 | 与立项经费严格区分；无到账记录保留 NULL，不补 0。 |
| `research.project_receipt_record_total` | 经费到账笔数 | `SUM(receipt_record_count)` | `sum` | 项目汇总级 | `project_approved_at` 或 `last_receipt_at` | 笔 | `receipt_record_count = 0` 表示无到账记录。 |
| `research.project_with_receipt_count` | 有到账项目数 | `COUNT(*) FILTER (WHERE receipt_record_count > 0)` | `count` | 项目级 | `project_approved_at` | 项 | 仅统计至少有 1 笔到账记录的项目。 |
| `research.project_receipt_coverage_rate` | 项目到账覆盖率 | `COUNT(*) FILTER (WHERE receipt_record_count > 0)::numeric / NULLIF(COUNT(*), 0)` | `ratio` | 项目级 | `project_approved_at` | 比例（%） | 新立项项目存在拨款滞后期；横向/纵向/校级差异显著，跨期对比宜分项目类型进行。 |
| `research.project_avg_received_funding` | 项均到账经费 | `SUM(amount_received) / NULLIF(COUNT(*) FILTER (WHERE amount_received IS NOT NULL), 0)` | `avg` | 项目级（有到账项目） | `project_approved_at` | 源口径金额/项 | 分母默认为有到账金额的项目数；若按全量立项项目计算均值须显式声明分母口径。 |
| `research.project_funding_arrival_rate` | 立项经费到账率 | `SUM(amount_received) / NULLIF(SUM(approved_amt) FILTER (WHERE approved_amt > 0), 0)`（限定同一有效立项经费 > 0 的项目集合） | `ratio` | 项目级 | `project_approved_at` | 比例（%） | 因分批拨款、追加经费或超额到账，该比率可能高于 100%，不直接等同于财务预算执行率。 |
| `research.project_school_retention_rate` | 经费留校率 | `SUM(amount_retained_at_school) / NULLIF(SUM(amount_received), 0)` | `ratio` | 项目级 | `project_approved_at` | 比例（%） | 仅在 `amount_received > 0` 范围内计算；若留校+外拨与到账总额存在差异须提示核查源表。 |
| `research.project_high_level_share` | 高级别纵向项目占比 | `COUNT(*) FILTER (WHERE project_level IN ('国家级', '省部级'))::numeric / NULLIF(COUNT(*) FILTER (WHERE btrim(project_source_and_type) = '纵向项目'), 0)` | `ratio` | 项目级 | `project_approved_at` | 比例（%） | 默认以纵向项目为分母，避免横向项目无级别字段造成稀释；若以全量项目为分母须显式声明。 |
| `research.project_institution_affiliated_rate` | 科研机构挂靠率（已标注口径） | `COUNT(*) FILTER (WHERE affiliated_research_institution_flag = '1')::numeric / NULLIF(COUNT(*) FILTER (WHERE affiliated_research_institution_flag IN ('0', '1')), 0)` | `ratio` | 项目级 | `project_approved_at` | 比例（%） | 须区分「已标注口径」与「全量确认挂靠占比（分母为全量项目）」并同步披露 `affiliated_research_institution_flag` 非空覆盖率。 |

### 3.2 指标分析含义、常见解读、异常情况与推荐维度

- **`research.project_count`（科研项目立项数）**
  - **分析含义**：衡量学校、机构或科研人员在特定时期的科研立项规模与活跃度。
  - **常见解读**：纵向项目体现学术攻关与国家级/省部级竞争能力，横向项目体现产学研合作与外部资源获取能力，校级项目体现校内培育规模。
  - **异常情况**：受高校申报立项节律影响，不同季度间存在明显季节性波动；若最新周期骤降，优先核查当期是否未完结以及是否存在 `project_approved_at IS NULL` 的未补录日期记录。
  - **推荐分析维度**：`project_source_and_type`、`project_level`、`research_project_recognition_level`、`affiliated_research_institution_name`、`project_approved_at`（年/季/月）、`project_leader_name`。
- **`research.project_received_funding_total`（项目累计到账经费）与 `research.project_avg_received_funding`（项均到账经费）**
  - **分析含义**：衡量立项项目的实际经费落地体量与单体项目经费体量。
  - **常见解读**：项均到账经费提升通常代表大额重点项目比重增加。
  - **异常情况**：新立项项目因财务拨款周期滞后，累计到账金额天然低于早期项目；单笔大额项目会显著拉高算术均值，建议配合中位数（`percentile_cont(0.5)`）联合研判。
  - **推荐分析维度**：`project_source_and_type`、`project_level`、`receipt_types`、`affiliated_research_institution_name`、`project_approved_at`（年/季）。
- **`research.project_receipt_coverage_rate`（到账覆盖率）与 `research.project_funding_arrival_rate`（立项经费到账率）**
  - **分析含义**：评估立项项目经费实际拨付到位进度。
  - **常见解读**：横向、纵向、校级三类项目的经费拨付机制差异显著，分组观察更能发现真实进度变化。
  - **异常情况**：到账率超过 100% 常见于追加经费或立项经费填报偏小；某期覆盖率骤降优先排查新立项尚未拨款或校级项目占比上升。
  - **推荐分析维度**：`project_source_and_type`、`project_level`、`project_approved_at`（立项年份）。

---

## 4. 对比类指标与算法规范

本场景围绕立项时间 `project_approved_at` 与结构维度，制定以下 6 类标准对比指标与算法：

| 对比指标语义键 | 业务名称 | 计算公式 | 适用时间粒度与口径说明 |
|---|---|---|---|
| `research.project_count_mom_rate` | 立项数环比增长率（MoM / QoQ） | `(本期立项数 - 上一相邻期立项数)::numeric / NULLIF(上一相邻期立项数, 0)` | 适用于按月（`month`）或按季（`quarter`）连续趋势；必须先用 `WITH RECURSIVE` CTE 生成连续时间网格补 0，再用 `LAG(..., 1)` 取上一期，防止无数据月份跳期错位，并同步输出环比增量 `本期 - 上期`。 |
| `research.project_count_yoy_rate` | 立项数同比增长率（YoY） | `(本期立项数 - 去年同期立项数)::numeric / NULLIF(去年同期立项数, 0)` | 适用于年度对比（当年 vs 上年）或同月/同季对比（`LAG(..., 12)` 月 / `LAG(..., 4)` 季），消除高校申报立项的季节性波动。 |
| `research.project_count_ytd_yoy_rate` | 年初至今立项数累计同比（YTD YoY） | `(本年1月1日至截止日立项数 - 上年同期1月1日至同月同日立项数)::numeric / NULLIF(上年同期立项数, 0)` | **当统计包含最新未完结年份时，必须优先使用 YTD 同比**，以最新有效日期或指定截止日对齐两年的月日窗口，避免整年对比产生假性下跌。 |
| `research.project_funding_mom_yoy_rate` | 立项归属经费环比 / 同比增长率 | `(本期立项项目立项经费或累计到账 - 对比期金额) / NULLIF(对比期金额, 0)` | 优先对比**立项经费**的环比/同比；若对比**累计到账经费（`amount_received`）**，必须显式注明“按立项日期归属口径，且受近期拨款滞后影响”。 |
| `research.project_type_share_change_pp` | 项目类型结构占比变化（百分点 pp） | `(本期某类型占比 - 对比期该类型占比) * 100` | 用于对比横向、纵向、校级或国家级/省部级项目的结构演变；变化单位为 **百分点（pp）**，不可与增长率（%）混淆。 |
| `research.project_top_concentration_ratio` | 头部负责人 / 挂靠机构集中度（TopN 占比） | `SUM(TopN 对象项目数或经费) / NULLIF(全量项目数或经费, 0)` | 用于评估科研立项或经费向头部学者（Top10/Top20）或重点科研机构的集中程度，支持跨年对比集中度变化（pp）。 |

### 标准 PostgreSQL 对比查询算法范式（动态窗口）

**范式 A：近 4 年科研立项数与立项经费——季度环比（QoQ）与同期同比（YoY）**

```sql
WITH RECURSIVE bounds AS (
  SELECT
    (date_trunc('quarter', LEAST(MAX(project_approved_at), CURRENT_DATE)) - INTERVAL '3 years')::date AS min_qtr,
    date_trunc('quarter', LEAST(MAX(project_approved_at), CURRENT_DATE))::date AS max_qtr
  FROM reporting.vw_research_project_funding
  WHERE project_approved_at IS NOT NULL
    AND project_approved_at <= CURRENT_DATE
),
calendar AS (
  SELECT min_qtr AS qtr_start, max_qtr FROM bounds
  UNION ALL
  SELECT (qtr_start + INTERVAL '3 months')::date, max_qtr
  FROM calendar
  WHERE (qtr_start + INTERVAL '3 months')::date <= max_qtr
),
agg AS (
  SELECT
    date_trunc('quarter', p.project_approved_at)::date AS qtr_start,
    COUNT(DISTINCT p.project_id) AS project_count,
    SUM(
      CASE
        WHEN btrim(p.project_approved_funding_amount_text) ~ '^-?\d+(\.\d+)?$'
        THEN btrim(p.project_approved_funding_amount_text)::numeric
      END
    ) AS approved_funding_total,
    SUM(p.amount_received) AS received_funding_total
  FROM reporting.vw_research_project_funding p
  CROSS JOIN bounds b
  WHERE p.project_approved_at >= b.min_qtr
    AND p.project_approved_at <= CURRENT_DATE
  GROUP BY 1
),
series AS (
  SELECT
    c.qtr_start,
    to_char(c.qtr_start, 'YYYY-"Q"Q') AS quarter_label,
    COALESCE(a.project_count, 0) AS project_count,
    a.approved_funding_total,
    a.received_funding_total
  FROM calendar c
  LEFT JOIN agg a ON a.qtr_start = c.qtr_start
)
SELECT
  quarter_label,
  project_count,
  LAG(project_count, 1) OVER (ORDER BY qtr_start) AS prev_qtr_project_count,
  project_count - LAG(project_count, 1) OVER (ORDER BY qtr_start) AS qoq_diff,
  ROUND(
    (project_count - LAG(project_count, 1) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(project_count, 1) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS qoq_growth_pct,
  LAG(project_count, 4) OVER (ORDER BY qtr_start) AS yoy_project_count,
  ROUND(
    (project_count - LAG(project_count, 4) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(project_count, 4) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS yoy_growth_pct,
  approved_funding_total,
  ROUND(
    (approved_funding_total - LAG(approved_funding_total, 1) OVER (ORDER BY qtr_start))
    / NULLIF(LAG(approved_funding_total, 1) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS approved_funding_qoq_pct,
  received_funding_total
FROM series
ORDER BY qtr_start;
```

**范式 B：近 5 年按项目来源类型（横向/纵向/校级）的年度结构占比与百分点（pp）同比变化**

```sql
WITH cutoff AS (
  SELECT EXTRACT(YEAR FROM LEAST(MAX(project_approved_at), CURRENT_DATE))::int AS max_yr
  FROM reporting.vw_research_project_funding
  WHERE project_approved_at IS NOT NULL
    AND project_approved_at <= CURRENT_DATE
),
yearly AS (
  SELECT
    EXTRACT(YEAR FROM p.project_approved_at)::int AS approved_year,
    btrim(p.project_source_and_type) AS project_source_type,
    COUNT(DISTINCT p.project_id) AS project_count,
    SUM(p.amount_received) AS received_funding_total
  FROM reporting.vw_research_project_funding p
  CROSS JOIN cutoff c
  WHERE p.project_approved_at IS NOT NULL
    AND p.project_approved_at <= CURRENT_DATE
    AND EXTRACT(YEAR FROM p.project_approved_at)::int >= c.max_yr - 4
  GROUP BY 1, 2
),
with_share AS (
  SELECT
    approved_year,
    project_source_type,
    project_count,
    received_funding_total,
    project_count::numeric / NULLIF(SUM(project_count) OVER (PARTITION BY approved_year), 0) AS count_share
  FROM yearly
)
SELECT
  approved_year,
  project_source_type,
  project_count,
  ROUND(count_share * 100, 2) AS count_share_pct,
  ROUND(
    (count_share - LAG(count_share, 1) OVER (PARTITION BY project_source_type ORDER BY approved_year)) * 100,
    2
  ) AS share_yoy_change_pp,
  ROUND(
    (project_count - LAG(project_count, 1) OVER (PARTITION BY project_source_type ORDER BY approved_year))::numeric
    / NULLIF(LAG(project_count, 1) OVER (PARTITION BY project_source_type ORDER BY approved_year), 0) * 100,
    2
  ) AS count_yoy_growth_pct,
  received_funding_total
FROM with_share
ORDER BY approved_year, project_source_type;
```

---

## 5. 结果分析与口径护栏规则

### 5.1 计算卫生（`calculation_hygiene`）
- 比较 `project_source_and_type` 时必须执行 `btrim(project_source_and_type)`，避免 `char(12)` 尾部空格导致等值过滤漏数。
- 解析 `project_approved_funding_amount_text` 前必须使用正则 `btrim(...) ~ '^-?\d+(\.\d+)?$'` 保护，防止非数字文本触发类型转换报错。
- 所有比率、同比、环比计算必须使用 `NULLIF(分母, 0)` 防止除零；缺失金额保留 `NULL`，绝不将 `NULL` 替换为 `0` 参与平均值计算。
- 计算连续月度/季度环比必须使用 `WITH RECURSIVE` CTE 构造连续时间序列网格补 0（勿使用 `generate_series()` 表函数，避免触发只读视图 AST 校验拦截），避免空窗期导致 `LAG()` 跨越多个周期。

### 5.2 口径护栏（`caliber_guardrail`）
- **立项经费 vs 留校经费**：`project_approved_funding_amount_text`（源表立项经费）与 `amount_retained_at_school`（到账表留校经费）含义完全不同，严禁混为一谈。
- **项目级累计到账 vs 期间到账流水**：按 `project_approved_at` 统计 `SUM(amount_received)` 反映的是“某期立项项目的累计到账总额”，**不能解读为“该期间财务实际入账总额”**。
- **横向项目无级别**：筛选 `project_level IS NOT NULL` 会自动排除无级别字段的横向项目；统计全校项目级别分布时须说明横向项目未设项目级别。
- **挂靠机构空值**：`affiliated_research_institution_flag` 为 `NULL` 表示未填报，不可合并为“未挂靠”。

### 5.3 异常核查（`anomaly_check`）
- **未完结周期与超前日期**：当最新年度或季度同比/环比出现大幅下滑时，先核查当期是否为未完结周期（建议改用 YTD 同比），并检查是否包含晚于 `CURRENT_DATE` 的未来立项日期。
- **拨款滞后效应**：近期新立项项目的到账覆盖率和累计到账经费天然偏低，属于拨款周期正常滞后，不能直接判定为经费异常下降。
- **极值与勾稽异常**：若项均经费显著高于中位数，核查大额项目或 `project_funding_status_amount` 异常值（负值/异常高值）；若 `amount_received` 与 `amount_retained_at_school + amount_transferred_out` 不等，提示源表存在勾稽差额记录。

### 5.4 跨场景边界（`cross_scene_boundary`）
- 本场景不包含项目所属二级学院/院系字段、项目成员列表、结题验收状态或单笔到账流水日期明细；不得根据负责人姓名或机构名称强行推断学院归属。

---

## 6. 跨场景分析线索（候选契约）

| 关联目标场景 | 候选映射字段（本场景 -> 目标场景） | 业务映射依据 | 时间与粒度对齐条件 | 允许分析 | 禁止推断 |
|---|---|---|---|---|---|
| 科研机构（`vw_research_institutions`） | `affiliated_research_institution_name` -> `institution_name` | 非空挂靠科研机构名称与科研机构表机构名称口径一致。 | 科研机构表可能存在同名多级别/多单位记录，跨场景汇总前必须先按 `institution_name` 去重或明确机构级别，不可直接无去重 JOIN，并须披露挂靠标志非空覆盖率。 | 在已填报挂靠信息的子集范围内分析各科研机构承担的项目数与经费规模。 | 不得将未填报挂靠标志的项目推定为“非机构项目”。 |
| 论文 / 著作 / 获奖 / 社会服务 | `project_leader_employee_no` -> `employee_no` | 教职工号为跨科研场景人员唯一识别线索。 | 项目粒度为负责人维度，论文/著作为多作者参与维度，跨场景仅支持按“教职工号 + 统一时间窗口”分别聚合后做人才综合产出对比。 | 分析项目负责人的论文、著作、获奖等综合科研产出。 | 不得声称某篇论文或某项获奖是由某个具体科研项目直接资助产出（缺少项目-成果资助绑定键）。 |

---

## 7. 查询能力与业务边界

- **适合回答**：各年度/季度/月度立项趋势及同比、环比、YTD 同比；横向/纵向/校级及国家级/省部级项目结构分布与占比变化（pp）；项目累计到账经费、留校经费、项均到账、到账覆盖率与到账率；项目负责人与挂靠科研机构立项排行及集中度。
- **不能回答**：按实际财务入账日期统计的年度/月度到账流水（视图已按项目聚合，无单笔到账日期明细）；项目成员（非负责人）清单；项目结题/在研/延期状态；项目预算明细科目、经费支出余额与报销凭证；项目直接归属的二级学院维度。
