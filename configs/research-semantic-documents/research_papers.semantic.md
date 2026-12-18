# 论文场景业务语义说明

- **绑定视图**：`reporting.vw_research_papers`（数据源：`dataman_data`）
- **底层来源**：`sync.kyxt_kylw_znws`（科研论文同步表）
- **建议领域标识（`domain_id`）**：`research`
- **主业务对象**：科研论文（实体级）及教职工论文作者参与记录（参与级）

---

## 1. 业务范围与数据粒度

- **双粒度结构（核心前提）**：
  - **物理行粒度（作者参与级）**：每行代表 **1 条论文作者参与记录**（唯一标识 `participation_record_id`），同一篇论文的多位校内合作作者分别占据多行。
  - **业务主对象粒度（论文实体级）**：同一篇论文共享唯一 `paper_id`。
- **去重铁律**：
  - 统计“**发表论文数 / 发文量**”必须按 **`COUNT(DISTINCT paper_id)`** 去重。
  - 统计“**教师参与发文人次 / 作者贡献次数**”按 **`COUNT(*)`** 或 `COUNT(DISTINCT participation_record_id)`。
  - 统计“**活跃发文教师人数**”按 **`COUNT(DISTINCT employee_no)`**（排除空值）。
- **时间维度与边界提醒**：
  - 发表出版时间 `published_at`（`date`）为本场景主时间依据；无法解析为有效日期的源记录该字段为 `NULL`。
  - 源数据中可能存在提前在线/预发表的未来日期记录，做常规历史趋势、环比与同比统计时应默认限定 `published_at <= CURRENT_DATE`（若用户明确含预发表则显式说明）；跨长周期分析时需警惕历史系统迁移可能带来的数据覆盖断点。
- **高空值字段与缺省维度提醒**：
  - `paper_level`、`indexing_category`、`affiliated_research_institution_flag` 均存在较高空值率，**空值表示源数据未填报，绝不可归类为“其它/其他”或“未分级/未收录/未挂靠”**。
  - 本视图**不包含学院/所属单位（`affiliated_unit`）字段**。

---

## 2. 业务对象与核心字段语义

### 2.1 核心业务实体与绑定字段

| 业务实体 | 同义称呼（aliases） | 核心绑定字段（bound_fields） | 说明 |
|---|---|---|---|
| 科研论文 | 学术论文、期刊论文、发表论文、文章 | `paper_id`, `paper_title`, `published_at`, `journal_name`, `indexing_category`, `paper_level`, `paper_level_code` | 论文实体对象，按 `paper_id` 唯一标识。 |
| 论文作者参与 | 发文教师、第一作者、合作作者、教师参与记录 | `participation_record_id`, `employee_no`, `person_name`, `author_order` | 标识教职工参与某篇论文的署名位次。 |
| 挂靠科研机构 | 挂靠平台、研究机构、科研机构 | `affiliated_research_institution_flag`, `affiliated_research_institution_name` | 标识论文是否挂靠校内科研机构及机构名称。 |

### 2.2 关键字段语义、枚举与消歧规则

- **`paper_level`（论文级别）**：
  - 高等级梯队：`A+`、`A`、`A-`、`B`、`B-`、`C`
  - 其他标注：`其它`（**注意枚举字形为“其它”而非“其他”**）、`国内学术会议论文集`、`国际学术会议论文集`
  - **高水平论文（A 类）口径**：`paper_level IN ('A+', 'A', 'A-')`；**A/B 类核心级别口径**：`paper_level IN ('A+', 'A', 'A-', 'B', 'B-')`。
- **`indexing_category`（收录类别）**：常见非空枚举包括 `CSSCI`、`SSCI`、`SCI`、`北大中文核心期刊`、`CSCD(核心库)`、`ESCI`、`EI核心版`、`A&HCI`、`ABS 2星及以上`、`CCF`、`CPCI`、`EI(会议)`、`其他(会议)`、`其他`（**字形为“其他”**）。
  - **核心主流索引常用口径**：`indexing_category IN ('CSSCI', 'SSCI', 'SCI')`；**国际主流索引常用口径**：`indexing_category IN ('SSCI', 'SCI', 'A&HCI', 'EI核心版', 'ESCI')`（按业务需要显式锁定列表）。
- **`author_order`（本人排序）**：数值型（`numeric`），`1` 代表第一作者，`2` 代表第二作者，依此类推。**直接按数值比较 `author_order = 1`，不要使用字符串 `'第一作者'`**。
- **`affiliated_research_institution_flag`**：编码字符串 `'1'`（挂靠）、`'0'`（不挂靠）或 `NULL`（未填报）。

