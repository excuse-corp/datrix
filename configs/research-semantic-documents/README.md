# 科研方向业务语义文档索引与指标算法总览

本目录存放科研方向 6 个 AskData 场景的**业务语义文档**（`business_semantics_md`），与 `/root/datrix/configs/research-data-dictionaries/` 中的 6 份数据字典一一对应，共同构成各场景的完整语义配置。文档仅沉淀**业务口径、实体关系、指标算法与护栏规则**，不固化随同步变化的静态统计数值。

## 1. 场景与文档映射总表

建议在 AskData 场景配置中将以下 6 个场景的所属业务领域（`domain_id`）统一设置为 `research`，数据源统一绑定 `dataman_data`。

| 场景名称 | 绑定查询视图 | 数据字典（`research-data-dictionaries/`） | 业务语义文档（本目录） | 核心主粒度 | 推荐时间依据 |
|---|---|---|---|---|---|
| 项目与经费 | `reporting.vw_research_project_funding` | `research_project_funding.md` | [research_project_funding.semantic.md](research_project_funding.semantic.md) | 1 行 = 1 科研项目（含累计到账汇总） | `project_approved_at`（立项时间） |
| 科研机构 | `reporting.vw_research_institutions` | `research_institutions.md` | [research_institutions.semantic.md](research_institutions.semantic.md) | 1 行 = 1 科研机构备案记录 | `established_at`（成立日期） |
| 论文 | `reporting.vw_research_papers` | `research_papers.md` | [research_papers.semantic.md](research_papers.semantic.md) | 双粒度：参与记录行 vs `paper_id` 论文实体 | `published_at`（发表出版时间） |
| 获奖 | `reporting.vw_research_awards` | `research_awards.md` | [research_awards.semantic.md](research_awards.semantic.md) | 1 行 = 1 获奖记录 | `awarded_at`（获奖日期） |
| 著作 | `reporting.vw_research_books` | `research_books.md` | [research_books.semantic.md](research_books.semantic.md) | 双粒度：参与记录行 vs `book_id` 著作实体 | `published_at`（出版时间） |
| 社会服务 | `reporting.vw_research_social_service` | `research_social_service.md` | [research_social_service.semantic.md](research_social_service.semantic.md) | 1 行 = 1 社会服务成果提交记录 | `submitted_at`（提交时间） |

---

## 2. 统一对比指标与算法体系

6 份语义文档均围绕 PostgreSQL 只读查询约束（允许 `WITH` / `WITH RECURSIVE` CTE、窗口函数、`NULLIF`、`COUNT(DISTINCT ...)`，禁止 `SELECT *` 与 `generate_series()` 等会被 AST 门禁视为未绑定表的表函数）设计了动态时间窗口的对比指标与算法：

1. **连续周期环比（MoM / QoQ）**：统一通过 `WITH RECURSIVE` CTE 生成连续月度/季度日历网格并补 0，再使用 `LAG(..., 1) OVER (ORDER BY period)` 与 `NULLIF(prev_val, 0)` 计算环比增量与环比增长率，防止空窗月份/季度导致跳期错位或除零报错，同时 100% 通过 AskData 只读 SQL AST 安全门禁。
2. **同期同比（YoY）与年初至今累计同比（YTD YoY）**：年度/同季/同月采用 `LAG(..., 1/4/12)` 消除高校立项与出版季节性；面对最新未完结自然年，强制采用按截止月日（`to_char(dt, 'MM-DD') <= cutoff_mmdd`）对齐的 **YTD 同比**，避免假性下跌。
3. **滚动周期对比（TTM YoY / Rolling 3-Year）**：
   - 论文场景引入 **滚动 12 个月同比（TTM YoY）** 平滑单月出刊波动；
   - 获奖场景针对 2–3 年评奖「大小年」周期引入 **滚动 3 年窗口对比（Rolling 3Y）**。
4. **存量与流量双视角对比**：科研机构场景同时计算 **新增机构环比/同比** 与 **期末累计存量环比/同比增速**，解决低频批复基数小导致的环比剧烈波动问题。
5. **结构占比变化（百分点 pp）与标杆/集中度对比**：统一以 `(本期占比 - 对比期占比) * 100` 衡量结构变迁（单位 `pp`，区别于增长率 `%`），并提供 TopN 集中度占比、相对全校均值倍比及双口径占比（已标注口径 vs 全量口径）算法。

---

## 3. 在 AskData 平台中使用说明

- **通过前端界面配置**：在 AskData 场景新建/编辑表单（`SceneEditorForm`）中，左侧「数据字典」上传 `configs/research-data-dictionaries/` 对应 `.md`，右侧「业务语义文档」上传本目录对应 `.semantic.md`，将「所属业务领域」填写为 `research`，保存并校验激活即可。
- **本体抽取友好设计**：所有核心指标均在语义文档中明确提供了 `semantic_key`、计算公式、统计粒度、时间依据、单位、可比性条件、分析含义、异常情况与推荐维度，并按 `calculation_hygiene`、`caliber_guardrail`、`anomaly_check`、`cross_scene_boundary` 组织结果分析规则，便于系统后续一键抽取高质量的科研领域全局业务本体。
