# Datrix 查数后业务本体（Ontology）召回与应用设计方案

> 本文整理自当前 Datrix（Rev 3 本体 + AskData 三阶段后分析链路）的源码与线上实测排查，明确本体在**查数后分析**中的职责定位、**双通道召回 + 实体别名处理机制**，并给出可直接落地的**分波次代码改动清单**。

---

## 一、背景与现状诊断

### 1.1 线上实测问题：本体在查数后退化为“3 行空壳”

在最近线上对话（如“信息技术中心/信息管理部负责的所有项目情况”）中，`ontology_context_for_analysis` 仅输出了版本号、快照 ID、场景 ID 和字段名列表，**0 实体、0 关系、0 分析维度、0 分析规则**。根因共 5 条：

| # | 位置 | 现状问题 | 实际影响 |
| :-: | :--- | :--- | :--- |
| 1 | `ontology/llm_prompts.py:29-30,66`<br>`ontology/llm_validator.py:148` | 严禁凭空造指标，要求所有 `GlobalMetric` 必须溯源到语义文档显式声明的指标；当前 2 个活跃场景语义文档均未声明指标 | **合乎预期**：Rev 3 合法产出 `metrics = 0`、`scene_binding = 0`，但已有 **22 实体、22 关系、19 维度、10 分析规则、17 澄清规则** |
| 2 | `ontology/neo4j_reader.py:88-216` | 把 `(Scene)→(SceneSnapshot)→(ResultBinding {status='confirmed'})→(Metric)` 当作**唯一入口**；无命中直接走 `else` 返回光杆 `Scene` | 只要无指标、未确认绑定或查明细宽表（列 `type="dimension"`），Neo4j 直接丢弃全部实体、维度和规则 |
| 3 | `ontology/graph_model.py`<br>`ontology/markdown.py:735-748` | `analysis_dimension`、`analysis_rule` 未编译 `APPLIES_TO_ENTITY` 边且无 `source_scene_ids`；`analysis_rule` 的 `适用实体` 仅拼在文本括号里，未解析回结构化 `applies_to_entities` | 维度和规则在 Neo4j 里是“孤岛节点”，即便有指标 1 跳也捞不到 |
| 4 | `ontology/context.py:262,284` | ① 无空格中文问句被正则 `[\w\u4e00-\u9fff]{2,}` 切成一个长串，子串匹配几乎永远不中；② 按场景加分查单数 `source_scene`，实体存复数 `source_scenes` | 文本召回和场景加分在内存层双双失灵 |
| 5 | `ontology/context.py:353-391,625-673` | 维度/规则只要挂在主实体下就不排序直接 `[:8]` 全部塞入；渲染时保留了指令感强的 `建议分析维度`，却丢弃了最有价值的 `caveats` 和规则 `trigger` | 一旦放开召回，极易“大水漫灌”，把无关字段塞进 Prompt 诱偏 LLM 选题 |

### 1.2 概念校准：Datrix 三层本体架构

后续设计统一遵循 `ontology/graph_model.py` 的真实三层职责，避免将不同层级的对象混淆：

| Datrix 层级 | 包含对象 | 准确角色 |
| :--- | :--- | :--- |
| **1. 业务语义层** (`business_semantics`) | `业务实体`、`实体关系`、`全局指标` | 业务对象骨架、对象间关系、以及**跨行聚合计算口径对象（Metric）** |
| **2. 分析解释层** (`analysis_explanations`) | `分析维度`、`查询结果分析规则`、`需求澄清规则`、`指标关系`、`跨场景关联/分析路径` | 观察切片与字段口径避坑（`caveats`）、查前/查后规则公约、指标联动与跨场景对齐裁判 |
| **3. 映射治理层** (`mapping_governance`) | `场景`、`场景快照`、`场景绑定 (ResultBinding)`、`来源证据` | **逻辑本体 ↔ 物理场景列**的确定性绑定桥梁与溯源治理 |

---

