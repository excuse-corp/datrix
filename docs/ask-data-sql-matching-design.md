# AskData SQL 文本匹配与重试机制：根因分析与架构优化方案

> **摘要**：本文档针对最新会话（`conv_id: f71e0f5b-438e-49d3-910f-ad7752e67037`）中 **`SQL 生成成功：科研获奖情况` 耗时 36.13 秒** 的现象进行复盘，结合生产库全量激活场景的实测字段审计，评估当前“关键词猜列类型 + 前置盲重试”机制的局限性，并给出更完备、抽象层级更合理的演进方案。

---

## 1. 线上案例复盘：为什么 `科研获奖情况` 用了 36.13 秒？

### 1.1 同会话 4 个场景 SQL 生成耗时对比

在本次会话中，4 个场景均使用 `Qwen3.8-27B-FP8`（`reasoning_effort="medium"`, `enable_thinking=True`），但只有 `科研获奖情况` 跑了 **2 轮完整 LLM SQL 生成**：

| 场景名称 | 场景 ID | LLM 生成轮次 | `sql_gen` 总耗时 | Reasoning / Completion Tokens | SQL 复杂度与备注 |
|---|---|---:|---:|---:|---|
| **科研获奖情况** | `scene_mxe0008d_nnbn57jx` | **2 轮** | **36.13s** | 第 1 轮 `1130 / 1584`（17.16s）<br>第 2 轮 `1366 / 1861`（18.96s） | 多指标条件聚合；**第 1 轮已通过校验，因 `retry_columns=1` 误触发重跑** |
| 科研著作 | `scene_mxh761p3_ij2w0nye` | 1 轮 | 21.73s | `1554 / 1886` | 多指标条件聚合 |
| 科研社会服务 | `scene_mxh7852m_t0tr9ch7` | 1 轮 | 17.63s | `1163 / 1491` | 多指标条件聚合 |
| 科研机构 | `scene_mxh5ipp9_vvu2vn35` | 1 轮 | 6.03s | `327 / 360` | 简单明细查询（15 行） |

可以看到：多指标条件聚合 SQL 在开启 `enable_thinking` 时，单轮推理约需 **17~22s**（约 75%~82% 的输出 token 消耗在思维链推理上）；`科研获奖情况` 因为额外触发了一轮完全不必要的重生成，耗时直接翻倍至 **36.13s**（而随后的 PostgreSQL 实际执行 `sql_exec` 仅耗时 **0.08s**）。

### 1.2 误触发链路还原

问题代码位于远端 `/root/datrix/packages/dbgpt-app/src/dbgpt_app/scene/ask_data/agents/scene_query_agent.py` 第 `175–238` 行与第 `380–469` 行：

```mermaid
sequenceDiagram
    participant Agent as "SceneQueryAgent.build_sql"
    participant LLM as "Qwen3.8-27B-FP8 (thinking)"
    participant AST as "QueryAstValidator"
    participant Narrow as "_narrow_text_equality_columns"

    Agent->>LLM: "Attempt 1: 生成科研获奖情况 SQL"
    LLM-->>Agent: "17.16s 返回合法 SQL (含 FILTER (WHERE award_level = '国家级奖'))"
    Agent->>AST: "validate(sql, snapshot)"
    AST-->>Agent: "validated = true (表/字段/只读契约全部合法)"
    Agent->>Narrow: "扫描 AST 中所有 exp.EQ (= 字面量)"
    Note over Narrow: "award_level 类型为 VARCHAR(600)，注释为 '获奖级别名称。'<br/>命中 _NATURAL_TEXT_COLUMN_HINTS 中的 '名称'<br/>且未命中 _STRUCTURED_COLUMN_HINTS（缺少 level/级别）"
    Narrow-->>Agent: "返回 narrow_columns = ['award_level']"
    Agent->>LLM: "Attempt 2: 附加 Retry Feedback 强制重生成"
    Note over LLM: "模型在思维链中困惑：文档明确写了枚举值，但反馈强制要求改 LIKE<br/>多耗费 1366 reasoning tokens"
    LLM-->>Agent: "18.96s 返回改写为 LIKE '%国家级%' 的 SQL"
```

对比两轮生成的 SQL 核心片段：

- **Attempt 1（17.16s，完全符合业务语义文档口径，却被拦截丢弃）**：
  ```sql
  SELECT
    COUNT(DISTINCT award_record_id) AS total_awards,
    COUNT(DISTINCT award_record_id) FILTER (WHERE award_level = '国家级奖') AS national_count,
    COUNT(DISTINCT award_record_id) FILTER (WHERE award_level = '省部级奖') AS provincial_count,
    ...
  FROM reporting.vw_research_awards
  WHERE affiliated_unit LIKE '%经济学院%'
    AND awarded_at >= '2023-01-01';
  ```
