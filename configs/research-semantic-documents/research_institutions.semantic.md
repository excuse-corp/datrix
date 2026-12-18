# 科研机构场景业务语义说明

- **绑定视图**：`reporting.vw_research_institutions`（数据源：`dataman_data`）
- **底层来源**：`sync.kypt_kyjg_znws`（科研平台与机构同步表）
- **建议领域标识（`domain_id`）**：`research`
- **主业务对象**：科研机构 / 科研平台备案记录

---

## 1. 业务范围与数据粒度

- **数据粒度**：每行代表 **1 条科研机构备案记录**。
- **主键与去重规则**：
  - 统计科研机构备案总数必须以 `institution_id`（`COUNT(DISTINCT institution_id)` 或 `COUNT(*)`）为准。
  - **切勿仅按 `institution_name` 去重**：同一研究机构在不同时期可能因级别升格（如由校级或合作共建升级为省部级）或跨单位调整而形成多条独立备案记录，按名称去重会遗漏升级或多级别并存记录；除非用户明确询问“去重机构名称数”。
- **时间维度说明**：
  - 成立日期 `established_at`（`timestamp`）为本场景核心时间依据，既可用于统计各期**新增设立机构数**，也可用于计算任意时间节点的**累计存量机构数**。
- **空值与高缺失风险字段提醒**：
  - `institution_no`（机构编号）、`institution_category`（机构类别）、`main_discipline_areas`（主要学科领域）、`main_technology_areas`（主要技术领域）在源同步数据中存在大面积或全量缺失风险，**使用前必须先核查非空记录数，严禁在未确认覆盖率前将其作为默认分组或筛选条件**。
  - `platform_executive_director_name`（平台执行负责人）仅在部分机构有填报，空值表示未设置或未填报执行负责人。

---

## 2. 业务对象与核心字段语义

### 2.1 核心业务实体与绑定字段

| 业务实体 | 同义称呼（aliases） | 核心绑定字段（bound_fields） | 说明 |
|---|---|---|---|
| 科研机构 | 科研平台、研究中心、研究院、研究所、实验室、基地 | `institution_id`, `institution_name`, `institution_level_name`, `institution_level_code`, `established_at`, `platform_introduction` | 本场景主对象，一行一条机构记录。 |
| 挂靠单位 | 依托学院、归属学院、二级单位、依托单位 | `affiliated_unit` | 反映机构归属的学院或职能部门。 |
| 机构负责人 | 平台负责人、主任、院长、执行负责人 | `director_name`, `platform_executive_director_name` | 严格区分“负责人”与“平台执行负责人”两类角色。 |

### 2.2 关键字段语义、枚举与消歧规则

- **`institution_level_name`（机构级别名称）**：常见业务枚举为 `国家级`、`省部级`、`合作共建`、`校级`。
  - **高层次科研平台口径**：`institution_level_name IN ('国家级', '省部级')`。
- **`affiliated_unit`（挂靠单位）**：表示机构依托的二级学院或管理部门，**不等同于机构类别**。
- **`director_name` vs `platform_executive_director_name`**：`director_name` 为机构第一负责人，`platform_executive_director_name` 为平台日常执行负责人，二者角色不同，统计负责人配置或身兼多机构情况时不可混用。
- **`established_at`（成立日期）**：支持“新增流量”与“期末累计存量”两套时间计算口径。

---

## 3. 核心基础指标与派生指标口径

### 3.1 指标定义总表

