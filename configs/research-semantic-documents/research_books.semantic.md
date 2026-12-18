# 著作场景业务语义说明

- **绑定视图**：`reporting.vw_research_books`（数据源：`dataman_data`）
- **底层来源**：`sync.kyxt_kyzz_znws`（科研著作同步表）
- **建议领域标识（`domain_id`）**：`research`
- **主业务对象**：科研著作（实体级）及教职工著作作者参与记录（参与级）

---

## 1. 业务范围与数据粒度

- **双粒度结构（核心前提）**：
  - **物理行粒度（作者参与级）**：每行代表 **1 条著作作者参与记录**（唯一标识 `participation_record_id`），同一部著作的多位校内合著者分别占据多行。
  - **业务主对象粒度（著作实体级）**：同一部著作共享唯一 `book_id`。
- **去重铁律（数量与字数均适用！）**：
  - 统计“**出版著作部数**”必须按 **`COUNT(DISTINCT book_id)`** 去重。
  - 统计“**教师著作参与人次**”按 **`COUNT(*)`** 或 `COUNT(DISTINCT participation_record_id)`。
  - **统计“著作总字数 / 部均字数 / 中位字数”必须先按 `book_id` 去重后再聚合**：在多作者合著记录中，同一 `book_id` 下的各作者行重复存储全书总字数 `word_count`，直接对明细行 `SUM(word_count)` 会造成字数成倍重复累加。
- **时间维度与边界说明**：
  - 出版时间 `published_at`（`date`）为本场景主时间依据；无法解析为有效日期的源记录该字段为 `NULL`。
  - 跨年对比须核查最新自然年是否未完结（未完结时改用 YTD 同期同比），并排除超前于统计截止日的异常日期。
- **空值与数据质量口径提醒**：
  - `important_publisher_flag`（是否重要出版社）与 `school_signature`（学校署名）在早期历史记录中存在大面积未采集空值，**严禁将 `NULL` 解释为“非重要出版社”或“非第一单位”**，做质量占比对比时须区分「已标注口径」与「全量口径」并同步披露标注覆盖率。
  - `word_count` 存在 `0` 值（未填报）以及疑似“万字”与“字”混杂录入的极端高值，视图未换算单位；分析字数时须排除 `word_count <= 0`、提示异常大值，并优先采用去重后的中位数（`percentile_cont(0.5)`）。
  - **无作者姓名列**：本视图仅提供教职工号 `employee_no`，不提供作者姓名。

---

## 2. 业务对象与核心字段语义

### 2.1 核心业务实体与绑定字段

| 业务实体 | 同义称呼（aliases） | 核心绑定字段（bound_fields） | 说明 |
|---|---|---|---|
| 科研著作 | 学术著作、专著、编著、译著、教材、出版物 | `book_id`, `book_title`, `book_category`, `book_category_code`, `category_code`, `published_at`, `word_count`, `school_signature` | 著作实体对象，按 `book_id` 唯一标识。 |
| 著作作者参与 | 著作作者、第一作者、主编、参编教师 | `participation_record_id`, `employee_no`, `author_order` | 标识教职工参与著作的署名位次（无姓名列，按职工号识别）。 |
| 出版单位 | 出版社、重要出版社 | `publisher_name`, `important_publisher_flag` | 记录出版机构名称及是否属于重要出版社。 |
| 所属单位 | 归属学院、二级学院、作者单位 | `affiliated_unit` | 支持二级学院维度著作产出统计（允许少量空值）。 |

### 2.2 关键字段语义、枚举与消歧规则

- **`book_category`（著作类别）**：常见业务枚举为 `专著`、`编著`、`译著`、`教材`、`工具书`、`论文集`、`电子出版物`。
- **`important_publisher_flag`（是否为重要出版社）**：**数值型（`numeric`）**，取值为 `1`（重要出版社）、`0`（非重要出版社）或 `NULL`（未标注）。筛选重要出版社使用 `important_publisher_flag = 1`。
- **`school_signature`（学校署名）**：常见取值为 `第一单位`、`非第一单位` 或 `NULL`（未标注）。
- **`author_order`（作者排序）**：字符串型数字编码（如 `'1'`、`'2'`、`'3'`），筛选第一作者使用 `btrim(author_order) = '1'`。

---

## 3. 核心基础指标与派生指标口径

