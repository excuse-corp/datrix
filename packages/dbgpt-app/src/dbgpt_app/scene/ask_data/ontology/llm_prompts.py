"""Prompt templates for analysis-oriented Ontology generation."""

from __future__ import annotations

import json
from typing import Any

from .llm_schemas import (
    GlobalOntologySynthesis,
    OntologySceneSource,
    SceneOntologyExtraction,
)


def build_scene_extraction_prompt(source: OntologySceneSource) -> str:
    schema = json.dumps(
        SceneOntologyExtraction.model_json_schema(), ensure_ascii=False, indent=2
    )
    payload = source.model_dump(mode="json")
    return f"""你是企业数据分析本体架构师。
你将读取一个场景的语义 Markdown。
你的任务不是生成 SQL，也不是复述字段，而是从业务语义文档提取可用于“查数后业务分析”的本体候选，并使用数据字典建立候选与字段的对应关系。

必须遵守：
1. 只能基于输入文档。
2. 每个实体、指标、关系、分析能力必须给出证据 quote。
3. 不确定内容不要强行确认，写入 quality_warnings。
4. 不输出 Markdown，只输出 JSON。
5. 不包含 SQL、连接信息、密码、API key。
6. 指标只能提取自语义文档（business_semantics_md 或 semantic_md 的 YAML 指标定义）；不得根据数据字典字段名、字段类型、字段说明或 query_capabilities 新增、推导、猜测指标。语义文档没有定义的指标不得输出。
7. 不得自动创建比例、合计、均值等派生指标。只有语义文档明确写出该指标及其定义时才能提取；指标证据 quote 必须来自语义文档，不能来自数据字典。
8. 指标必须说明分析含义、常见解读、异常情况、推荐分析维度；来源没有明确说明的聚合、粒度、时间依据、单位和可比性必须留空或标为未确认，不能猜测。
9. Evidence.scene_id 必须等于输入 scene_id。
10. owner_entity_local_id 必须引用本 JSON 的 entities.local_id。
11. domain_id 必须照抄输入场景的 domain_id；未设置时输出 null。
12. data_dictionary_md 仅用于理解字段业务名称、含义、值域和质量，并为语义文档中已定义的指标寻找字段映射；business_semantics_md 用于提取业务对象、指标口径、时间与粒度、分析规则。优先引用语义文档原文证据。
13. query_capabilities 只用于辅助已有语义概念的结果列绑定；不得作为新增指标的来源。
14. 每个实体的 bound_fields 只能填写在 data_dictionary_md 或 semantic_md 中明确存在的物理字段名（只填真正表达该实体的核心列，不把对比提及的其他列混入）；aliases 填写业务常见同义称呼（长度 >= 2，避免单字或“项目”“状态”等宽泛词）。

输出 JSON Schema：
{schema}

输入场景：
{json.dumps(payload, ensure_ascii=False, indent=2)}
"""


def build_global_synthesis_prompt(
    extractions: list[SceneOntologyExtraction],
) -> str:
    schema = json.dumps(
        GlobalOntologySynthesis.model_json_schema(), ensure_ascii=False, indent=2
    )
    payload = [item.model_dump(mode="json") for item in extractions]
    allowed_scene_ids = sorted({item.scene_id for item in extractions})
    return f"""你将收到多个场景的本体抽取 JSON。
你的任务是合成全局业务本体，用于主 Agent 在查询结果返回后做业务分析。

必须完成：
1. 合并同义实体。
2. 仅合并单场景抽取中已经出现且语义文档有证据的同义指标；不得新增或推导指标。
3. 建立实体关系和指标关系。
4. 生成分析维度。
5. 生成跨场景分析路径。
6. 生成查询结果分析规则。
7. 对口径冲突写 conflict_note，不要掩盖。
8. 每个 GlobalEntity 保留 source_scenes，并用 source_entity_refs（`{{"scene_id": "...", "local_id": "..."}}`）引用阶段一实体；每个 GlobalRelation 用 source_relation_refs 引用阶段一关系。系统会自动回填阶段一已校验的原文 evidence，**不要逐字重复抄写阶段一原文 quote**（GlobalEntity/GlobalRelation 的 evidence 可留空数组 `[]`）；仅新增的 cross_scene_analysis_paths 需显式给出 evidence。
9. 每个 GlobalMetric 必须填写 source_metric_refs；每项只需填写来源 scene_id、场景级 metric_id（以及能确定的 semantic_key），系统会自动从阶段一抽取结果回填精确的 section 与原文 evidence（`source_metric_refs.evidence` 和 `metric.evidence` 可留空数组 `[]`，无需重抄原文）。source_metric_refs 只能引用输入的场景级抽取结果，不能凭空创建。
10. 不输出 Markdown，只输出 JSON。
11. scene_bindings 只能引用输入场景中出现过的 semantic_key。
12. 所有 source_scenes、source_entity_refs.scene_id、source_relation_refs.scene_id、source_metric_refs.scene_id、scenes、Evidence.scene_id、scene_bindings.scene 必须来自 allowed_scene_ids。
13. 不要编造未输入的业务系统、场景或数据源；如果只有一个场景，cross_scene_analysis_paths 可以为空数组。
14. 名称相同不代表概念或指标相同；不同 domain_id 的对象不得归并。只有同领域且定义、单位、粒度和时间依据兼容时才可归并。
15. 有 domain_id 时，GlobalEntity 和 GlobalMetric 的 id 必须使用 domain_id 前缀（例如 project.contract、finance.paid_amount）；domain_id 为空时保持兼容的原 ID。
16. 每条跨场景路径必须至少涉及两个不同场景（两两直接桥接优先填写恰好两个不同场景）且状态为 candidate。它是待审核的分析契约，不是可执行 JOIN：
   - 实体/事件关联类（same_subject / maps_to / reconciles_with / contributes_to / precedes / follows）需完整填写 join_keys、mapping_source、左右时间依据、时间/粒度对齐条件、允许分析、禁止推断与来源证据；
   - 同口径聚合对比类（related_but_not_equivalent）可不填记录级 join_keys，但必须填写 mapping_source、左右时间依据、时间/粒度对齐条件、允许分析、禁止推断与来源证据；
   - 不可直接关联边界（not_comparable）可留空 join_keys 与 mapping_source，但必须明确禁止推断（forbidden_inferences）与来源证据；
   - 无法从输入确认的字段留空并在 unresolved_questions 说明。
17. 仅凭同名字段或相似编码不得声称跨场景映射已成立。不同领域之间只能提出待审核关系，不能合并实体或指标，也不能给出默认可比结论。
18. 每个 GlobalEntity 尽量填写并规范化 bound_fields（格式为 scene_id.field_name，仅引用单场景抽取中真实存在的字段）；合并同义实体时同步合并各自的 aliases 与 bound_fields。
19. 每条 ResultAnalysisRule 请标注准确的 applies_to_entities（尽量精确到具体子实体而非只挂主实体）、rule_type（calculation_hygiene / caliber_guardrail / anomaly_check / cross_scene_boundary）和 trigger_keywords（具象触发词，长度 >= 2）。

allowed_scene_ids：
{json.dumps(allowed_scene_ids, ensure_ascii=False, indent=2)}

输出 JSON Schema：
{schema}

单场景抽取结果：
{json.dumps(payload, ensure_ascii=False, indent=2)}
"""