---

## 3. 核心基础指标与派生指标口径

### 3.1 指标定义总表

| 指标语义键（`semantic_key`） | 业务名称 | 计算口径与公式 | 聚合方式 | 统计粒度 | 时间依据 | 单位 | 可比性条件 |
|---|---|---|---|---|---|---|---|
| `research.paper_count` | 论文发表篇数 | `COUNT(DISTINCT paper_id)` | `count_distinct` | 论文实体级 | `published_at` | 篇 | 同比/环比默认排除超出统计截止日的未来预发表记录（`published_at <= CURRENT_DATE`）；跨长周期注意历史同步覆盖度变化。 |
| `research.paper_participation_count` | 论文作者参与人次 | `COUNT(*)`（即 `COUNT(DISTINCT participation_record_id)`） | `count` | 作者参与级 | `published_at` | 人次 | 同一论文校内多人合著计多次；不得直接称为“发表论文篇数”。 |
| `research.paper_active_author_count` | 活跃发文教师人数 | `COUNT(DISTINCT employee_no)`（过滤非空） | `count_distinct` | 人员级 | `published_at` | 人 | 跨期人数不可直接累加。 |
| `research.paper_first_author_count` | 第一作者发文篇数 | `COUNT(DISTINCT paper_id) FILTER (WHERE author_order = 1)` | `count_distinct` | 论文实体级 | `published_at` | 篇 | 衡量校内教师作为第一作者主导产出的论文规模。 |
| `research.paper_first_author_rate` | 第一作者主导率 | `COUNT(DISTINCT paper_id) FILTER (WHERE author_order = 1)::numeric / NULLIF(COUNT(DISTINCT paper_id), 0)` | `ratio` | 论文实体级 | `published_at` | 比例（%） | 分子分母均按 `paper_id` 去重，口径一致。 |
| `research.paper_coauthorship_index` | 校内篇均合作作者数（合作度） | `COUNT(*)::numeric / NULLIF(COUNT(DISTINCT paper_id), 0)` | `ratio` | 论文实体级 | `published_at` | 人/篇 | 仅反映校内登记作者的合作深度（不含未入库的校外合著者），值域 `>= 1`。 |
| `research.paper_per_capita_participations` | 活跃教师人均参与篇次 | `COUNT(*)::numeric / NULLIF(COUNT(DISTINCT employee_no), 0)` | `ratio` | 人员级 | `published_at` | 篇次/人 | 须在相同时间窗口长度（如整年或同月数）下跨期对比。 |
| `research.paper_a_class_count` | A 类高水平论文篇数 | `COUNT(DISTINCT paper_id) FILTER (WHERE paper_level IN ('A+', 'A', 'A-'))` | `count_distinct` | 论文实体级 | `published_at` | 篇 | 依赖 `paper_level` 填报完整度，跨期对比须同步核查各期 `paper_level` 非空覆盖率。 |
| `research.paper_a_class_share_labeled` | A 类论文占比（已定级口径） | `COUNT(DISTINCT paper_id) FILTER (WHERE paper_level IN ('A+', 'A', 'A-'))::numeric / NULLIF(COUNT(DISTINCT paper_id) FILTER (WHERE paper_level IS NOT NULL), 0)` | `ratio` | 论文实体级 | `published_at` | 比例（%） | 必须区分「已定级口径」与「全量论文口径（分母为全部论文）」，汇报时同步披露定级覆盖率。 |
| `research.paper_top_index_count` | 核心索引论文篇数（CSSCI/SSCI/SCI） | `COUNT(DISTINCT paper_id) FILTER (WHERE indexing_category IN ('CSSCI', 'SSCI', 'SCI'))` | `count_distinct` | 论文实体级 | `published_at` | 篇 | 对比时须锁定一致的索引集合并披露同期 `indexing_category` 非空覆盖率。 |
| `research.paper_international_index_share` | 国际索引（SSCI/SCI/A&HCI）占比（已标注口径） | `COUNT(DISTINCT paper_id) FILTER (WHERE indexing_category IN ('SSCI', 'SCI', 'A&HCI'))::numeric / NULLIF(COUNT(DISTINCT paper_id) FILTER (WHERE indexing_category IS NOT NULL), 0)` | `ratio` | 论文实体级 | `published_at` | 比例（%） | 须同步披露该期 `indexing_category` 非空覆盖率，防止不同时期收录字段回填率差异造成假性变化。 |
| `research.paper_journal_diversity` | 覆盖期刊种数 | `COUNT(DISTINCT NULLIF(btrim(journal_name), ''))` | `count_distinct` | 期刊级 | `published_at` | 种 | 反映发文刊物的广度与分散度。 |