- **Attempt 2（18.96s，被强制改成 `LIKE`）**：
  ```sql
  SELECT
    COUNT(DISTINCT award_record_id) AS total_awards,
    COUNT(DISTINCT award_record_id) FILTER (WHERE award_level LIKE '%国家级%') AS national_level_count,
    COUNT(DISTINCT award_record_id) FILTER (WHERE award_level LIKE '%省部级%') AS provincial_level_count,
    ...
  FROM reporting.vw_research_awards
  WHERE affiliated_unit LIKE '%经济学院%'
    AND awarded_at >= DATE '2023-01-01';
  ```

---

## 2. 架构审视：为什么“扩充关键词词表”不够完备也不够抽象？

当前 `_is_natural_text_column` 的核心逻辑是：把 `column_name + comment + label + description + semantic_type` 拼成字符串，先检查是否包含 `_STRUCTURED_COLUMN_HINTS`（如 `code/status/type/category/状态/类型/类别`），再检查是否包含 `_NATURAL_TEXT_COLUMN_HINTS`（如 `name/title/dept/unit/名称/部门/单位/机构`）。

我们对远端生产库（`/root/datrix/pilot/meta_data/dataman.db`）中 **全部 8 个已激活场景的所有字段** 运行了现有分类函数的实测审计，直接暴露出 **4 个结构性缺陷**：

### 2.1 缺陷一：列名/注释子串猜测与真实数据语义脱节（误判、漏判、过度泛化并存）

| 问题类型 | 生产库实测字段案例 | 现有规则判定 | 真实业务语义与后果 |
|---|---|---|---|
| **枚举误判为自由文本** | `科研获奖情况.award_level`（注释：`获奖级别名称。`）<br>`科研机构.institution_level_name`（注释：`机构级别名称。`） | `natural_text = True`<br>（触发重试） | 实际均为低基数固定字典枚举（如 `省部级 / 合作共建 / 校级`，且同表配有 `*_level_code`），用 `=` 完全正确，却被白罚 ~18s 重跑 |
| **无注释或异名文本列漏判** | `信息化项目数据查询.winning_bidder`（生产库 `comment=None`）<br>`科研社会服务.adopted_by`（注释：`采纳对象。`）<br>`科研机构.platform_introduction`（注释：`平台简介。`）<br>`科研机构.main_discipline_areas`（注释：`主要学科领域。`） | `natural_text = False`<br>（完全漏判） | 单测里给 `winning_bidder` mock 了 `comment="中标单位名称"` 所以能过，但**生产库该列 `comment=None`** 且 `bidder` 不在词表，线上实际失效；`采纳对象`、`简介`、`学科领域` 同样漏判 |
| **短实体（人名）过度泛化污染结果** | `科研论文.person_name`（`作者姓名。`）<br>`科研项目与经费.project_leader_name`（`项目负责人姓名。`）<br>`科研获奖情况.recipient_name`（`获奖人姓名。`）<br>`科研机构.director_name`（`负责人。`） | `natural_text = True`<br>（强制改 `LIKE`） | 用户查“潘峣有哪些项目”或“张伟有哪些论文”时，正确的 `= '张伟'` 会被花 18s 强制改成 `LIKE '%张伟%'`，不仅变慢，还会把 `张伟明`、`李张伟` 误召回导致统计失真 |

### 2.2 缺陷二：无视 SQL AST 语法作用域（混淆“指标分桶”与“用户过滤”）

`_narrow_text_equality_columns` 使用 `statement.find_all(exp.EQ)` 无差别遍历整棵语法树：
- **外层 `WHERE` 谓词**（如 `WHERE affiliated_unit = '经济学院'`）：代表**对用户输入实体的检索过滤**，用户可能输入简称/别名，存在精确匹配查空的风险；
- **`SELECT` 投影内的 `FILTER (WHERE ...)` 或 `CASE WHEN ...`**（如本次 `FILTER (WHERE award_level = '国家级奖')`）：代表**按已知业务口径对结果集做维度分桶**，并不是用户检索过滤词。
- 把投影分桶强行改成 `LIKE` 甚至可能引入**跨桶重复计数 Bug**（例如若枚举同时存在 `'省级'` 与 `'副省级'`，`LIKE '%省级%'` 会把 `'副省级'` 重复计入 `'省级'`）。

### 2.3 缺陷三：丢弃了等号右侧字面量与场景文档契约证据

在检查 `award_level = '国家级奖'` 时，现有实现只看左边的列名 `award_level`，完全丢弃了右边的字面量 `'国家级奖'`。事实上 `'国家级奖'` 在该场景的 `business_semantics_md` 官方指标公式中已经原样出现（`FILTER (WHERE award_level = '国家级奖')`），属于有明确契约背书的标准取值，绝不应被判定为“盲猜自由文本”。

