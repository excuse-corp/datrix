# 科研社会服务场景业务语义说明

- **绑定视图**：`reporting.vw_research_social_service`（数据源：`dataman_data`）
- **底层来源**：`sync.kyxt_zkyshfw_znws`（科研智库与社会服务成果同步表）
- **建议领域标识（`domain_id`）**：`research`
- **主业务对象**：科研社会服务 / 智库咨询成果提交记录

---

## 1. 业务范围与数据粒度

- **数据粒度**：每行代表 **1 条社会服务成果提交记录**（唯一标识 `service_record_id`）。
- **主键与重复标题规则**：
  - 统计“**社会服务成果提交条数 / 记录数**”必须以 `COUNT(DISTINCT service_record_id)`（或 `COUNT(*)`）为准。
  - 同一成果名称（`achievement_title`）可能存在多位合作作者分别报送或跨日期多次提交的情况；若业务询问“去重成果标题数”，可用 `COUNT(DISTINCT btrim(achievement_title))` 并注明同名不同期成果可能被合并。
- **时间维度与系统启用断点提醒**：
  - 提交时间 `submitted_at`（`timestamp`）为本场景主时间依据。
  - 若业务系统存在历史未全面线上化、后期集中启用或补录阶段，长周期同比可能出现数倍跳涨；**做同比/环比分析时须先核查各期记录量基线，优先在系统常态化填报期内开展月度环比、季度环比与年度同比**，并对未完结最新年度采用 YTD 同期同比。
- **空值与高缺失风险字段提醒**：
  - `achievement_category`（成果类型）、`college_recognition_level`（学院认定级别）、`discipline_category`（学科门类）在源同步数据中存在全量或大面积缺失风险，**使用前必须先核查非空记录数，禁止在未确认覆盖率前将其作为默认分组或筛选条件**。
  - `adopted_flag`（是否被采纳）存在高比例空值，**空值表示源数据未提供或待确认，绝不可视作“未采纳”**；`adopted_by`（采纳对象）同样存在高空值风险。
  - `employee_no`、`submitting_unit`、`school_signature`、`recognition_level` 均允许为空，按这些维度统计占比或排名时须同步披露非空覆盖率。
  - `affiliated_unit`（所属单位）与 `first_level_discipline`（一级学科）为本场景最核心的组织与学科分析维度。

---

## 2. 业务对象与核心字段语义

### 2.1 核心业务实体与绑定字段

| 业务实体 | 同义称呼（aliases） | 核心绑定字段（bound_fields） | 说明 |
|---|---|---|---|
| 社会服务成果 | 智库成果、资政报告、咨询报告、社会服务记录 | `service_record_id`, `achievement_title`, `submitted_at`, `recognition_level`, `school_signature`, `word_count_text`, `project_source` | 本场景主对象，一行一条提交记录。 |
| 采纳与批示状态 | 采纳情况、批示采纳、采纳单位 | `adopted_flag`, `adopted_by` | 记录成果是否获政企采纳及采纳对象（须严格区分空值与未采纳）。 |
| 提交人与作者 | 第一作者、署名教师、提交教师 | `first_author_name`, `employee_no`, `author_order` | 记录第一作者姓名、教职工号及署名顺序（职工号存在缺失可能）。 |
| 所属与提交单位 | 归属学院、二级学院、报送单位 | `affiliated_unit`, `submitting_unit` | 严格区分作者所属学院（`affiliated_unit`）与成果报送/提交单位（`submitting_unit`）。 |
| 学科维度 | 一级学科 | `first_level_discipline` | 跨学科智库产出分析的核心维度（`discipline_category` 存在空值风险）。 |

### 2.2 关键字段语义、枚举与消歧规则