### 3.1 指标定义总表

| 指标语义键（`semantic_key`） | 业务名称 | 计算口径与公式 | 聚合方式 | 统计粒度 | 时间依据 | 单位 | 可比性条件 |
|---|---|---|---|---|---|---|---|
| `research.book_count` | 著作出版部数 | `COUNT(DISTINCT book_id)` | `count_distinct` | 著作实体级 | `published_at` | 部 | 跨期同比/环比须统一时间周期长度；未完结年度改用 YTD 同比。 |
| `research.book_participation_count` | 著作作者参与人次 | `COUNT(*)`（即 `COUNT(DISTINCT participation_record_id)`） | `count` | 作者参与级 | `published_at` | 人次 | 同一著作多人合著按人次计，不得与著作部数混淆。 |
| `research.book_active_author_count` | 活跃著书教师人数 | `COUNT(DISTINCT employee_no)`（过滤非空） | `count_distinct` | 人员级 | `published_at` | 人 | 跨期活跃人数不可直接累加；视图无姓名，以职工号标识。 |
| `research.book_monograph_count` | 学术专著部数 | `COUNT(DISTINCT book_id) FILTER (WHERE book_category = '专著')` | `count_distinct` | 著作实体级 | `published_at` | 部 | 衡量原创学术专著产出规模（区分于编著、教材、译著）。 |
| `research.book_monograph_share` | 学术专著占比 | `COUNT(DISTINCT book_id) FILTER (WHERE book_category = '专著')::numeric / NULLIF(COUNT(DISTINCT book_id), 0)` | `ratio` | 著作实体级 | `published_at` | 比例（%） | 分子分母均按 `book_id` 去重。 |
| `research.book_important_publisher_count` | 重要出版社著作部数 | `COUNT(DISTINCT book_id) FILTER (WHERE important_publisher_flag = 1)` | `count_distinct` | 著作实体级 | `published_at` | 部 | 仅统计明确标注 `important_publisher_flag = 1` 的著作。 |
| `research.book_important_publisher_rate` | 重要出版社占比（已标注口径） | `COUNT(DISTINCT book_id) FILTER (WHERE important_publisher_flag = 1)::numeric / NULLIF(COUNT(DISTINCT book_id) FILTER (WHERE important_publisher_flag IS NOT NULL), 0)` | `ratio` | 著作实体级 | `published_at` | 比例（%） | **跨期对比须排除空值并同步披露标注覆盖率**，防止历史未采集期空值扭曲占比。 |
| `research.book_first_unit_rate` | 学校第一单位署名率（已标注口径） | `COUNT(DISTINCT book_id) FILTER (WHERE school_signature = '第一单位')::numeric / NULLIF(COUNT(DISTINCT book_id) FILTER (WHERE school_signature IS NOT NULL), 0)` | `ratio` | 著作实体级 | `published_at` | 比例（%） | 排除空值并同步披露 `school_signature` 非空覆盖率。 |
| `research.book_first_author_rate` | 第一作者主导率 | `COUNT(DISTINCT book_id) FILTER (WHERE btrim(author_order) = '1')::numeric / NULLIF(COUNT(DISTINCT book_id), 0)` | `ratio` | 著作实体级 | `published_at` | 比例（%） | 分子分母均按 `book_id` 去重。 |
| `research.book_coauthorship_index` | 校内合著合作度 | `COUNT(*)::numeric / NULLIF(COUNT(DISTINCT book_id), 0)` | `ratio` | 著作实体级 | `published_at` | 人/部 | 教材、编著与专著合著特征差异明显，建议按 `book_category` 分组对比。 |
| `research.book_median_word_count_dedup` | 去重著作中位字数（有效非零口径） | 先按 `book_id` 去重取 `MAX(word_count)`，排除 `word_count <= 0` 后计算 `percentile_cont(0.5)` | `median` | 著作实体级 | `published_at` | 源口径字数 | **强制先按 `book_id` 去重且排除 0 值**；因源数据可能存在“万字/字”单位混杂极值，中位数远比算术均值稳健，不得对明细行直接求 `SUM`。 |

### 3.2 指标分析含义、常见解读、异常情况与推荐维度