## 二、目标架构：查数后三阶段中本体的职责分工

```mermaid
flowchart LR
    SQL["AskData SQL 执行完成<br/>(scene_id + columns + lineage + question)"] --> RET["双通道本体召回<br/>(Neo4j 子图 + 内存精准裁剪)"]
    RET --> V1["Stage 1 视图 (mode='plan')<br/>官方指标 + 已存在列计算禁忌"]
    RET --> V3["Stage 3 视图 (mode='analyze')<br/>业务语境 + 口径护栏 + 异常规则 + 对齐边界"]
    V1 --> S1["阶段 1：ReAct 指标规划<br/>命中指标按口径算；未命中由 LLM 自主发挥"]
    S1 --> S2["阶段 2：code_interpreter<br/>纯 Python 精准计算（不注入本体）"]
    S2 --> S3["阶段 3：xhigh 最终报告<br/>业务翻译 + 口径防错 + 异常高亮"]
    V3 --> S3
```

### 2.1 阶段 1（ReAct 选指标 / 写计算脚本前）—— 克制赋能，绝不带偏选题
* **命中已确认 `Metric` 时**：优先提供该指标的官方口径定义与相关 `metric_relations`，保证核心 KPI 计算口径统一。
* **未命中本体指标时**（如宽表明细场景、或语义文档暂未定义指标）：**不塞入“建议分析维度”列表**，交由 LLM 结合用户问题与 CSV 实际数据自主决定要算哪些指标。
* **必给的轻护栏（仅限本次 CSV 已存在列）**：只把**严格命中当前返回列名**的计算禁忌（如“金额空值不当 0、勿直接用已付/预算算执行率”“先去千分位再换算 CPU/内存单位”“勿用 `funding_type_year` 编码当年份分组”）给阶段 1，防止阶段 2 Python 算错数后再也无法挽回。

### 2.2 阶段 2（`code_interpreter` Python 执行）—— 零本体注入
* 保持纯净，只执行阶段 1 确定的计算脚本与统计输出。

### 2.3 阶段 3（`xhigh` 最终数据分析报告）—— 4 项核心业务职责
数字已在阶段 2 算完，阶段 3 用本体只做“让结论更懂业务、不踩坑、能识别异常”的四件事：

1. **业务语境翻译**（`业务实体` + `实体关系` + `命中别名`）：将物理列译为准确的业务角色与组织关系（如区分“联系人/执行人”与“负责人”“网格员”；说明 5 个直属中心归并到“信息管理部”；说明合同金额仅是项目摘要而非独立财务台账），并用用户问句里的别名自然衔接话术。
2. **口径防错与结论边界**（`查询结果分析规则` + 命中列的 `caveats`）：标明样本覆盖率/非空率，禁止错误推导（不把空值当 0、不硬算执行率、不单凭 `project_phase` 判完结、不把虚拟机快照当实时状态、不把项目与虚拟机按名称硬关联）。
3. **业务异常判定**（异常类 `analysis_rule`）：识别统计没错但业务异常的信号（如“已关机虚拟机出现非零 CPU/内存”高亮为异常核查项；“警告”与“警示”均归入异常）。
4. **归因串联与跨场景裁判**（`指标关系` + `跨场景关联/分析路径`）：有指标关系时串起结构/驱动归因；跨场景查询时严格校验 `grain`、`time_basis`、`time_range`，对齐才对比，不对齐则明确拒绝直接比较。

---

## 三、核心召回机制：双通道精确锚定 + 别名词典反扫