- **`adopted_flag`（是否被采纳）**：编码字符串，取值为 `'1'`（已采纳）、`'0'`（未采纳）或 `NULL`（未提供/待确认）。**严禁使用 `'是'`/`'否'` 过滤，且严禁将 `NULL` 当作 `'0'` 计算采纳率**。
- **`recognition_level`（认定级别）**：常见非空枚举为 `A+`、`A`、`A-`、`B`、`C`、`0.5C`、`其他`。
  - **高水平智库成果（A 类）口径**：`recognition_level IN ('A+', 'A', 'A-')`；**A/B 类核心认定口径**：`recognition_level IN ('A+', 'A', 'A-', 'B')`。
- **`school_signature`（学校署名）**：常见取值为 `第一单位`、`非第一单位` 或 `NULL`。
- **`author_order`（署名顺序）**：字符串型数字编码（如 `'1'`、`'2'`、`'3'`），筛选第一署名使用 `btrim(author_order) = '1'`。
- **`word_count_text`（总字数原值）**：文本型数字字段，解析前须经正则校验 `btrim(word_count_text) ~ '^\d+(\.\d+)?$'`；源数据中存在大量 `0` 值（未填报）及疑似“万字/字”单位混杂极值，分析时须排除 `0` 值并优先采用中位数及异常值核查。
- **`project_source`（项目来源）**：自由文本描述，**不是科研项目 ID，绝对不可用于直接关联项目与经费视图**。

---

## 3. 核心基础指标与派生指标口径

### 3.1 指标定义总表

| 指标语义键（`semantic_key`） | 业务名称 | 计算口径与公式 | 聚合方式 | 统计粒度 | 时间依据 | 单位 | 可比性条件 |
|---|---|---|---|---|---|---|---|
| `research.social_service_count` | 社会服务成果提交数 | `COUNT(DISTINCT service_record_id)` | `count_distinct` | 提交记录级 | `submitted_at` | 条 | 跨期同比须核查是否存在系统启用/补录断点；未完结最新年度改用 YTD 同比。 |
| `research.social_service_distinct_title_count` | 去重成果标题数 | `COUNT(DISTINCT btrim(achievement_title))` | `count_distinct` | 成果名称级 | `submitted_at` | 项 | 辅助评估多位作者重复报送或分批提交对提交条数的放大程度。 |
| `research.social_service_adopted_count` | 已确认采纳成果数 | `COUNT(DISTINCT service_record_id) FILTER (WHERE adopted_flag = '1')` | `count_distinct` | 提交记录级 | `submitted_at` | 条 | 仅统计 `adopted_flag = '1'` 的已确认采纳记录。 |
| `research.social_service_adoption_rate_labeled` | 成果采纳率（已标注口径） | `COUNT(*) FILTER (WHERE adopted_flag = '1')::numeric / NULLIF(COUNT(*) FILTER (WHERE adopted_flag IN ('0', '1')), 0)` | `ratio` | 提交记录级 | `submitted_at` | 比例（%） | **双口径主指标之一**：仅在明确填报采纳状态的样本中计算，汇报时**必须同步披露 `adopted_flag` 填报覆盖率**。 |
| `research.social_service_confirmed_adoption_share` | 全量确认采纳占比（保守口径） | `COUNT(*) FILTER (WHERE adopted_flag = '1')::numeric / NULLIF(COUNT(*), 0)` | `ratio` | 提交记录级 | `submitted_at` | 比例（%） | **双口径主指标之二**：分母包含未填报记录，代表“已确认被采纳的比例下限”，**绝不可简称为“采纳率”或将剩余比例解读为未采纳**。 |
| `research.social_service_a_class_count` | A 类高水平社会服务成果数 | `COUNT(DISTINCT service_record_id) FILTER (WHERE recognition_level IN ('A+', 'A', 'A-'))` | `count_distinct` | 提交记录级 | `submitted_at` | 条 | 衡量高等级批示/高认定智库成果规模。 |
| `research.social_service_a_class_share_labeled` | A 类成果占比（已认定口径） | `COUNT(*) FILTER (WHERE recognition_level IN ('A+', 'A', 'A-'))::numeric / NULLIF(COUNT(*) FILTER (WHERE recognition_level IS NOT NULL), 0)` | `ratio` | 提交记录级 | `submitted_at` | 比例（%） | 排除未填 `recognition_level` 的记录，汇报时同步披露认定覆盖率。 |
| `research.social_service_first_unit_rate` | 第一单位署名率（已标注口径） | `COUNT(*) FILTER (WHERE school_signature = '第一单位')::numeric / NULLIF(COUNT(*) FILTER (WHERE school_signature IS NOT NULL), 0)` | `ratio` | 提交记录级 | `submitted_at` | 比例（%） | 排除署名缺失记录并同步披露覆盖率。 |
| `research.social_service_first_author_rate` | 第一作者提交占比 | `COUNT(*) FILTER (WHERE btrim(author_order) = '1')::numeric / NULLIF(COUNT(*) FILTER (WHERE author_order IS NOT NULL), 0)` | `ratio` | 提交记录级 | `submitted_at` | 比例（%） | 衡量第一作者牵头报送比例。 |
| `research.social_service_active_author_count` | 可识别活跃贡献教师数 | `COUNT(DISTINCT employee_no)`（过滤 `employee_no IS NOT NULL`） | `count_distinct` | 人员级 | `submitted_at` | 人 | 须同步披露同期 `employee_no` 缺失率。 |
| `research.social_service_discipline_coverage` | 覆盖一级学科数 | `COUNT(DISTINCT first_level_discipline)`（过滤非空） | `count_distinct` | 学科级 | `submitted_at` | 个 | 评估智库与社会服务的学科覆盖广度。 |