| 指标语义键（`semantic_key`） | 业务名称 | 计算口径与公式 | 聚合方式 | 统计粒度 | 时间依据 | 单位 | 可比性条件 |
|---|---|---|---|---|---|---|---|
| `research.institution_total_count` | 科研机构累计存量数 | `COUNT(DISTINCT institution_id)`（截至统计期末 `established_at <= 期末日期`） | `count_distinct` | 机构记录级 | `established_at`（累计截至期末） | 个 | 本视图未记录撤并/注销日期，存量严格按累计成立口径计算；跨期对比须对齐期末截止日期。 |
| `research.institution_new_count` | 新增科研机构数 | `COUNT(DISTINCT institution_id)`（统计期内 `established_at` 落入该期） | `count_distinct` | 机构记录级 | `established_at` | 个 | 单季/单月新增基数通常较小，做环比/同比时须同步披露绝对增量。 |
| `research.institution_distinct_name_count` | 去重机构名称数 | `COUNT(DISTINCT btrim(institution_name))` | `count_distinct` | 机构名称级 | `established_at` | 个 | 仅用于排查同名升级或多级别共建记录，不可替代 `institution_id` 作为平台备案总数。 |
| `research.institution_high_level_count` | 省部级及以上高层次平台数 | `COUNT(DISTINCT institution_id) FILTER (WHERE institution_level_name IN ('国家级', '省部级'))` | `count_distinct` | 机构记录级 | `established_at` | 个 | 界定为国家级 + 省部级，不含合作共建与校级。 |
| `research.institution_high_level_share` | 高层次科研平台占比 | `COUNT(DISTINCT institution_id) FILTER (WHERE institution_level_name IN ('国家级', '省部级'))::numeric / NULLIF(COUNT(DISTINCT institution_id), 0)` | `ratio` | 机构记录级 | `established_at`（累计或当期新增，须显式说明） | 比例（%） | 区分“累计存量中的高层次占比”与“当期新增中的高层次占比”，二者不可混比。 |
| `research.institution_exec_director_rate` | 执行负责人配置率 | `COUNT(*) FILTER (WHERE NULLIF(btrim(platform_executive_director_name), '') IS NOT NULL)::numeric / NULLIF(COUNT(*), 0)` | `ratio` | 机构记录级 | `established_at` | 比例（%） | 反映平台执行治理配置覆盖度，可按机构级别分组比较。 |
| `research.institution_unit_coverage_count` | 拥有科研机构的挂靠单位数 | `COUNT(DISTINCT affiliated_unit)` | `count_distinct` | 单位级 | `established_at` | 个 | 统计截至某时点或某期内有平台落地的二级学院/单位数量。 |
| `research.institution_avg_age_years` | 科研机构平均存续年限 | `AVG(EXTRACT(EPOCH FROM (CURRENT_DATE::timestamp - established_at)) / 86400.0 / 365.25)` | `avg` | 机构记录级 | `established_at`（相对基准日） | 年 | 基于成立日期测算，因无撤销/到期字段，代表“距成立年限”而非确认在运年限。 |

### 3.2 指标分析含义、常见解读、异常情况与推荐维度

- **`research.institution_total_count`（累计存量数）与 `research.institution_new_count`（新增机构数）**
  - **分析含义**：存量反映学校科研平台总体规模，新增反映各时期平台批复与建设节奏。
  - **常见解读**：高校科研机构通常按学校中长期规划或省部级基地申报批次集中批复，年份间呈现波峰波谷特征。
  - **异常情况**：因单月/单季新增基数小，增量环比百分比容易出现剧烈波动，必须配合绝对增减个数及**期末累计存量增速**一起解读。
  - **推荐分析维度**：`institution_level_name`、`affiliated_unit`、`established_at`（年/季）。
- **`research.institution_high_level_share`（高层次平台占比）**
  - **分析含义**：衡量学校及各学院科研平台的能级结构与高端平台建设成效。
  - **常见解读**：结合“平台总数 + 国家级/省部级数 + 占比”可区分规模优势与能级优势。
  - **异常情况**：个别机构因从校级升格省部级产生两条记录，分析总数与占比时应提示同名记录存在。
  - **推荐分析维度**：`affiliated_unit`、`established_at`（年度累计快照）。

---

## 4. 对比类指标与算法规范

由于科研机构属于**低频批复、长期存续**的平台资产，分析体系同时提供 **“新增流量对比（同比/环比）”** 与 **“期末累计存量对比（存量同比/环比增速）”** 两大视角：

| 对比指标语义键 | 业务名称 | 计算公式 | 适用时间粒度与口径说明 |
|---|---|---|---|
| `research.institution_new_qoq_rate` | 新增机构季度环比（QoQ） | `(本季新增数 - 上季新增数)::numeric / NULLIF(上季新增数, 0)` | 使用 `WITH RECURSIVE` 连续季度日历网格补 0 后通过 `LAG(..., 1)` 计算；上季新增为 0 时增速返回 `NULL`，须重点展示环比增量 `本季 - 上季`。 |
| `research.institution_new_yoy_rate` | 新增机构年度同比（YoY） | `(当年新增数 - 上年新增数)::numeric / NULLIF(上年新增数, 0)` | 适用于完整年度对比；对于最新未完结年份，须改用 **YTD 同期累计同比（1月1日至截止日 vs 上年同月同日）**。 |
| `research.institution_stock_growth_rate` | 期末累计存量环比 / 同比增长率 | `(本期末累计存量 - 上期末累计存量)::numeric / NULLIF(上期末累计存量, 0)` | 相比新增流量环比，存量增速稳定性高、抗小基数干扰强，适合衡量平台资产扩张速度。 |
| `research.institution_level_share_change_pp` | 机构级别结构占比变化（百分点 pp） | `(本期末某级别存量占比 - 对比期末该级别存量占比) * 100` | 衡量省部级及以上高层次平台或合作共建平台在存量中的结构变化（单位：百分点 pp）。 |
| `research.institution_unit_benchmark_ratio` | 学院平台规模相对全校均值倍比 | `该学院机构数 / NULLIF(全校有机构单位的平均机构数, 0)` | 用于横向标杆对比各二级学院科研平台集聚度，并配合计算头部 TopN 学院集中度占比。 |