### 2.4 缺陷四：代价与时机倒置（用 18,000ms 的 LLM 重试去预防 80ms 可验证的问题）

该机制的设计初衷是：**防止用户输入简称（如“科技公司” vs 库内“武汉某某科技有限公司”），导致 `=` 精确查询返回 0 行**。
但在实际运行中：
- 一次 PostgreSQL 查询执行仅需 **50~80ms**；
- 一次开启 thinking 的 LLM SQL 重生成需要 **17,000~22,000ms（慢 200 倍以上）**。

在**尚未去数据库验证这条 SQL 是否真的查出 0 行（或该字面量在库内是否真实存在）**之前，就先验地无条件罚一次 18s 的 LLM 重跑，把“偶发异常兜底”变成了“常规路径重税”。

---

## 3. 更优架构方案：三层正交设计

要做到**既完备又抽象清晰**，核心思路是将判断依据从 **“猜字段名字”** 升级为 **“语法角色（AST Scope） + 执行实证（Execution Evidence） + 真实数据分布（Data Profile）”** 三层正交机制：

```mermaid
flowchart TD
    A["Scene发布 / Snapshot构建<br/>(方案层 3：数据层画像)"] -->|"采样列基数、平均长度、低基数枚举值<br/>固化 column.match_mode 与 enum_values"| B["build_scene_sql_context<br/>在 Prompt 中直接给出低基数枚举值与模糊列提示"]
    B --> C["LLM 首轮生成 SQL + AST 安全校验"]
    C --> D["SQL 执行引擎先执行查询 (~80ms)<br/>(方案层 2：执行层后验回退)"]
    D -->|"返回有效结果 (rows > 0 且非全零空聚合)"| E["直接返回结果 (0 额外 LLM 调用)"]
    D -->|"返回 0 结果 且 顶层 WHERE 含可放宽文本等值<br/>(方案层 1：AST 作用域与契约过滤)"| F{"可由 sqlglot 确定性放宽?"}
    F -->|"是 (单列/简单 AND 文本等值)"| G["AST 改写为 ILIKE '%val%' 重查 (~80ms)"]
    F -->|"否 (复杂组合谓词)"| H["回退二轮 LLM 重生成 SQL (~18s)"]
    G --> I["命中结果则返回 (并在口径中注明包含匹配)；否则返回原 0 结果"]
    H --> I
```

### 3.1 方案层一（语法与契约层，零 Schema 侵入）：AST 作用域收敛 + 结构化证据豁免

将“哪些 `=` 条件有资格被怀疑过窄”收敛为严格的语法与契约不变量，而非松散词表：

1. **AST 作用域限制（仅限过滤谓词）**：
   - 仅检查查询/子查询 **`WHERE`**（及 `HAVING`）子句中的 `exp.EQ`；
   - **显式跳过 `SELECT` 投影内的聚合过滤与条件分桶**（即祖先节点包含 `exp.Filter` 或 `exp.Case` 的 `exp.EQ`）。仅此一条即可从语法根源上杜绝 `FILTER (WHERE award_level = ...)` 类误判。
2. **Code-Label 字典配对列豁免**：
   - 若同一视图 Schema 中存在配对的编码/主键列（如 `<stem>_code`、`<stem>_id` 配对 `<stem>` 或 `<stem>_name`，典型如 `award_level_code` 配 `award_level`、`institution_level_code` 配 `institution_level_name`），则该列天然属于受控字典维度，直接豁免。
3. **语义文档字面量白名单**：
   - 提取 `col = '<literal>'` 右侧字面量，若 `'<literal>'` 已在当前场景 `business_semantics_md` 或 `data_dictionary_md` 中显式出现（代表模型引用了文档记载的标准枚举值），直接豁免。
4. **短人名精确语义保护**：
   - 对姓名类字段（`person_name`、`recipient_name`、`director_name`、`*_leader_name`、`*_author_name`）或字面量长度极短的人名精确查询，不默认改写为 `%name%` 包含匹配（除非用户问题带有“包含/名字里带/姓X”等模糊意图）。

### 3.2 方案层二（执行层，立竿见影消掉 18s 盲重试）：后验零结果驱动回退（Result-Driven Fallback）

将“文本等值放宽”从 `build_sql` 的**前置无条件 LLM 重跑**，调整为 `execute_sql` 阶段的**零结果按需回退**：

1. **先查库再决定（80ms 探针替代 18s 盲猜）**：
   - 首轮 SQL 通过 `QueryAstValidator` 后，直接交由数据库执行：
     - 明细查询若 `row_count > 0`，或聚合查询若主计数 `> 0`，说明 `=` 条件已在真实库表中精确命中，**直接采用，0 次重试**；
     - **仅当结果为空（明细 0 行，或带 `WHERE` 过滤的聚合结果总计数为 0）**，且顶层 `WHERE` 存在未被层一豁免的字符串 `=` 条件时，才进入放宽回退。