### 3.2 指标分析含义、常见解读、异常情况与推荐维度

- **`research.social_service_count`（社会服务提交数）与 `research.social_service_a_class_count`（A 类高水平成果数）**
  - **分析含义**：衡量学校智库建言献策与社会服务的整体供给规模及高层次决策影响力。
  - **常见解读**：结合提交量与 A 类成果占比变化，可判断社会服务是“规模扩张”还是“质效齐升”。
  - **异常情况**：须排查早期系统未全面线上化导致的基数断点，以及最新季度因批示审核、报送录入滞后引起的阶段性偏低。
  - **推荐分析维度**：`submitted_at`（月/季/年）、`affiliated_unit`、`first_level_discipline`、`recognition_level`、`adopted_flag`、`submitting_unit`。
- **`research.social_service_adoption_rate_labeled`（已标注采纳率）与 `research.social_service_confirmed_adoption_share`（全量确认采纳占比）**
  - **分析含义**：评估资政报告被政企部门实质采纳的转化成效。
  - **常见解读**：若存在仅录入已获采纳成果或延迟回填未采纳状态的情况，已标注样本可能存在选择性填报偏差，须双口径并列展示。
  - **异常情况**：某期采纳占比剧烈变化时，首要核查同期 `adopted_flag IS NOT NULL` 的状态回填覆盖率是否同步突变。
  - **推荐分析维度**：`submitted_at`（季/年）、`affiliated_unit`、`first_level_discipline`、`recognition_level`。

---

## 4. 对比类指标与算法规范

本场景围绕提交时间 `submitted_at`、采纳双口径与组织/学科结构，制定以下 6 类对比指标与标准算法：