### 标准 PostgreSQL 对比查询算法范式（动态窗口）

**范式 A：近 4 年科研机构季度新增环比（QoQ）、同比（YoY）及期末累计存量增速**

```sql
WITH RECURSIVE bounds AS (
  SELECT
    (date_trunc('quarter', LEAST(MAX(established_at), CURRENT_DATE::timestamp)) - INTERVAL '3 years')::date AS start_qtr,
    date_trunc('quarter', LEAST(MAX(established_at), CURRENT_DATE::timestamp))::date AS end_qtr
  FROM reporting.vw_research_institutions
  WHERE established_at IS NOT NULL
    AND established_at <= CURRENT_DATE::timestamp
),
calendar AS (
  SELECT start_qtr AS qtr_start, end_qtr FROM bounds
  UNION ALL
  SELECT (qtr_start + INTERVAL '3 months')::date, end_qtr
  FROM calendar
  WHERE (qtr_start + INTERVAL '3 months')::date <= end_qtr
),
prior_stock AS (
  SELECT COUNT(DISTINCT i.institution_id) AS base_stock
  FROM reporting.vw_research_institutions i
  CROSS JOIN bounds b
  WHERE i.established_at < b.start_qtr::timestamp
),
qtr_new AS (
  SELECT
    date_trunc('quarter', i.established_at)::date AS qtr_start,
    COUNT(DISTINCT i.institution_id) AS new_count,
    COUNT(DISTINCT i.institution_id) FILTER (
      WHERE i.institution_level_name IN ('国家级', '省部级')
    ) AS new_high_level_count
  FROM reporting.vw_research_institutions i
  CROSS JOIN bounds b
  WHERE i.established_at >= b.start_qtr::timestamp
    AND i.established_at <= CURRENT_DATE::timestamp
  GROUP BY 1
),
series AS (
  SELECT
    c.qtr_start,
    to_char(c.qtr_start, 'YYYY-"Q"Q') AS quarter_label,
    COALESCE(q.new_count, 0) AS new_count,
    COALESCE(q.new_high_level_count, 0) AS new_high_level_count,
    p.base_stock + SUM(COALESCE(q.new_count, 0)) OVER (ORDER BY c.qtr_start) AS cumulative_stock
  FROM calendar c
  CROSS JOIN prior_stock p
  LEFT JOIN qtr_new q ON q.qtr_start = c.qtr_start
)
SELECT
  quarter_label,
  new_count,
  new_count - LAG(new_count, 1) OVER (ORDER BY qtr_start) AS new_qoq_diff,
  ROUND(
    (new_count - LAG(new_count, 1) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(new_count, 1) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS new_qoq_growth_pct,
  ROUND(
    (new_count - LAG(new_count, 4) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(new_count, 4) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS new_yoy_growth_pct,
  cumulative_stock,
  ROUND(
    (cumulative_stock - LAG(cumulative_stock, 1) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(cumulative_stock, 1) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS stock_qoq_growth_pct,
  ROUND(
    (cumulative_stock - LAG(cumulative_stock, 4) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(cumulative_stock, 4) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS stock_yoy_growth_pct,
  new_high_level_count
FROM series
ORDER BY qtr_start;
```

**范式 B：挂靠单位（学院）平台规模、高层次占比及相对全校均值倍比排名**