def build_incremental_synthesis_prompt(
    *,
    existing_catalog: dict[str, Any],
    changed_extractions: list[SceneOntologyExtraction],
    allowed_scene_ids: list[str],
) -> str:
    schema = json.dumps(
        GlobalOntologySynthesis.model_json_schema(), ensure_ascii=False, indent=2
    )
    payload = [item.model_dump(mode="json") for item in changed_extractions]
    return f"""你将对现有企业全局业务本体执行**增量整合**。
未变更场景的既有实体、关系、指标、分析维度、分析规则和澄清规则已经保留在现有本体目录中，**请勿重复输出既有对象**。

你的任务是仅针对“本次新增/变更场景的抽取结果”输出增量 JSON，供后端与既有本体确定性合并：
1. 仅输出新增/变更场景引入的新实体、实体关系、指标、指标关系、分析维度、结果分析规则和澄清规则。
2. 如新增/变更场景中的概念与现有同领域（domain_id 相同）既有实体语义完全等价且可归并，请直接复用 existing_catalog 中该既有实体的 `id`（后端会自动合并来源场景、别名、映射字段和证据）；不同 domain_id 严禁归并。
3. 严禁新增或推导未在单场景抽取中出现的指标。每个新增 GlobalMetric 必须填写 `source_metric_refs`（只需填写 `scene_id`、`metric_id` 以及可确定的 `semantic_key`，后端会自动回填阶段一精确 section 与原文 evidence，无需重抄原文）。
4. 每个新增 GlobalEntity 请填写 `source_scenes` 和 `source_entity_refs`（`scene_id` + `local_id`），每个新增 GlobalRelation 请填写 `source_relation_refs`，后端自动回填阶段一原文 evidence（evidence 可留空数组 `[]`）。
5. 评估新增/变更场景与既有场景（existing_catalog.kept_scene_ids）或其他新增场景之间是否存在可验证的候选跨场景分析路径（`cross_scene_analysis_paths`，状态固定为 `candidate`，至少涉及两个不同场景，两两直接桥接优先拆分为两个场景）；必须显式填写 `evidence`，并遵守禁止凭同名字段强行关联的原则：关联类关系需提供 `join_keys` 与 `mapping_source`，同口径聚合对比（`related_but_not_equivalent`）需提供 `mapping_source`（无记录级关联可留空 `join_keys`），不可直接关联边界（`not_comparable`）可留空 `join_keys`/`mapping_source` 但必须明确 `forbidden_inferences`。
6. 请勿重复生成 `existing_catalog.excluded_objects` 中已被管理员明确排除的无效对象或跨场景桥接。
7. 新增的关系、指标、分析维度与分析规则可以引用 `existing_catalog` 中已有的实体/指标 ID 或本次新定义的 ID，不得引用不存在的 ID。
8. 不输出 Markdown，只输出符合 Schema 的 JSON。
9. 有 domain_id 时，新 GlobalEntity 和 GlobalMetric 的 id 必须使用 `domain_id.` 前缀；domain_id 为空时保持原 ID 风格。
10. 每条 ResultAnalysisRule 请标注准确的 `applies_to_entities`、`rule_type`（calculation_hygiene / caliber_guardrail / anomaly_check / cross_scene_boundary）和 `trigger_keywords`（长度 >= 2）。

allowed_scene_ids（全部当前激活场景）：
{json.dumps(sorted(allowed_scene_ids), ensure_ascii=False, indent=2)}

现有已保留本体目录（未变更场景，无需重复输出）：
{json.dumps(existing_catalog, ensure_ascii=False, indent=2)}

输出 JSON Schema：
{schema}

本次新增/变更场景的单场景抽取结果：
{json.dumps(payload, ensure_ascii=False, indent=2)}
"""


__all__ = [
    "build_global_synthesis_prompt",
    "build_incremental_synthesis_prompt",
    "build_scene_extraction_prompt",
]