### 3.2 指标分析含义、常见解读、异常情况与推荐维度

- **`research.paper_count`（论文发表篇数）与 `research.paper_participation_count`（作者参与人次）**
  - **分析含义**：前者衡量学校净学术产出规模，后者衡量教师科研参与广度与校内协作强度。
  - **常见解读**：当“参与人次增速 > 论文篇数增速”时，说明校内跨团队/师生联合署名合作度在提升。
  - **异常情况**：须排查最新月/季尚未收齐入库、未来预发表记录混入以及历史系统切换导致的年际低谷断点。
  - **推荐分析维度**：`published_at`（年/季/月）、`paper_level`、`indexing_category`、`journal_name`、`author_order`、`affiliated_research_institution_name`。
- **`research.paper_a_class_share_labeled`（A 类论文占比）与 `research.paper_top_index_count`（核心索引论文篇数）**
  - **分析含义**：衡量科研产出的质量升级趋势（区分“量增”与“质升”）。
  - **常见解读**：总发文量稳中有降但 A 类及核心索引占比持续上升，通常反映学术评价导向向高质量期刊聚焦。
  - **异常情况**：`paper_level` 与 `indexing_category` 存在空值率跨期变化，对比质量占比前务必先核查各期非空覆盖率是否可比。
  - **推荐分析维度**：`published_at`（年/季）、`paper_level`、`indexing_category`、`affiliated_research_institution_name`。

---

## 4. 对比类指标与算法规范

论文场景按发表时间具备良好的连续性，重点支持以下 6 类对比指标与算法：

| 对比指标语义键 | 业务名称 | 计算公式 | 适用时间粒度与口径说明 |
|---|---|---|---|
| `research.paper_count_mom_rate` | 论文发表篇数环比增长率（MoM / QoQ） | `(本期去重论文数 - 上一相邻期去重论文数)::numeric / NULLIF(上一相邻期去重论文数, 0)` | 必须先按月或季使用 `WITH RECURSIVE` 构造连续日历网格补 0，且各期严格按 `COUNT(DISTINCT paper_id)` 聚合后计算 `LAG(..., 1)`；默认排除 `published_at > CURRENT_DATE` 的超前记录。 |
| `research.paper_count_yoy_rate` | 论文发表篇数同比增长率（YoY） | `(本期去重论文数 - 去年同期去重论文数)::numeric / NULLIF(去年同期去重论文数, 0)` | 支持年度对比及月度/季度同期同比（`LAG(..., 12)` / `LAG(..., 4)`），消除期刊年初/年底集中出刊的季节性。 |
| `research.paper_count_ytd_yoy_rate` | 年初至今论文发表累计同比（YTD YoY） | `(本年1月1日至截止日论文数 - 上年同期1月1日至同月同日论文数)::numeric / NULLIF(上年同期论文数, 0)` | 评估最新未完结年份进展时**强制优先采用 YTD 同比**，避免将未满一年的产出与上年全年比较。 |
| `research.paper_count_ttm_yoy_rate` | 滚动 12 个月发文量同比（TTM YoY） | `(近12个月累计去重论文数 - 前12个月累计去重论文数)::numeric / NULLIF(前12个月论文数, 0)` | 平滑月度出刊波动，反映最近一整年的真实发文动能趋势。 |
| `research.paper_quality_share_change_pp` | A 类 / 核心索引论文占比变化（百分点 pp） | `(本期占比 - 对比期占比) * 100` | 衡量高水平论文质量结构升级幅度（单位：百分点 pp），同步输出定级/收录字段覆盖率的变化以核查可比性。 |
| `research.paper_journal_top_concentration` | 高频期刊集中度（TopN 期刊发文占比） | `SUM(TopN 期刊论文数) / NULLIF(全校论文数, 0)` | 用于监测发文是否过度集中于少数刊物，支持跨年对比集中度变化（pp）。 |

### 标准 PostgreSQL 对比查询算法范式（动态窗口）

**范式 A：近 24 个月论文发表篇数与 A 类论文——月度环比（MoM）、同期同比（YoY）及质量占比变化（pp）**

