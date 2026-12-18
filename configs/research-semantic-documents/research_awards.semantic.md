# 获奖场景业务语义说明

- **绑定视图**：`reporting.vw_research_awards`（数据源：`dataman_data`）
- **底层来源**：`sync.kyxt_kycg_znws`（科研成果获奖同步表）
- **建议领域标识（`domain_id`）**：`research`
- **主业务对象**：科研成果获奖记录

---

## 1. 业务范围与数据粒度

- **数据粒度**：每行代表 **1 条获奖记录**（唯一标识 `award_record_id`）。
- **主键与重复标题规则**：
  - 统计“**获奖项数 / 获奖记录数**”必须以 `COUNT(DISTINCT award_record_id)`（或 `COUNT(*)`）为准。
  - 同一代表作可能在不同评奖批次或不同级别奖项中多次获奖，且源数据中可能存在占位标题（如 `'/'`），因此统计获奖次数**不可按 `award_winning_work_title` 去重**。
  - 统计“**可归属教职工获奖人数**”按 `COUNT(DISTINCT employee_no)`（排除空值）。
- **时间维度与强周期特征**：
  - 获奖日期 `awarded_at`（`date`）为本场景主时间依据；无法解析为有效日期的源记录该字段为 `NULL`。
  - **评奖“大小年”周期效应**：国家级与省部级社科/科技成果奖通常为 2–3 年评选一届，年度获奖数量天然呈现大幅波峰波谷，且部分季度可能出现 **0 项记录**。因此跨期趋势分析不能仅依赖相邻单年或单季同比/环比，须配合**滚动多年窗口对比**。
- **空值与数据质量口径提醒**：
  - `employee_no` 存在一定比例缺失，涉及人员归属统计时必须明确是否排除职工号为空的记录，不得将空值归并为一个虚拟人员。
  - `affiliated_research_institution_flag` 与 `affiliated_research_institution_name` 在源数据中可能高度稀疏，使用前必须先核查非空覆盖率，避免直接推论全校科研机构获奖贡献。
  - `affiliated_unit`（所属单位）是跨学院横向对比的核心稳定维度。

---

## 2. 业务对象与核心字段语义

### 2.1 核心业务实体与绑定字段

| 业务实体 | 同义称呼（aliases） | 核心绑定字段（bound_fields） | 说明 |
|---|---|---|---|
| 科研获奖记录 | 成果获奖、奖项、科研奖、获奖项 | `award_record_id`, `award_winning_work_title`, `award_name`, `award_level`, `award_level_code`, `award_grade`, `awarded_at` | 本场景主对象，一行一条获奖记录。 |
| 获奖人 | 完成人、第一完成人、获奖教师 | `recipient_name`, `employee_no`, `recipient_order` | 标识获奖人姓名、教职工号及完成人排序（职工号存在缺失可能）。 |
| 所属单位 | 获奖学院、归属学院、二级单位 | `affiliated_unit` | 用于学院获奖绩效统计、份额占比与排名。 |
| 挂靠科研机构 | 所属科研机构、挂靠平台 | `affiliated_research_institution_flag`, `affiliated_research_institution_name` | 标识是否挂靠校内科研机构及机构名称，使用时须核查覆盖率。 |

### 2.2 关键字段语义、枚举与消歧规则

- **`award_name` vs `award_winning_work_title`（严禁混淆）**：
  - `award_name`（来源 `MC`）是**奖项或评奖项目名称**。
  - `award_winning_work_title`（来源 `CGMC`）是**获奖成果作品标题**。
  - **表中不存在作品形态字段**，绝不能仅凭 `award_name` 或作品标题把获奖记录自动分类为论文奖、著作奖、社会服务奖或项目奖。
- **`award_level`（获奖级别名称）**：常见业务枚举为 `国家级奖`、`省部级奖`、`副省级`、`地市级奖`、`学校级奖`、`其他`。
  - **高层次获奖（省部级及以上）口径**：`award_level IN ('国家级奖', '省部级奖')`。
- **`award_grade`（获奖等级）**：常见枚举为 `特等奖`、`一等奖`、`二等奖`、`三等奖`、`优秀奖`、`提名奖`、`其他`（允许少量空值）。
  - **高等级奖项（特等/一等奖）口径**：`award_grade IN ('特等奖', '一等奖')`。