```mermaid
flowchart TD
    IN["输入：scene_ids + result_columns + field_lineage + question + 权限"] --> P0A
    IN --> P0B
    IN --> P1

    subgraph P0 ["P0 主锚点（确定性精确匹配，零猜想）"]
        P0A["通道 A：指标绑定<br/>(Scene)→(SceneSnapshot)→(ResultBinding:confirmed)→(Metric)"]
        P0B["通道 B：实体与字段锚定<br/>(scene_id, source_field) → Entity.bound_fields"]
    end

    subgraph P1 ["P1 辅助锚点（仅限可见场景内补充）"]
        P1M["反向词典扫描：alias / trigger 词 in question<br/>(过滤长度<2与高泛化通用词)"]
    end

    P0A --> EXP["受控图扩展 & 二次精滤"]
    P0B --> EXP
    P1M --> EXP

    EXP --> OUT1["阶段 1 视图 (plan)<br/>命中指标 + 命中列计算禁忌"]
    EXP --> OUT3["阶段 3 视图 (analyze)<br/>分区输出：业务对象 / 分析护栏 / 指标与跨场景边界"]
```

### 3.1 P0 主锚点：双通道确定性命中
1. **通道 A（指标精确绑定）**：完全保留现有的 `(Scene) → (SceneSnapshot) → (ResultBinding {status='confirmed'}) → (Metric)` 路径，仅认已确认绑定，不乱猜指标。
2. **通道 B（实体与字段联合锚定）**：
   * 用 AskData 返回的 **`(scene_id, source_field)` 联合键**（如 `("scene_mrviyqs4_ow9mjasb", "project_contract_amount")`）精确匹配实体的 `bound_fields`。
   * **天然解决两大痛点**：
     * 同一全局实体在多场景列名不同（如场景 A `vendor_name`、场景 B `winning_bidder`）→ 统一收束到同一个全局实体 `供应商`；
     * 不同场景碰巧字段同名（如都叫 `status`）→ 因为带了 `scene_id`，绝不误串场景。
   * **精确区分主实体与列实体**：主实体（如 `ent_informatization_project`）用于提供“一行代表什么”的背景定位，但**禁止仅因命中主实体就把挂在主实体下的全部维度和规则无差别全量拉出**——维度 caveats 和分析规则必须进一步校验其关联的**细粒度实体 / 字段 / 触发词**是否真出现在本次查询中。

### 3.2 P1 辅助锚点：实体别名 & 问句意图反向词典扫描
专门解决两类纯靠返回列无法覆盖的场景：① 问句意图触发型规则（如“实时状态/在线情况”触发快照警示规则、“关联项目与虚拟机”触发禁关联规则）；② 用户在问句里使用了实体别名（如“承建商”“实施人”）。

* **反向匹配取代正向切词**：不再把无空格整句中文当词去扫本体，而是拿**本次命中/可见场景内**的实体 `name`、`aliases` 和规则 `trigger` 关键词，反过来检查 `term in question`（零外部中文分词依赖、毫秒级精准命中）。
* **防噪声门槛**：
  * 过滤长度 `< 2` 的单字别名及高泛化停用词（如 `"项目"`、`"数据"`、`"状态"`、`"情况"`、`"信息"`）；
  * P1 别名命中权重严格低于 P0 精确列命中，仅作定向补充与阶段 3 话术对齐（输出 `标准名（命中别名：xxx）`）。

### 3.3 阶段 3 分区渲染模板（告别扁平列表）

```markdown
全局业务 Ontology（版本 3，快照 onto_xxx）：
### 业务对象与关系（用于准确表达业务含义）
- 项目合同摘要（ent_project_contract_summary）：项目库中的合同/付款摘要，不是独立合同台账或付款明细
- 中标单位/合同乙方（ent_supplier_bidder；命中别名：供应商）：winning_bidder 与 contract_party_b 同源
- 关系：信息化项目 —具有合同/付款摘要→ 项目合同摘要

### 必须遵守的分析护栏与异常判定
- [金额空值/执行率] 若涉及：项目预算、合同金额或已付金额存在空值 → 将空值视为缺失不按 0 处理，报告非空率；不得直接用已付/预算算执行率。
- [项目阶段口径] 若涉及：判断项目是否结束/完结 → project_phase 仅表示源系统内部阶段，不能单独判断完结，需以 project_status 为准。

### 已确认指标口径与跨场景边界（有命中时输出，无则省略）
- ...
```