2. **优先 `sqlglot` AST 确定性放宽（0.1s 级完成回退，免调 LLM）**：
   - 利用现有的 `sqlglot` AST，将候选 `WHERE col = '关键词'` 确定性改写为方言兼容的大小写不敏感包含匹配（如 PostgreSQL `col ILIKE '%关键词%'` / 通用 `LOWER(col) LIKE LOWER('%关键词%')`），直接再跑一次数据库查询（~80ms）：
     - 若放宽后命中有效数据，直接返回放宽后的结果，并在 `sql_explanation` 中透明披露“精确匹配未命中，已自动按包含匹配放宽”；
     - 仅在 AST 无法安全确定性改写时，才回退调用二轮 LLM。
   - **额外收益**：即便某列在生产库 `comment=None`（如 `winning_bidder`、`adopted_by`），只要 `WHERE winning_bidder = '科技公司'` 查出 0 行，后验机制也能根据“字符串列 + 0 行证据”自动完成放宽，一举解决**无注释列漏判**问题！

### 3.3 方案层三（数据层，长期治本）：发布期列基数与枚举画像（Schema Value Profiling）

在场景发布或刷新 Schema 构建 Snapshot 时（`SceneSchemaInspector` + `SnapshotBuilder`），对绑定视图执行一次只读轻量级画像采样（可设置超时与采样上限，如 `LIMIT 50000` 子查询内统计各字符串列）：

- 采集指标：`distinct_count`、`non_null_count`、`avg_char_length`、以及当 `distinct_count <= 30` 时的完整取值集合 `enum_values`。
- 在 `ViewColumn`（或 `Snapshot.runtime_config["schema"]["columns"]`）中持久化扩展可选元数据（向后兼容旧 Snapshot）：
  ```json
  {
    "name": "award_level",
    "data_type": "VARCHAR(600)",
    "normalized_type": "string",
    "comment": "获奖级别名称。",
    "match_mode": "enum",
    "enum_values": ["国家级奖", "省部级奖", "副省级", "地市级奖", "学校级奖", "其他"]
  }
  ```
- **双重收益**：
  1. **提升首轮 SQL 准确率**：`build_scene_sql_context` 直接渲染 `- award_level (VARCHAR(600), nullable): 获奖级别名称。 [枚举值: 国家级奖, 省部级奖, 副省级, 地市级奖, 学校级奖, 其他]`。用户问“国家级获奖有多少”，模型首轮就能精准写出 `'国家级奖'` 而不会误写成 `'国家级'`。
  2. **彻底淘汰关键词表**：运行期直接读取 `match_mode`（`enum` / `exact` / `fuzzy`）与 `enum_values` 做确定性判断，与中英文列名、是否填写注释完全解耦。

---

## 4. 方案对比与分阶段落地建议

| 评估维度 | 仅扩充关键词词表 | 层一：AST 作用域 + 配对列 + 文档白名单 | 层二：后验零结果回退 + `sqlglot` 改写 | 层三：发布期列基数与枚举画像 |
|---|---|---|---|---|
| **研发改动量** | 极小 | 小（集中在 `scene_query_agent.py`） | 中（在查询执行链路增加 0 结果回退钩子） | 中（扩展 `SchemaInspector` 与 Snapshot 字段） |
| **是否需重发已有场景** | 否 | **否（对现有 8 个场景立即生效）** | **否（对现有 8 个场景立即生效）** | 旧场景渐进生效，重发/刷新后获完整画像 |
| **消除枚举误重试** | 仅覆盖猜中的词 | 高 | **极高（库内命中即零重试）** | **100%（真实枚举集 Ground Truth）** |
| **解决 `comment=None` 漏判** | 否 | 否 | **是（0 结果自动触发放宽）** | **是（按真实基数与文本长度识别）** |
| **防止人名误泛化** | 否 | **是** | **是（精确查到人即不放宽）** | **是** |
| **发生放宽时的额外耗时** | ~18s（调 LLM） | ~18s（调 LLM） | **~0.08s（AST 改写直查）** | 首轮直接写对，几乎不触发回退 |

### 推荐落地路径

1. **Phase 1（推荐立即实施：层一 + 层二）**：免重发任何现有场景 Snapshot，直接解决本次 `科研获奖情况` 的 36s 翻倍耗时、消除人名误泛化、补齐 `winning_bidder` 等无注释列的 0 结果自动放宽，并将真实简称回退耗时从 ~18s 降至 ~0.1s。
2. **Phase 2（推荐紧随实施：层三）**：在 `SceneSchemaInspector` 发布/刷新场景时采集低基数 `enum_values` 与 `match_mode` 注入 SQL Prompt，从源头提升首轮枚举 SQL 生成准确率。