- **`recipient_order`（本人排序）**：字符串型数字编码（如 `'1'`、`'2'`、`'3'`），筛选第一完成人应写 `btrim(recipient_order) = '1'`。
- **`affiliated_research_institution_flag`**：编码字符串 `'1'`（是）、`'0'`（否）或 `NULL`（未填报）。

---

## 3. 核心基础指标与派生指标口径

### 3.1 指标定义总表

| 指标语义键（`semantic_key`） | 业务名称 | 计算口径与公式 | 聚合方式 | 统计粒度 | 时间依据 | 单位 | 可比性条件 |
|---|---|---|---|---|---|---|---|
| `research.award_count` | 科研获奖总项数 | `COUNT(DISTINCT award_record_id)` | `count_distinct` | 获奖记录级 | `awarded_at` | 项 | 受 2–3 年评奖大小年周期影响大，单年对比须配合滚动多年口径解读。 |
| `research.award_national_count` | 国家级获奖项数 | `COUNT(DISTINCT award_record_id) FILTER (WHERE award_level = '国家级奖')` | `count_distinct` | 获奖记录级 | `awarded_at` | 项 | 国家级评奖周期较长，宜按 3–5 年滚动窗口对比。 |
| `research.award_high_level_count` | 省部级及以上获奖项数 | `COUNT(DISTINCT award_record_id) FILTER (WHERE award_level IN ('国家级奖', '省部级奖'))` | `count_distinct` | 获奖记录级 | `awarded_at` | 项 | 衡量高层次标志性获奖成果规模。 |
| `research.award_high_level_share` | 省部级及以上获奖占比 | `COUNT(DISTINCT award_record_id) FILTER (WHERE award_level IN ('国家级奖', '省部级奖'))::numeric / NULLIF(COUNT(DISTINCT award_record_id), 0)` | `ratio` | 获奖记录级 | `awarded_at` | 比例（%） | 在获奖极少的评奖“小年”中占比易受小分母波动，建议在滚动多年口径下对比。 |
| `research.award_top_grade_count` | 特等及一等奖项数 | `COUNT(DISTINCT award_record_id) FILTER (WHERE award_grade IN ('特等奖', '一等奖'))` | `count_distinct` | 获奖记录级 | `awarded_at` | 项 | 衡量顶尖获奖等次突破能力。 |
| `research.award_top_grade_share` | 特等及一等奖占比（已标注等级口径） | `COUNT(DISTINCT award_record_id) FILTER (WHERE award_grade IN ('特等奖', '一等奖'))::numeric / NULLIF(COUNT(DISTINCT award_record_id) FILTER (WHERE award_grade IS NOT NULL), 0)` | `ratio` | 获奖记录级 | `awarded_at` | 比例（%） | 默认排除 `award_grade IS NULL` 记录；若按全量占比计算须显式声明。 |
| `research.award_first_recipient_count` | 第一完成人获奖项数 | `COUNT(DISTINCT award_record_id) FILTER (WHERE btrim(recipient_order) = '1')` | `count_distinct` | 获奖记录级 | `awarded_at` | 项 | 反映校内教师牵头主导获奖的成果规模。 |
| `research.award_first_recipient_rate` | 第一完成人占比 | `COUNT(DISTINCT award_record_id) FILTER (WHERE btrim(recipient_order) = '1')::numeric / NULLIF(COUNT(DISTINCT award_record_id), 0)` | `ratio` | 获奖记录级 | `awarded_at` | 比例（%） | 分子分母均按获奖记录口径统计。 |
| `research.award_identified_recipient_count` | 可识别教职工获奖人数 | `COUNT(DISTINCT employee_no)`（过滤 `employee_no IS NOT NULL`） | `count_distinct` | 人员级 | `awarded_at` | 人 | 须同步披露同期 `employee_no IS NULL` 的记录数及缺失率，防止低估获奖覆盖人数。 |
| `research.award_unit_count` | 获奖覆盖学院/单位数 | `COUNT(DISTINCT affiliated_unit)`（过滤非空） | `count_distinct` | 单位级 | `awarded_at` | 个 | 衡量全校科研获奖在各二级单位的分布广度。 |

### 3.2 指标分析含义、常见解读、异常情况与推荐维度