*(而阶段 1 `mode="plan"` 视图只保留【已确认指标口径】与【当前结果列的计算避坑禁忌】，彻底剔除无用描述和“建议分析维度”清单。)*

---

## 四、具体改动清单（按 3 个波次推进）

> 所有代码路径均位于远端仓库 `/root/datrix/` 下。采用**渐进兼容策略**：Wave 1 完成后**无需重生成本体、直接兼容现有 Rev 3 即可见效**；Wave 2 再升级本体生成以产出 Rev 4+ 的全结构化字段绑定。

### Wave 1：打通双通道召回、修复断层并拆分阶段 1 / 阶段 3 视图（立即可用，兼容 Rev 3）

| 序号 | 文件路径（相对 `/root/datrix/`） | 具体改动内容 | 兼容与防退化设计 |
| :-: | :--- | :--- | :--- |
| 1.1 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/markdown.py` | ① `analysis_rule` 解析（L735–748）：从文本末尾 `（适用实体：...；适用指标：...）` 提取并回填结构化 `data["applies_to_entities"]`、`data["applies_to_metrics"]`，同时清理展示文案里空洞的 `适用指标：、、`；<br>② `业务实体` 表解析（L270–297）：兼容读取可选列 `映射字段` / `物理字段` → `data["bound_fields"]`。 | 对旧 Markdown 完全向后兼容（列不存在时 `bound_fields=[]`） |
| 1.2 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/graph_model.py` | ① 为 `analysis_dimension`（读 `applicable_entities`/`applicable_metrics`）和 `analysis_rule`（读 `applies_to_entities`/`applies_to_metrics`，兼做旧文本兜底提取）自动生成 `APPLIES_TO_ENTITY`、`APPLIES_TO_METRIC` 边；<br>② 按关联实体自动推导并填充维度、分析规则的 `source_scene_ids`（跨两个场景的规则同时记录两个 `scene_id`）；<br>③ 为 `entity` 节点写出 `bound_fields` 属性（Rev 3 未显式填写时，按场景白名单或标识符模式从实体 `description` 中安全提取过渡字段锚点，如 `project_phase`、`winning_bidder`）。 | 彻底消除 Neo4j 孤岛节点；不凭空制造任何 Metric |
| 1.3 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/neo4j_reader.py` | ① 保留 L88–140 通道 A（`confirmed ResultBinding → Metric`）；<br>② **新增通道 B（场景子图召回）**：无论 `matched_metrics` 是否为空，只要 `scenes` 非空，按 `source_scene_ids` 召回该场景的 `entity`、实体间 `RELATED_TO` 边，以及通过 `APPLIES_TO_ENTITY`（或 `source_scene_ids`）关联的 `analysis_dimension`、`analysis_rule`；保留跨场景禁关联规则（两端在可见场景或命中当前场景）；<br>③ `_node()` 同步透出 `bound_fields`。 | 彻底消除 `else` 光杆 `scene` 退化；严格受 `visible_scene_ids` 权限隔离边界保护 |
| 1.4 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/context.py` | ① 修复 L284 `source_scene` 单复数不匹配（统一用 `source_scenes(item)`）；<br>② 新增 **P0 `(scene_id, source_field)` 联合精确命中**（基于 `entity.data.bound_fields` + Rev 3 过渡字段匹配）与 **P1 `name/aliases` 反向词典扫 `question`**（带长度 `>=2` 与通用泛词过滤）；<br>③ 重构维度/规则裁剪逻辑：区分“主对象实体”与“细粒度列实体”，**不再因命中主实体就全量展开所有维度/规则**；改为按列命中 + 细粒度实体命中 + 规则 `trigger` 关键词命中排序后精滤；<br>④ 在 `render_main_agent_ontology_context()` 增加参数 `stage: Literal["plan", "analyze"] = "analyze"`：<br>　- `stage="plan"`：仅渲染已确认命中指标 + 命中列的字段 `caveats`/计算护栏（**不渲染建议分析维度**）；<br>　- `stage="analyze"`：按【业务对象与关系（含命中别名）】/【必须遵守的分析护栏与异常判定（带 `trigger`）】/【已确认指标与跨场景边界】分区渲染。 | 默认 `stage="analyze"` 保持旧调用兼容；解决中文无分词 bug 与主实体大水漫灌 bug |
| 1.5 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/analysis_service.py` | `build()` 与 `render()` 透传 `stage` 参数及 `result_columns` 里的 `source_field`。 | 纯增量透传，零破坏 |
| 1.6 | `packages/dbgpt-app/src/dbgpt_app/openapi/api_v1/tools/ask_data.py` | ① 构建 `result_columns` 传参时确保带上 `source_field` 与 `scene_id`；<br>② 一次召回快照后，分别渲染 `stage="plan"` 与 `stage="analyze"` 两份精简文本：<br>　- `evidence["ontology_context_for_analysis"]` 存 `analyze` 视图（供阶段 3 `react_finalization.py` 使用）；<br>　- `_prepare_agent_observation_evidence()` 返回给阶段 1 ReAct 循环的 observation 中，改用 `plan` 视图（减少阶段 1 token 且杜绝诱偏）。 | 不增加 Neo4j 查询次数（复用同一份已读快照渲染两次） |
| 1.7 | `packages/dbgpt-app/src/dbgpt_app/openapi/api_v1/agentic_data_api.py`<br>`packages/dbgpt-app/src/dbgpt_app/openapi/api_v1/react_finalization.py` | ① 阶段 1 Prompt 明确：若本体命中官方指标优先按口径计算；未命中指标时结合用户问题与 CSV 自主设计统计指标，仅需遵守本体给出的已存在列计算禁忌；<br>② 阶段 3 Prompt 明确：依据本体完成业务语境翻译、口径防错与异常核查项标注，不脱离实际查询数据臆测。 | 与现有 `xhigh` + `code_interpreter` 链路无缝衔接 |
| 1.8 | 存量快照刷新（运维/脚本动作） | 对当前活跃的 Rev 3 快照执行一次 `graph_json` 重编译与 Neo4j 重新同步（不重新调 LLM 生成，保持版本 3 内容不变），使新边 `APPLIES_TO_ENTITY` 与 `source_scene_ids` 立刻写入 Neo4j。 | 零 LLM 成本，立即可验证 Wave 1 效果 |

---

### Wave 2：升级本体生成链，让 Rev 4+ 原生具备结构化字段绑定与高质量别名

| 序号 | 文件路径（相对 `/root/datrix/`） | 具体改动内容 | 价值说明 |
| :-: | :--- | :--- | :--- |
| 2.1 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/llm_schemas.py` | ① `SceneEntityCandidate` 增加 `bound_fields: list[str]`（本场景物理列名）；<br>② `GlobalEntity` 增加 `bound_fields: list[str]`（标准格式 `scene_id.field_name`）；<br>③ `ResultAnalysisRule` 可选增加 `trigger_keywords: list[str]` 与 `rule_type: Literal["calculation_hygiene", "caliber_guardrail", "anomaly_check", "cross_scene_boundary"]`。 | 从源头结构化，告别正则从描述文本里反抽字段名，并可精准区分“阶段 1 必看的计算禁忌”与“阶段 3 解读护栏” |
| 2.2 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/llm_prompts.py` | ① 引导单场景抽取与全局合并时，依据数据字典为每个实体填写确定性的 `bound_fields` 和常见业务俗称 `aliases`（明确要求别名具象、避免单字或泛词）；<br>② 为 `ResultAnalysisRule` 标注 `rule_type` 与精准 `trigger_keywords`；<br>③ **保持“指标只能来自语义文档、严禁凭空捏造”铁律不变**。 | 实体绑定准确率提升至 100%，且能清晰分流阶段 1 / 阶段 3 规则 |
| 2.3 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/llm_validator.py` | 校验 `GlobalEntity.bound_fields` 中引用的 `scene_id` 合法且字段名真实存在于对应场景的数据字典/视图 schema 中，防止 LLM 幻觉编造列名。 | 保证物理字段绑定 100% 真实有效 |
| 2.4 | `packages/dbgpt-app/src/dbgpt_app/scene/ask_data/ontology/llm_renderer.py` | ① `## 业务实体` Markdown 表格新增 `映射字段` 列；<br>② `## 查询结果分析规则` 输出清晰结构化信息（如包含类型、触发条件、触发词、适用实体/指标、分析指导），与 `markdown.py` 双向无损往返。 | 既便于人工在 UI 审阅编辑 Markdown，又能 100% 无损编译进图 |