- **`research.book_count`（著作出版部数）与 `research.book_monograph_share`（学术专著占比）**
  - **分析含义**：衡量学校学术著作总产出规模及原创专著结构质量。
  - **常见解读**：专著代表系统性原创学术成果，编著与教材多体现教学沉淀与团队协作；专著占比变化反映出版结构演进。
  - **异常情况**：出版社常存在年底集中出书的季节性，且历史个别年份可能受集中结项或补录影响形成基数高峰。
  - **推荐分析维度**：`published_at`（年/季/月）、`book_category`、`affiliated_unit`、`publisher_name`、`important_publisher_flag`、`school_signature`。
- **`research.book_important_publisher_rate`（重要出版社占比）与 `research.book_median_word_count_dedup`（去重中位字数）**
  - **分析含义**：前者衡量出版载体权威度，后者反映单部著作体量。
  - **常见解读**：结合重要出版社占比与第一单位署名率，可评估学校高端出版渠道的自主学术影响力。
  - **异常情况**：早期未采集 `important_publisher_flag` 的历史记录若纳入分母会导致占比骤降；`word_count` 若混入按“字”录入的大值会显著拉高算术均值，须同步检查异常高值部数。
  - **推荐分析维度**：`affiliated_unit`、`book_category`、`published_at`（标注覆盖完整时期）。

---

## 4. 对比类指标与算法规范

本场景按出版时间 `published_at` 与去重著作实体粒度，制定以下 6 类对比指标与算法：

| 对比指标语义键 | 业务名称 | 计算公式 | 适用时间粒度与口径说明 |
|---|---|---|---|
| `research.book_count_qoq_rate` | 著作出版部数季度环比（QoQ） | `(本季去重著作数 - 上季去重著作数)::numeric / NULLIF(上季去重著作数, 0)` | 必须按 `COUNT(DISTINCT book_id)` 聚合后，在 `WITH RECURSIVE` 生成的连续季度日历网格上用 `LAG(..., 1)` 计算环比增速及环比增量。月度环比（MoM）同理。 |
| `research.book_count_yoy_rate` | 著作出版部数同比增长率（YoY） | `(本期去重著作数 - 去年同期去重著作数)::numeric / NULLIF(去年同期去重著作数, 0)` | 支持年度对比与同季/同月对比（`LAG(..., 4)` / `LAG(..., 12)`），消除出版社年底集中出书的季节性波动。 |
| `research.book_count_ytd_yoy_rate` | 年初至今著作出版累计同比（YTD YoY） | `(本年1月1日至截止日著作数 - 上年同期1月1日至同月同日著作数)::numeric / NULLIF(上年同期著作数, 0)` | **评估最新未完结年份时强制采用 YTD 同比**，按数据最新有效出版日对齐两年同窗口。 |
| `research.book_monograph_share_change_pp` | 专著占比变化（百分点 pp） | `(本期专著占比 - 对比期专著占比) * 100` | 衡量专著、编著、译著、教材的结构变迁（单位：百分点 pp）。 |
| `research.book_important_pub_rate_change_pp` | 重要出版社占比变化（百分点 pp） | `(本期已标注重要出版社占比 - 对比期已标注重要出版社占比) * 100` | 须在标注覆盖率可比的时期内对比出版质量变化（单位：百分点 pp），同步输出各期标注率。 |
| `research.book_publisher_top_concentration` | 头部出版社集中度（TopN 占比） | `SUM(TopN 出版社去重著作数) / NULLIF(总去重著作数, 0)` | 监测著作出版在核心出版社的集聚程度及跨期变化。 |

### 标准 PostgreSQL 对比查询算法范式（动态窗口）

**范式 A：近 4 年著作去重部数、专著占比与重要出版社占比——季度环比（QoQ）与同比（YoY）**