- **`research.award_count`（获奖总项数）与 `research.award_high_level_count`（省部级及以上项数）**
  - **分析含义**：衡量学校及二级学院标志性科研成果获得政府及权威机构认可的规模与含金量。
  - **常见解读**：获奖高峰通常与省部级、国家级优秀成果奖的集中评审公布年份高度重合。
  - **异常情况**：相邻两年出现大幅正负同比波动多属评奖大小年周期所致，**绝不能孤立地以单年同比骤降断定科研实力退步**；季度维度常出现 0 项空窗期。
  - **推荐分析维度**：`awarded_at`（年度 / 滚动 3 年窗口 / 季度）、`award_level`、`award_grade`、`affiliated_unit`、`award_name`、`recipient_order`。
- **`research.award_top_grade_share`（特等/一等奖占比）与 `research.award_first_recipient_rate`（第一完成人占比）**
  - **分析含义**：评估获奖成果的拔尖质量与本校牵头主导力。
  - **常见解读**：相比总项数，国家级/省部级一等奖占比和第一完成人占比更能反映核心突破能力。
  - **异常情况**：缺失 `employee_no` 的记录会导致按职工号统计个人榜单时与全量获奖总数存在缺口。
  - **推荐分析维度**：`award_level`、`affiliated_unit`、`awarded_at`（滚动 3 年）。

---

## 4. 对比类指标与算法规范

针对获奖场景**季度稀疏断档 + 年度强评奖大小年周期**的业务特征，除标准环比/同比外，特别制定 **滚动 3 年对比（Rolling 3-Year Comparison）** 算法以平滑周期干扰：

| 对比指标语义键 | 业务名称 | 计算公式 | 适用时间粒度与口径说明 |
|---|---|---|---|
| `research.award_count_qoq_rate` | 获奖项数季度环比（QoQ） | `(本季获奖项数 - 上季获奖项数)::numeric / NULLIF(上季获奖项数, 0)` | **必须使用 `WITH RECURSIVE` CTE 生成连续季度网格并补 0**；上季为 0 时环比增速返回 `NULL`，须重点展示环比绝对增量 `本季 - 上季`。 |
| `research.award_count_yoy_rate` | 获奖项数年度同比（YoY） | `(当年获奖项数 - 上年获奖项数)::numeric / NULLIF(上年获奖项数, 0)` | 适用于完整年度直接同比，解读时必须附加评奖周期（大小年）核查说明；对最新未完结年度优先使用 **YTD 同期同比**。 |
| `research.award_rolling_3y_growth_rate` | 滚动 3 年获奖量对比增速（核心推荐） | `(近3年累计获奖项数 - 前3年累计获奖项数)::numeric / NULLIF(前3年累计获奖项数, 0)` | **本场景消除评奖大小年效应的首选趋势对比算法**，按年计算 `SUM(cnt) OVER (ORDER BY yr ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)` 并与 3 年前非重叠窗口对比（`LAG(..., 3)`）。 |
| `research.award_level_share_change_pp` | 省部级及以上 / 一等奖占比变化（百分点 pp） | `(本期占比 - 对比期占比) * 100` | 推荐在“滚动 3 年”或“两个评奖大年”之间对比高层次获奖占比与一等奖占比的变化（单位：百分点 pp）。 |
| `research.award_unit_rank_shift` | 学院获奖排名与份额对比 | `对比期学院排名 - 本期学院排名`（正数表示排名上升）及学院占全校份额变化（pp） | 用于评估二级学院在相邻评奖周期内的竞争位次跃升与全校集中度（TopN 学院占比）。 |

### 标准 PostgreSQL 对比查询算法范式（动态窗口）

**范式 A：近 10 年年度获奖趋势、年度同比（YoY）与滚动 3 年非重叠窗口对比（平滑评奖大小年）**