| 对比指标语义键 | 业务名称 | 计算公式 | 适用时间粒度与口径说明 |
|---|---|---|---|
| `research.social_service_count_mom_rate` | 成果提交数月度 / 季度环比（MoM / QoQ） | `(本期提交数 - 上一相邻期提交数)::numeric / NULLIF(上一相邻期提交数, 0)` | 使用 `WITH RECURSIVE` 构造连续月度或季度日历网格补 0，通过 `LAG(..., 1)` 计算环比增速与环比增量，建议限定在系统常态化填报期内比较。 |
| `research.social_service_count_yoy_rate` | 成果提交数同比增长率（YoY） | `(本期提交数 - 去年同期提交数)::numeric / NULLIF(去年同期提交数, 0)` | 适用于完整年度对比及同季/同月对比（`LAG(..., 4)` / `LAG(..., 12)`）。 |
| `research.social_service_count_ytd_yoy_rate` | 年初至今提交数累计同比（YTD YoY） | `(本年1月1日至截止日提交数 - 上年同期1月1日至同月同日提交数)::numeric / NULLIF(上年同期提交数, 0)` | 评估最新未完结年份进展时**强制按最新有效提交日期对齐上年同月同日窗口**。 |
| `research.social_service_adoption_share_change_pp` | 确认采纳占比与填报覆盖率变化（百分点 pp） | `(本期确认采纳占比 - 对比期确认采纳占比) * 100` | 同步计算 `adopted_flag` 填报覆盖率变化（pp），将“真实采纳提升”与“采纳状态回填完善”解耦。 |
| `research.social_service_a_class_share_change_pp` | A 类高水平成果占比变化（百分点 pp） | `(本期已认定 A 类占比 - 对比期已认定 A 类占比) * 100` | 追踪社会服务成果提质升级趋势（单位：百分点 pp），同步披露认定覆盖率。 |
| `research.social_service_unit_discipline_concentration` | 学院 / 一级学科集中度与份额变化 | `TopN 学院或一级学科占比` 及 `(本年份额 - 上年份额) * 100`（pp） | 评估智库产出集中度并追踪新兴贡献学院/学科的份额跃升。 |

### 标准 PostgreSQL 对比查询算法范式（动态窗口）

**范式 A：近 3 年社会服务成果季度环比（QoQ）、同期同比（YoY）及双口径采纳指标变化**

```sql
WITH RECURSIVE bounds AS (
  SELECT
    (date_trunc('quarter', LEAST(MAX(submitted_at), CURRENT_DATE::timestamp)) - INTERVAL '2 years')::date AS min_qtr,
    date_trunc('quarter', LEAST(MAX(submitted_at), CURRENT_DATE::timestamp))::date AS max_qtr
  FROM reporting.vw_research_social_service
  WHERE submitted_at IS NOT NULL
    AND submitted_at <= CURRENT_DATE::timestamp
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
    date_trunc('quarter', s.submitted_at)::date AS qtr_start,
    COUNT(DISTINCT s.service_record_id) AS submit_count,
    COUNT(DISTINCT btrim(s.achievement_title)) AS distinct_title_count,
    COUNT(*) FILTER (WHERE s.adopted_flag = '1') AS adopted_count,
    COUNT(*) FILTER (WHERE s.adopted_flag IN ('0', '1')) AS adopted_labeled_count,
    COUNT(*) FILTER (WHERE s.recognition_level IN ('A+', 'A', 'A-')) AS a_class_count,
    COUNT(*) FILTER (WHERE s.recognition_level IS NOT NULL) AS rec_labeled_count
  FROM reporting.vw_research_social_service s
  CROSS JOIN bounds b
  WHERE s.submitted_at >= b.min_qtr::timestamp
    AND s.submitted_at <= CURRENT_DATE::timestamp
  GROUP BY 1
),
series AS (
  SELECT
    c.qtr_start,
    to_char(c.qtr_start, 'YYYY-"Q"Q') AS quarter_label,
    COALESCE(a.submit_count, 0) AS submit_count,
    COALESCE(a.distinct_title_count, 0) AS distinct_title_count,
    COALESCE(a.adopted_count, 0) AS adopted_count,
    COALESCE(a.adopted_labeled_count, 0) AS adopted_labeled_count,
    COALESCE(a.adopted_count, 0)::numeric / NULLIF(COALESCE(a.submit_count, 0), 0) AS confirmed_adoption_share,
    COALESCE(a.adopted_count, 0)::numeric / NULLIF(COALESCE(a.adopted_labeled_count, 0), 0) AS labeled_adoption_rate,
    COALESCE(a.a_class_count, 0)::numeric / NULLIF(COALESCE(a.rec_labeled_count, 0), 0) AS a_class_share_labeled
  FROM calendar c
  LEFT JOIN agg a ON a.qtr_start = c.qtr_start
)
SELECT
  quarter_label,
  submit_count,
  distinct_title_count,
  submit_count - LAG(submit_count, 1) OVER (ORDER BY qtr_start) AS qoq_diff,
  ROUND(
    (submit_count - LAG(submit_count, 1) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(submit_count, 1) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS qoq_growth_pct,
  ROUND(
    (submit_count - LAG(submit_count, 4) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(submit_count, 4) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS yoy_growth_pct,
  adopted_count,
  ROUND(adopted_labeled_count::numeric / NULLIF(submit_count, 0) * 100, 2) AS adoption_flag_coverage_pct,
  ROUND(labeled_adoption_rate * 100, 2) AS labeled_adoption_rate_pct,
  ROUND(confirmed_adoption_share * 100, 2) AS confirmed_adoption_share_pct,
  ROUND(
    (confirmed_adoption_share - LAG(confirmed_adoption_share, 1) OVER (ORDER BY qtr_start)) * 100,
    2
  ) AS confirmed_adoption_qoq_pp,
  ROUND(a_class_share_labeled * 100, 2) AS a_class_share_labeled_pct
FROM series
ORDER BY qtr_start;
```