```sql
WITH unit_agg AS (
  SELECT
    affiliated_unit,
    COUNT(DISTINCT institution_id) AS institution_count,
    COUNT(DISTINCT institution_id) FILTER (
      WHERE institution_level_name IN ('国家级', '省部级')
    ) AS high_level_count,
    COUNT(DISTINCT institution_id) FILTER (
      WHERE institution_level_name = '合作共建'
    ) AS joint_count
  FROM reporting.vw_research_institutions
  WHERE affiliated_unit IS NOT NULL
  GROUP BY affiliated_unit
)
SELECT
  RANK() OVER (ORDER BY institution_count DESC, high_level_count DESC) AS rank_no,
  affiliated_unit,
  institution_count,
  ROUND(institution_count::numeric / NULLIF(SUM(institution_count) OVER (), 0) * 100, 2) AS share_of_school_pct,
  ROUND(institution_count::numeric / NULLIF(AVG(institution_count) OVER (), 0), 2) AS vs_unit_avg_ratio,
  high_level_count,
  ROUND(high_level_count::numeric / NULLIF(institution_count, 0) * 100, 2) AS high_level_share_pct,
  joint_count
FROM unit_agg
ORDER BY rank_no, affiliated_unit;
```

---

## 5. 结果分析与口径护栏规则

### 5.1 计算卫生（`calculation_hygiene`）
- 机构计数统一按 `COUNT(DISTINCT institution_id)`，不按 `institution_name` 去重。
- 涉及季度/年度新增环比必须使用 `WITH RECURSIVE` CTE 构造连续时间序列网格补 0（勿使用 `generate_series()` 表函数），并用 `NULLIF(..., 0)` 防止除零。

### 5.2 口径护栏（`caliber_guardrail`）
- **高缺失风险字段护栏**：`institution_no`、`institution_category`、`main_discipline_areas`、`main_technology_areas` 在源同步中可能长期为空，使用前必须先核查非空率，禁止基于空字段得出“无某学科/无某类别机构”的业务结论。
- **角色与属性消歧**：`director_name`（负责人）与 `platform_executive_director_name`（执行负责人）不可混同；`affiliated_unit`（挂靠单位）不是机构类别。
- **累计存量口径边界**：视图缺少撤销、合并或评估摘牌时间字段，“累计存量”严格指“累计成立记录数”，不可表述为“经年检确认的当前活跃在运机构数”。

### 5.3 异常核查（`anomaly_check`）
- **低基数环比放大**：单季/单月新增基数通常较小，环比增幅易剧烈波动，解读时必须同时给出绝对增量与期末累计存量增速。
- **同名多条记录核查**：当统计某学院或某级别机构明细出现相同 `institution_name` 时，应核查是否为级别升格或跨单位共建产生的历史并存记录。
- **未完结周期截断**：最新自然年或季度未完结时，同比须采用 YTD 同月日窗口对齐。

### 5.4 跨场景边界（`cross_scene_boundary`）
- 本场景不保存科研机构的经费、承担项目数、发表论文数、获奖数或固定成员编制，不得在本场景内推算机构科研绩效。

---

## 6. 跨场景分析线索（候选契约）

| 关联目标场景 | 候选映射字段（本场景 -> 目标场景） | 业务映射依据 | 时间与粒度对齐条件 | 允许分析 | 禁止推断 |
|---|---|---|---|---|---|
| 项目与经费 / 论文 / 获奖 | `institution_name` -> `affiliated_research_institution_name` | 机构名称语义对应，可作为挂靠科研平台的候选关联线索。 | 因本视图存在同名多级别/多单位记录，跨场景汇总前必须先按 `institution_name` 归并，并须同步披露目标场景挂靠标志的非空覆盖率。 | 在“已标注挂靠机构”的子集范围内对比不同级别或学院的平台产出线索。 | 不得以匹配结果代表某科研机构的全部真实产出，也不得直接一对多 JOIN 导致目标场景金额或产出数翻倍。 |
| 获奖 / 著作 / 社会服务 | `affiliated_unit` -> `affiliated_unit` | 均表示二级学院/所属单位名称。 | 需核对单位名称历史更名或括号写法一致性。 | 对比各二级学院的平台资源配置与成果产出规模。 | 不得自动假定各场景中学院名称拼写完全一致。 |

---

## 7. 查询能力与业务边界

- **适合回答**：全校及各学院科研机构累计存量与新增趋势（年度/季度环比、同比、YTD 同比、存量增速）；国家级/省部级/合作共建/校级结构分布与高层次平台占比；机构负责人与执行负责人配置情况；机构成立年限与简介检索。
- **不能回答**：机构当前是否撤销/停运/通过周期评估；在源同步未填充前无法回答机构类别、机构编号、主要学科领域与主要技术领域分布；机构专职人员编制、经费预算及挂靠科研成果全量绩效。