---

### Wave 3：测试与端到端实测验收计划

| 测试层级 | 目标文件 / 场景 | 验证重点 |
| :--- | :--- | :--- |
| **单元测试** | `tests/scene/ask_data/test_ontology.py`<br>`tests/scene/ask_data/test_ontology_neo4j.py` | ① 无指标（`metrics=0`）时 Neo4j 通道 B 能按 `scene_id` 召回实体/关系/维度/规则，且严格遵守权限隔离；<br>② `markdown.py` 正确解析 `analysis_rule.applies_to_entities` 及 `entity.bound_fields`；<br>③ P0 `(scene_id, source_field)` 跨场景同名字段不串库；<br>④ P1 实体别名反向扫中文问句生效，且泛词/单字词不误触发；<br>⑤ `stage="plan"` 不出现“建议分析维度”，`stage="analyze"` 完整输出分区护栏与 `trigger`。 |
| **联调单测** | `tests/openapi/test_ask_data_dataset_workflow.py`<br>`tests/openapi/test_react_finalization.py` | 验证阶段 1 observation 注入的是 `plan` 视图，阶段 3 finalization 收到的是 `analyze` 视图，无冗余重复。 |
| **线上 3 组 A/B 实测** | ① 宽表全景：*“信息管理部负责的所有项目情况（含阶段、合同金额、负责人、供应商、开始时间）”*<br>② 窄列聚焦：*“谁在跟进信息技术中心的项目及启动时间分布”*<br>③ 别名/意图触发：*“当前在线异常虚拟机情况”* | ① 宽表报告主动带出金额空值口径、不硬算执行率、区分阶段与状态；<br>② 窄列问句**不出现**预算/供应商/经费年份规则，阶段 1 不跑偏；<br>③ 虚拟机问句命中“当前在线”触发快照非实时警示，并按“警告+警示”判定异常、核查关机非零 CPU。 |

---

## 五、待拍板的 3 个小决策

在动代码前，只需确认以下 3 点即可直接开干：

1. **推进节奏**：建议**先落地 Wave 1 + 重同步 Rev 3 到 Neo4j**，用上述 3 个真实问题跑出实测效果；确认手感满意后再推进 Wave 2（升级生成器出 Rev 4）。是否按此顺序？
2. **Rev 3 的字段锚点过渡方式**：Wave 1 在不重生成本体的前提下，实体节点没有显式 `映射字段` 列。建议允许 `graph_model.py` 在 `bound_fields` 为空时，自动从实体 `description` 提取出**真实存在于该场景视图 schema 中的物理列名**（只认精确存在的字段名，不做猜测）作为过渡兜底，Rev 4 生成后则完全以显式 `bound_fields` 为准。是否认可？
3. **Markdown 中 `查询结果分析规则` 的格式**：Wave 2 是否希望将 `## 查询结果分析规则` 从当前的无序列表改为结构化表格（`类型 | 触发条件 | 触发词 | 适用实体 | 适用指标 | 分析指导`），还是保持列表格式仅靠解析器兼容？（表格在界面里人工审阅和编辑更直观，且可向后兼容解析旧列表。）