**范式 B：二级学院（`affiliated_unit`）最近两个完整年度同比增速与全校份额变化（pp）**

```sql
WITH target_years AS (
  SELECT
    (EXTRACT(YEAR FROM CURRENT_DATE)::int - 1) AS curr_yr,
    (EXTRACT(YEAR FROM CURRENT_DATE)::int - 2) AS prev_yr
),
unit_yr AS (
  SELECT
    EXTRACT(YEAR FROM s.submitted_at)::int AS sub_year,
    s.affiliated_unit,
    COUNT(DISTINCT s.service_record_id) AS submit_count,
    COUNT(*) FILTER (WHERE s.adopted_flag = '1') AS adopted_count,
    COUNT(*) FILTER (WHERE s.recognition_level IN ('A+', 'A', 'A-')) AS a_class_count
  FROM reporting.vw_research_social_service s
  CROSS JOIN target_years t
  WHERE s.affiliated_unit IS NOT NULL
    AND EXTRACT(YEAR FROM s.submitted_at)::int IN (t.curr_yr, t.prev_yr)
  GROUP BY 1, 2
),
with_share AS (
  SELECT
    sub_year,
    affiliated_unit,
    submit_count,
    adopted_count,
    a_class_count,
    submit_count::numeric / NULLIF(SUM(submit_count) OVER (PARTITION BY sub_year), 0) AS unit_share
  FROM unit_yr
)
SELECT
  curr.affiliated_unit,
  t.prev_yr AS compare_year,
  COALESCE(prev.submit_count, 0) AS prev_year_count,
  t.curr_yr AS current_year,
  curr.submit_count AS curr_year_count,
  curr.submit_count - COALESCE(prev.submit_count, 0) AS yoy_diff,
  ROUND(
    (curr.submit_count - prev.submit_count)::numeric / NULLIF(prev.submit_count, 0) * 100,
    2
  ) AS yoy_growth_pct,
  ROUND(curr.unit_share * 100, 2) AS curr_year_share_pct,
  ROUND((curr.unit_share - COALESCE(prev.unit_share, 0)) * 100, 2) AS share_change_pp,
  curr.adopted_count AS curr_year_adopted,
  curr.a_class_count AS curr_year_a_class
FROM with_share curr
CROSS JOIN target_years t
LEFT JOIN with_share prev
  ON prev.affiliated_unit = curr.affiliated_unit
 AND prev.sub_year = t.prev_yr
WHERE curr.sub_year = t.curr_yr
ORDER BY curr.submit_count DESC, curr.affiliated_unit;
```

---

## 5. 结果分析与口径护栏规则