```sql
WITH RECURSIVE bounds AS (
  SELECT
    EXTRACT(YEAR FROM LEAST(MAX(awarded_at), CURRENT_DATE))::int - 9 AS start_yr,
    EXTRACT(YEAR FROM LEAST(MAX(awarded_at), CURRENT_DATE))::int AS end_yr
  FROM reporting.vw_research_awards
  WHERE awarded_at IS NOT NULL
    AND awarded_at <= CURRENT_DATE
),
years AS (
  SELECT start_yr AS award_year, end_yr FROM bounds
  UNION ALL
  SELECT award_year + 1, end_yr
  FROM years
  WHERE award_year + 1 <= end_yr
),
agg AS (
  SELECT
    EXTRACT(YEAR FROM a.awarded_at)::int AS award_year,
    COUNT(DISTINCT a.award_record_id) AS award_count,
    COUNT(DISTINCT a.award_record_id) FILTER (
      WHERE a.award_level IN ('国家级奖', '省部级奖')
    ) AS high_level_count,
    COUNT(DISTINCT a.award_record_id) FILTER (
      WHERE a.award_grade IN ('特等奖', '一等奖')
    ) AS top_grade_count
  FROM reporting.vw_research_awards a
  CROSS JOIN bounds b
  WHERE a.awarded_at IS NOT NULL
    AND a.awarded_at <= CURRENT_DATE
    AND EXTRACT(YEAR FROM a.awarded_at)::int >= b.start_yr
  GROUP BY 1
),
series AS (
  SELECT
    y.award_year,
    COALESCE(a.award_count, 0) AS award_count,
    COALESCE(a.high_level_count, 0) AS high_level_count,
    COALESCE(a.top_grade_count, 0) AS top_grade_count,
    SUM(COALESCE(a.award_count, 0)) OVER (
      ORDER BY y.award_year ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
    ) AS rolling_3y_award_count,
    SUM(COALESCE(a.high_level_count, 0)) OVER (
      ORDER BY y.award_year ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
    ) AS rolling_3y_high_level_count
  FROM years y
  LEFT JOIN agg a ON a.award_year = y.award_year
)
SELECT
  award_year,
  award_count,
  award_count - LAG(award_count, 1) OVER (ORDER BY award_year) AS yoy_diff,
  ROUND(
    (award_count - LAG(award_count, 1) OVER (ORDER BY award_year))::numeric
    / NULLIF(LAG(award_count, 1) OVER (ORDER BY award_year), 0) * 100,
    2
  ) AS yoy_growth_pct,
  rolling_3y_award_count,
  LAG(rolling_3y_award_count, 3) OVER (ORDER BY award_year) AS prev_3y_award_count,
  ROUND(
    (rolling_3y_award_count - LAG(rolling_3y_award_count, 3) OVER (ORDER BY award_year))::numeric
    / NULLIF(LAG(rolling_3y_award_count, 3) OVER (ORDER BY award_year), 0) * 100,
    2
  ) AS rolling_3y_period_growth_pct,
  ROUND(
    rolling_3y_high_level_count::numeric / NULLIF(rolling_3y_award_count, 0) * 100,
    2
  ) AS rolling_3y_high_level_share_pct,
  top_grade_count
FROM series
ORDER BY award_year;
```

**范式 B：近 4 年连续季度网格环比（QoQ）与同比（YoY）（空季自动补 0、安全防除零）**

```sql
WITH RECURSIVE bounds AS (
  SELECT
    (date_trunc('quarter', LEAST(MAX(awarded_at), CURRENT_DATE)) - INTERVAL '3 years')::date AS min_qtr,
    date_trunc('quarter', LEAST(MAX(awarded_at), CURRENT_DATE))::date AS max_qtr
  FROM reporting.vw_research_awards
  WHERE awarded_at IS NOT NULL
    AND awarded_at <= CURRENT_DATE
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
    date_trunc('quarter', a.awarded_at)::date AS qtr_start,
    COUNT(DISTINCT a.award_record_id) AS award_count,
    COUNT(DISTINCT a.award_record_id) FILTER (
      WHERE a.award_level IN ('国家级奖', '省部级奖')
    ) AS high_level_count
  FROM reporting.vw_research_awards a
  CROSS JOIN bounds b
  WHERE a.awarded_at >= b.min_qtr
    AND a.awarded_at <= CURRENT_DATE
  GROUP BY 1
),
series AS (
  SELECT
    c.qtr_start,
    to_char(c.qtr_start, 'YYYY-"Q"Q') AS quarter_label,
    COALESCE(a.award_count, 0) AS award_count,
    COALESCE(a.high_level_count, 0) AS high_level_count
  FROM calendar c
  LEFT JOIN agg a ON a.qtr_start = c.qtr_start
)
SELECT
  quarter_label,
  award_count,
  award_count - LAG(award_count, 1) OVER (ORDER BY qtr_start) AS qoq_diff,
  ROUND(
    (award_count - LAG(award_count, 1) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(award_count, 1) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS qoq_growth_pct,
  ROUND(
    (award_count - LAG(award_count, 4) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(award_count, 4) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS yoy_growth_pct,
  high_level_count
FROM series
ORDER BY qtr_start;
```