```sql
WITH RECURSIVE bounds AS (
  SELECT
    (date_trunc('quarter', LEAST(MAX(published_at), CURRENT_DATE)) - INTERVAL '3 years')::date AS min_qtr,
    date_trunc('quarter', LEAST(MAX(published_at), CURRENT_DATE))::date AS max_qtr
  FROM reporting.vw_research_books
  WHERE published_at IS NOT NULL
    AND published_at <= CURRENT_DATE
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
    date_trunc('quarter', b.published_at)::date AS qtr_start,
    COUNT(DISTINCT b.book_id) AS book_count,
    COUNT(*) AS participation_count,
    COUNT(DISTINCT b.book_id) FILTER (WHERE b.book_category = '专著') AS monograph_count,
    COUNT(DISTINCT b.book_id) FILTER (WHERE b.important_publisher_flag = 1) AS important_pub_books,
    COUNT(DISTINCT b.book_id) FILTER (WHERE b.important_publisher_flag IS NOT NULL) AS labeled_pub_books
  FROM reporting.vw_research_books b
  CROSS JOIN bounds bd
  WHERE b.published_at >= bd.min_qtr
    AND b.published_at <= CURRENT_DATE
  GROUP BY 1
),
series AS (
  SELECT
    c.qtr_start,
    to_char(c.qtr_start, 'YYYY-"Q"Q') AS quarter_label,
    COALESCE(a.book_count, 0) AS book_count,
    COALESCE(a.participation_count, 0) AS participation_count,
    COALESCE(a.monograph_count, 0) AS monograph_count,
    COALESCE(a.labeled_pub_books, 0) AS labeled_pub_books,
    COALESCE(a.monograph_count, 0)::numeric / NULLIF(COALESCE(a.book_count, 0), 0) AS monograph_share,
    COALESCE(a.important_pub_books, 0)::numeric / NULLIF(COALESCE(a.labeled_pub_books, 0), 0) AS important_pub_rate
  FROM calendar c
  LEFT JOIN agg a ON a.qtr_start = c.qtr_start
)
SELECT
  quarter_label,
  book_count,
  participation_count,
  book_count - LAG(book_count, 1) OVER (ORDER BY qtr_start) AS qoq_diff,
  ROUND(
    (book_count - LAG(book_count, 1) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(book_count, 1) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS qoq_growth_pct,
  ROUND(
    (book_count - LAG(book_count, 4) OVER (ORDER BY qtr_start))::numeric
    / NULLIF(LAG(book_count, 4) OVER (ORDER BY qtr_start), 0) * 100,
    2
  ) AS yoy_growth_pct,
  ROUND(monograph_share * 100, 2) AS monograph_share_pct,
  ROUND((monograph_share - LAG(monograph_share, 1) OVER (ORDER BY qtr_start)) * 100, 2) AS monograph_share_qoq_pp,
  ROUND(labeled_pub_books::numeric / NULLIF(book_count, 0) * 100, 2) AS important_pub_coverage_pct,
  ROUND(important_pub_rate * 100, 2) AS important_pub_rate_pct,
  ROUND((important_pub_rate - LAG(important_pub_rate, 4) OVER (ORDER BY qtr_start)) * 100, 2) AS important_pub_yoy_pp
FROM series
ORDER BY qtr_start;
```

**范式 B：近 5 个完整年度按 `book_id` 去重计算各著作类别的部数、合作度、中位字数及年度同比**

```sql
WITH cutoff AS (
  SELECT (EXTRACT(YEAR FROM CURRENT_DATE)::int - 1) AS last_full_yr
),
book_dedup AS (
  SELECT
    b.book_id,
    EXTRACT(YEAR FROM MIN(b.published_at))::int AS pub_year,
    MAX(b.book_category) AS book_category,
    MAX(b.word_count) AS book_word_count,
    COUNT(*) AS author_rows
  FROM reporting.vw_research_books b
  CROSS JOIN cutoff c
  WHERE b.published_at IS NOT NULL
    AND EXTRACT(YEAR FROM b.published_at)::int BETWEEN c.last_full_yr - 4 AND c.last_full_yr
  GROUP BY b.book_id
),
cat_yearly AS (
  SELECT
    pub_year,
    book_category,
    COUNT(DISTINCT book_id) AS book_count,
    SUM(author_rows) AS participation_count,
    ROUND(SUM(author_rows)::numeric / NULLIF(COUNT(DISTINCT book_id), 0), 2) AS coauthorship_index,
    percentile_cont(0.5) WITHIN GROUP (ORDER BY book_word_count) FILTER (
      WHERE book_word_count > 0 AND book_word_count <= 500
    ) AS median_wc_standard_range,
    COUNT(*) FILTER (WHERE book_word_count > 500) AS high_wc_outlier_books
  FROM book_dedup
  GROUP BY 1, 2
)
SELECT
  pub_year,
  book_category,
  book_count,
  ROUND(
    (book_count - LAG(book_count, 1) OVER (PARTITION BY book_category ORDER BY pub_year))::numeric
    / NULLIF(LAG(book_count, 1) OVER (PARTITION BY book_category ORDER BY pub_year), 0) * 100,
    2
  ) AS yoy_growth_pct,
  participation_count,
  coauthorship_index,
  ROUND(median_wc_standard_range::numeric, 2) AS median_word_count,
  high_wc_outlier_books
FROM cat_yearly
ORDER BY pub_year, book_count DESC;
```