```sql
WITH RECURSIVE bounds AS (
  SELECT
    (date_trunc('month', LEAST(MAX(published_at), CURRENT_DATE)) - INTERVAL '23 months')::date AS min_m,
    date_trunc('month', LEAST(MAX(published_at), CURRENT_DATE))::date AS max_m
  FROM reporting.vw_research_papers
  WHERE published_at IS NOT NULL
    AND published_at <= CURRENT_DATE
),
calendar AS (
  SELECT min_m AS month_start, max_m FROM bounds
  UNION ALL
  SELECT (month_start + INTERVAL '1 month')::date, max_m
  FROM calendar
  WHERE (month_start + INTERVAL '1 month')::date <= max_m
),
agg AS (
  SELECT
    date_trunc('month', p.published_at)::date AS month_start,
    COUNT(DISTINCT p.paper_id) AS paper_count,
    COUNT(*) AS participation_count,
    COUNT(DISTINCT p.paper_id) FILTER (WHERE p.paper_level IS NOT NULL) AS leveled_paper_count,
    COUNT(DISTINCT p.paper_id) FILTER (WHERE p.paper_level IN ('A+', 'A', 'A-')) AS a_class_paper_count
  FROM reporting.vw_research_papers p
  CROSS JOIN bounds b
  WHERE p.published_at >= b.min_m
    AND p.published_at <= CURRENT_DATE
  GROUP BY 1
),
series AS (
  SELECT
    c.month_start,
    to_char(c.month_start, 'YYYY-MM') AS month_label,
    COALESCE(a.paper_count, 0) AS paper_count,
    COALESCE(a.participation_count, 0) AS participation_count,
    COALESCE(a.leveled_paper_count, 0) AS leveled_paper_count,
    COALESCE(a.a_class_paper_count, 0) AS a_class_paper_count,
    COALESCE(a.a_class_paper_count, 0)::numeric / NULLIF(COALESCE(a.leveled_paper_count, 0), 0) AS a_share_labeled
  FROM calendar c
  LEFT JOIN agg a ON a.month_start = c.month_start
)
SELECT
  month_label,
  paper_count,
  participation_count,
  ROUND(participation_count::numeric / NULLIF(paper_count, 0), 2) AS coauthorship_index,
  paper_count - LAG(paper_count, 1) OVER (ORDER BY month_start) AS mom_diff,
  ROUND(
    (paper_count - LAG(paper_count, 1) OVER (ORDER BY month_start))::numeric
    / NULLIF(LAG(paper_count, 1) OVER (ORDER BY month_start), 0) * 100,
    2
  ) AS mom_growth_pct,
  ROUND(
    (paper_count - LAG(paper_count, 12) OVER (ORDER BY month_start))::numeric
    / NULLIF(LAG(paper_count, 12) OVER (ORDER BY month_start), 0) * 100,
    2
  ) AS yoy_growth_pct,
  a_class_paper_count,
  ROUND(leveled_paper_count::numeric / NULLIF(paper_count, 0) * 100, 2) AS level_coverage_pct,
  ROUND(a_share_labeled * 100, 2) AS a_share_labeled_pct,
  ROUND((a_share_labeled - LAG(a_share_labeled, 1) OVER (ORDER BY month_start)) * 100, 2) AS a_share_mom_pp
FROM series
ORDER BY month_start;
```

**范式 B：最新年份年初至今累计同比（YTD YoY）与合作度/第一作者率对比**

```sql
WITH cutoff AS (
  SELECT LEAST(MAX(published_at), CURRENT_DATE)::date AS cutoff_date
  FROM reporting.vw_research_papers
  WHERE published_at IS NOT NULL
    AND published_at <= CURRENT_DATE
),
ytd AS (
  SELECT
    EXTRACT(YEAR FROM p.published_at)::int AS pub_year,
    COUNT(DISTINCT p.paper_id) AS paper_count,
    COUNT(*) AS participation_count,
    COUNT(DISTINCT p.employee_no) AS active_authors,
    COUNT(DISTINCT p.paper_id) FILTER (WHERE p.author_order = 1) AS first_author_papers,
    COUNT(DISTINCT p.paper_id) FILTER (WHERE p.paper_level IN ('A+', 'A', 'A-')) AS a_class_papers
  FROM reporting.vw_research_papers p
  CROSS JOIN cutoff c
  WHERE EXTRACT(YEAR FROM p.published_at)::int IN (
          EXTRACT(YEAR FROM c.cutoff_date)::int,
          EXTRACT(YEAR FROM c.cutoff_date)::int - 1
        )
    AND to_char(p.published_at, 'MM-DD') <= to_char(c.cutoff_date, 'MM-DD')
  GROUP BY 1
)
SELECT
  pub_year,
  paper_count,
  ROUND(
    (paper_count - LAG(paper_count, 1) OVER (ORDER BY pub_year))::numeric
    / NULLIF(LAG(paper_count, 1) OVER (ORDER BY pub_year), 0) * 100,
    2
  ) AS ytd_yoy_growth_pct,
  participation_count,
  active_authors,
  ROUND(participation_count::numeric / NULLIF(paper_count, 0), 2) AS coauthorship_index,
  ROUND(first_author_papers::numeric / NULLIF(paper_count, 0) * 100, 2) AS first_author_rate_pct,
  a_class_papers
FROM ytd
ORDER BY pub_year;
```