---

## 5. 结果分析与口径护栏规则

### 5.1 计算卫生（`calculation_hygiene`）
- 获奖计数按 `COUNT(DISTINCT award_record_id)`，不按 `award_winning_work_title` 去重。
- 筛选第一完成人使用 `btrim(recipient_order) = '1'`（文本型排序字段）。
- 季度或月度环比**强制先用 `WITH RECURSIVE` CTE 生成连续日历补 0**（勿使用 `generate_series()` 表函数），再用 `LAG(..., 1)` + `NULLIF(..., 0)` 计算，严禁对跳过空季的稀疏分组直接做 `LAG`。
- 统计个人获奖排行榜时必须显式过滤 `employee_no IS NOT NULL`，并注明同期未匹配职工号的记录数。

### 5.2 口径护栏（`caliber_guardrail`）
- **奖项名称 ≠ 作品形态**：`award_name` 是奖项名称，`award_winning_work_title` 是获奖成果标题，**不得根据本表推断获奖成果属于论文、著作、社会服务或项目**。
- **职工号缺失口径**：职工号为空的记录不能可靠归属到人员，不得把空值合并计数为同一人，也不得在未披露缺失率的情况下直接宣称覆盖全量获奖人员。
- **科研机构挂靠稀疏风险**：统计挂靠科研机构获奖前须先核查 `affiliated_research_institution_flag` 的非空覆盖率，不可将空值当作未挂靠。

### 5.3 异常核查（`anomaly_check`）
- **评奖大小年波动核查**：单年同比出现大幅正负波动时，优先核查评奖公布周期特征，并补充滚动 3 年窗口对比结论。
- **占位标题核查**：检索作品明细或按成果标题排查时，须注意过滤或提示无意义占位标题（如 `'/'`）。
- **未完结年度截断**：最新自然年未完结时，不可直接与上一完整自然年做整年同比，应采用 YTD 同期对齐窗口。

### 5.4 跨场景边界（`cross_scene_boundary`）
- 本场景不记录获奖奖金金额、获奖成果形态分类、完整获奖团队（除该条记录对应获奖人外）或对应资助项目编号。

---

## 6. 跨场景分析线索（候选契约）

| 关联目标场景 | 候选映射字段（本场景 -> 目标场景） | 业务映射依据 | 时间与粒度对齐条件 | 允许分析 | 禁止推断 |
|---|---|---|---|---|---|
| 项目与经费 / 论文 / 著作 / 社会服务 | `employee_no` -> `project_leader_employee_no` / `employee_no` | 教职工号一致（仅覆盖非空记录）。 | 获奖通常滞后于论文/著作发表与项目立项，跨场景仅限在统一人员与多年窗口下做综合科研画像，且须披露 `employee_no` 缺失率。 | 分析高产学者或项目负责人的获奖情况。 | **禁止根据作品标题相似性或年份接近自动断言某项获奖对应的就是某篇具体论文或某部具体著作**（需经人工审核）。 |
| 科研机构 / 著作 / 社会服务 | `affiliated_unit` -> `affiliated_unit` | 均表示二级学院/所属单位名称。 | 需核查单位名称历史更名一致性。 | 对比各二级学院的平台配置、著作、社会服务与获奖综合表现。 | 不得自动忽略跨期院系拆分或更名带来的统计口径变化。 |

---

## 7. 查询能力与业务边界

- **适合回答**：学校、各二级学院、各级别（国家级/省部级/副省级/地市级等）及各等级（特等/一/二/三等奖等）的获奖项数趋势、季度连续补零环比、年度同比、YTD 同比及滚动 3 年对比；第一完成人占比与高层次获奖结构变化（pp）；有职工号教职工的获奖记录排行。
- **不能回答**：按获奖成果形态（论文奖 vs 著作奖 vs 咨询报告奖）拆分统计；获奖奖金发放金额；每项集体获奖的完整合作者团队清单。