---

## 5. 结果分析与口径护栏规则

### 5.1 计算卫生（`calculation_hygiene`）
- 统计著作数必须用 `COUNT(DISTINCT book_id)`；统计总字数或平均/中位字数**必须先按 `book_id` 去重**，严禁直接对明细行 `SUM(word_count)`。
- `important_publisher_flag` 为数值型，筛选重要出版社用 `important_publisher_flag = 1`；`author_order` 为文本型，筛选第一作者用 `btrim(author_order) = '1'`。
- 所有比率、环比、同比均用 `NULLIF(..., 0)` 保护；连续周期环比使用 `WITH RECURSIVE` CTE 构造日历网格补 0（勿使用 `generate_series()` 表函数）。

### 5.2 口径护栏（`caliber_guardrail`）
- **著作部数 vs 参与人次**：明确区分去重著作部数（`book_id`）与教师参与人次（行数），合著比例高的类别（如教材、编著）二者差异尤为显著。
- **重要出版社与学校署名空值**：`important_publisher_flag` 和 `school_signature` 为 `NULL` 不可视为“非重要出版社”或“非第一单位”；汇报占比时必须采用已标注口径并披露标注覆盖率。
- **字数单位不擅自换算**：视图不换算 `word_count` 单位，因可能同时存在 0 值与疑似“字”口径极端高值，汇报字数时必须说明口径、排除 0 值，并优先报告去重非零中位数及异常高值部数。

### 5.3 异常核查（`anomaly_check`）
- **历史采集断点核查**：若重要出版社占比或第一单位占比在某年份前后发生阶跃变化，先核查该年份前后的字段非空覆盖率，排除历史未采集空值干扰。
- **字数均值失真核查**：当部均字数显著偏离中位数时，立即核查是否混入按“字”填报的万级/十万级极端值。
- **未完结年度截断**：最新自然年未完结时，跨年同比必须采用 YTD 同期对齐窗口。

### 5.4 跨场景边界（`cross_scene_boundary`）
- 本场景无作者姓名字段、无 ISBN 号、无挂靠科研机构字段，不得在本表内凭职工号编造作者姓名。

---

## 6. 跨场景分析线索（候选契约）

| 关联目标场景 | 候选映射字段（本场景 -> 目标场景） | 业务映射依据 | 时间与粒度对齐条件 | 允许分析 | 禁止推断 |
|---|---|---|---|---|---|
| 论文 / 项目与经费 / 获奖 / 社会服务 | `employee_no` -> `employee_no` / `project_leader_employee_no` | 教职工号可跨场景关联学者综合产出。 | 著作与论文均为多作者参与粒度，需先在各场景分别按 `employee_no` + 统一时间窗口聚合后再对比。 | 分析著书学者在论文、项目、获奖等维度的综合科研表现。 | 不得自动断言某部著作系某个项目的结题成果或某项获奖的对应作品。 |
| 科研机构 / 获奖 / 社会服务 | `affiliated_unit` -> `affiliated_unit` | 均表示所属二级学院/单位。 | 需核对学院名称一致性并披露各表单位空值率。 | 对比各二级学院的著作、获奖、社会服务与科研机构分布。 | 不得忽略缺失单位记录对学院排名的影响。 |

---

## 7. 查询能力与业务边界

- **适合回答**：学校、各学院、各著作类别（专著/编著/译著/教材等）与各出版社的著作部数与参与人次趋势（月度/季度环比、年度/同期同比、YTD 同比）；专著占比、重要出版社占比与第一单位署名率变化（pp）；合著合作度、去重有效字数分布及头部出版社集中度；按教职工号查询个人著作参与统计。
- **不能回答**：按作者姓名直接检索（本视图无姓名列）；ISBN、版次、印数、稿费或资助项目来源；挂靠科研机构统计（本视图无科研机构字段）。