---

## 5. 结果分析与口径护栏规则

### 5.1 计算卫生（`calculation_hygiene`）
- 任何论文数量、A 类论文数、收录论文数、刊物分布统计必须使用 `COUNT(DISTINCT paper_id)`，严禁用 `COUNT(*)` 充当论文篇数。
- `author_order` 为数值型，筛选第一作者用 `author_order = 1`。
- `paper_level` 枚举写法为 `其它`（不是 `其他`），`indexing_category` 枚举写法为 `其他`（不是 `其它`），精准过滤时不可混淆字形。
- 比率、同比、环比统一使用 `NULLIF(..., 0)` 保护；连续月/季网格使用 `WITH RECURSIVE` CTE 生成（勿用 `generate_series()` 表函数）。

### 5.2 口径护栏（`caliber_guardrail`）
- **论文数 vs 参与人次**：结果中必须明确区分“论文篇数（按 `paper_id` 去重）”与“教师参与人次（按行计数）”。
- **空值不等于低级别或未收录**：`paper_level` 和 `indexing_category` 的空值不得归为“其它/其他”或“普通期刊”；汇报占比时必须注明是「已标注口径」还是「全量口径」并给出同期非空覆盖率。
- **挂靠机构标志**：`affiliated_research_institution_flag` 为 `NULL` 表示未填报，不等同于未挂靠（`'0'`）。

### 5.3 异常核查（`anomaly_check`）
- **超前预发表日期与未完结期末**：统计历史年度或近期环比时应默认限定 `published_at <= CURRENT_DATE`，并核查最新月/季是否因尚未收齐入库而偏低。
- **历史数据覆盖断点**：跨多年长周期同比出现异常低谷或骤增时，须先核查是否存在历史系统迁移或同步口径切换。
- **定级/收录覆盖率漂移**：若 A 类论文占比或核心索引占比突然大幅波动，首先核查同期字段非空覆盖率是否发生跃迁。

### 5.4 跨场景边界（`cross_scene_boundary`）
- 本场景没有二级学院（`affiliated_unit`）字段，不提供论文引用频次、影响因子、JCR 分区、DOI 或通讯作者标记；不得根据期刊名或作者姓名臆测院系归属。

---

## 6. 跨场景分析线索（候选契约）

| 关联目标场景 | 候选映射字段（本场景 -> 目标场景） | 业务映射依据 | 时间与粒度对齐条件 | 允许分析 | 禁止推断 |
|---|---|---|---|---|---|
| 科研机构（`vw_research_institutions`） | `affiliated_research_institution_name` -> `institution_name` | 非空挂靠机构名称与科研机构表机构名称口径一致。 | 机构表可能存在同名多级别记录，跨场景汇总前须先按 `institution_name` 去重，并在“已标注挂靠”子集口径下同步披露挂靠标志覆盖率。 | 对比已标注挂靠不同科研机构的发文规模与高水平论文结构。 | 不得将未填报挂靠标志的论文视为“非科研机构产出”。 |
| 项目与经费 / 著作 / 获奖 / 社会服务 | `employee_no` -> `project_leader_employee_no` / `employee_no` | 教职工号为全科研领域最稳定的人员关联线索。 | 各场景时间语义不同（发表时间 vs 立项时间 vs 获奖日期），仅允许按同一教职工号在统一时间窗口下分别聚合后做人员多维科研画像对比。 | 构建学者多维综合科研档案（项目、论文、著作、获奖、社会服务）。 | 不得自动认定某篇论文由某具体项目资助或直接获得了某项科研奖。 |

---

## 7. 查询能力与业务边界

- **适合回答**：学校、学者、期刊、科研机构的论文发表篇数与参与人次趋势（月度/季度环比、年度/同期同比、YTD 同比、TTM 同比）；第一作者主导率与校内合作度；A 类/B 类/C 类及 CSSCI/SSCI/SCI 等收录结构与占比变化（pp）；高产学者与高频刊物排行及集中度。
- **不能回答**：按二级学院统计的论文产出（视图无院系字段）；论文通讯作者认定、影响因子、被引次数、中科院/JCR 分区与全文内容；校外合作作者信息与论文-项目资助对应关系。