### 5.1 计算卫生（`calculation_hygiene`）
- 统计提交量按 `COUNT(DISTINCT service_record_id)`；解析 `word_count_text` 前必须加正则校验 `btrim(word_count_text) ~ '^\d+(\.\d+)?$'` 且排除 `0` 值。
- 筛选已采纳用 `adopted_flag = '1'`，筛选未采纳用 `adopted_flag = '0'`；筛选第一作者用 `btrim(author_order) = '1'`。
- 所有比率、环比、同比均加 `NULLIF(..., 0)`，连续周期环比使用 `WITH RECURSIVE` CTE 构造日历网格补 0（勿使用 `generate_series()` 表函数）。

### 5.2 口径护栏（`caliber_guardrail`）
- **高缺失风险字段护栏**：`achievement_category`、`college_recognition_level`、`discipline_category` 在源同步中可能长期为空，使用前必须先核查非空率，严禁基于空字段得出“无某类型/无某学科门类成果”的结论。
- **采纳率双口径铁律**：`adopted_flag` 空值严禁解释为“未采纳”；任何采纳率分析必须明确区分「已标注采纳率」与「全量确认采纳占比」，并同时展示状态填报覆盖率。
- **项目来源非关联键**：`project_source` 仅为项目来源文字描述，绝不可将其当作 `project_id` 关联科研项目与经费表。
- **所属单位 vs 提交单位**：`affiliated_unit`（所属学院）与 `submitting_unit`（提交报送单位）含义不同，按学院统计默认使用 `affiliated_unit`。

### 5.3 异常核查（`anomaly_check`）
- **系统启用断点核查**：长周期年度同比出现数倍异常暴增时，优先核查是否存在早期系统未全面线上填报的基线断点，将同比/环比分析聚焦于常态化填报阶段。
- **未完结周期与回填延迟**：最新年份/季度数据可能存在批示审核与系统录入滞后，须采用 YTD 同窗口对比并提示滞后风险。
- **字数单位混杂**：`word_count_text` 中 0 值与疑似“万字/字”单位混杂极值并存，统计字数必须排除 0 值且结合中位数与异常值核查防护。

### 5.4 跨场景边界（`cross_scene_boundary`）
- 本场景无挂靠科研机构字段，不保存成果全文、批示领导级别结构化编码或具体经费收益金额，不得从 `recognition_level` 或 `adopted_by` 自由文本反推经费或奖项。

---

## 6. 跨场景分析线索（候选契约）

| 关联目标场景 | 候选映射字段（本场景 -> 目标场景） | 业务映射依据 | 时间与粒度对齐条件 | 允许分析 | 禁止推断 |
|---|---|---|---|---|---|
| 论文 / 著作 / 项目与经费 / 获奖 | `employee_no` -> `employee_no` / `project_leader_employee_no` | 教职工号一致（仅覆盖非空记录）。 | 跨场景人才画像须限定有职工号记录并披露本表 `employee_no` 缺失率。 | 分析智库高产学者在学术论文、著作及课题上的同步表现。 | **严禁使用 `project_source` 关联 `vw_research_project_funding.project_id` 或 `project_no`**；不得自动认定某篇资政报告对应某项科研获奖。 |
| 科研机构 / 获奖 / 著作 | `affiliated_unit` -> `affiliated_unit` | 均表示所属二级学院/单位。 | 需核对学院名称历史写法一致性。 | 横向对比各学院在科研平台、著作、获奖与社会服务上的结构强项。 | 不得自动用 `submitting_unit` 替代 `affiliated_unit` 与其他场景对齐。 |

---

## 7. 查询能力与业务边界

- **适合回答**：社会服务成果提交趋势（月度/季度环比、年度/同期同比、YTD 同比）；各学院（`affiliated_unit`）、一级学科（`first_level_discipline`）及认定级别（A+/A/A-/B/C 等）的结构分布、份额变化（pp）与排行；双口径采纳情况（已标注采纳率 vs 全量确认采纳占比）与第一单位/第一作者占比；有职工号教师的社会服务贡献统计。
- **不能回答**：在源同步未填充前无法按成果类型（`achievement_category`）、学院认定级别（`college_recognition_level`）或学科门类（`discipline_category`）统计；与科研项目表的精确资助绑定关系；挂靠科研机构归属统计。
