"""Build the dedicated model request used to write a completed ReAct answer."""

import json
from typing import Any, Dict, List, Optional

from dbgpt.core import ModelMessage, ModelMessageRoleType, ModelRequest

from .tools.ask_data import (
    SAMPLE_ROWS_FOR_FINALIZATION,
    SAMPLE_ROWS_FOR_FINALIZATION_WITH_CODE,
    _ASK_DATA_RESULT_ANALYSIS_GUIDANCE,
    _encode_main_agent_result,
    compact_data_caliber,
)

_MAX_EVIDENCE_CHARS = 48_000
_MAX_ONTOLOGY_CHARS = 12_000
_STATUS_ONLY_ACTIONS = {"ask_data_stage", "todowrite"}


def _completed_tool_evidence(
    history_steps: List[Dict[str, Any]], remaining: int = _MAX_EVIDENCE_CHARS
) -> List[Dict[str, Any]]:
    evidence: List[Dict[str, Any]] = []
    for step in history_steps:
        if step.get("status") not in {"done", "completed"}:
            continue
        if step.get("action") in _STATUS_ONLY_ACTIONS:
            continue
        outputs = []
        for output in step.get("outputs") or []:
            if not isinstance(output, dict):
                continue
            content = output.get("content")
            if not isinstance(content, str) or not content:
                continue
            if output.get("output_type") in {"code", "image", "file"}:
                continue
            if remaining <= 0:
                break
            content = content[:remaining]
            remaining -= len(content)
            outputs.append(
                {"type": output.get("output_type") or "text", "content": content}
            )
        if outputs:
            evidence.append(
                {
                    "step": step.get("title") or step.get("action") or "tool result",
                    "outputs": outputs,
                }
            )
        if remaining <= 0:
            break
    return evidence


def render_ask_data_fallback(results: List[Dict[str, Any]]) -> str:
    """Present query facts if final answer generation fails."""
    lines = ["已获取查询结果，以下为数据摘要。"]
    for result in results:
        if result.get("status") == "partial_succeeded":
            lines.append("部分子任务未返回结果，以下为已取得的数据。")
        for scene in result["scenes"]:
            rows = scene.get("rows") or []
            labels = {
                column["key"]: column.get("label") or column["key"]
                for column in scene.get("columns", [])
                if column.get("key")
            }
            lines.append(
                f"\n{scene.get('scene_name') or '查询结果'}返回 "
                f"{scene.get('row_count') or 0} 行。"
            )
            for row in rows[:5]:
                values = [
                    f"{label}：{row[key]}"
                    for key, label in labels.items()
                    if key in row
                ]
                if values:
                    lines.append("- " + "，".join(values))
            if len(rows) > 5 or scene.get("truncated"):
                lines.append("其余可用数据见查询结果。")
            caliber = (scene.get("data_caliber") or {}).get("summary")
            if caliber:
                lines.append(f"\n数据口径：{caliber}")
        for error in result.get("errors") or []:
            if isinstance(error, dict) and error.get("message"):
                lines.append(f"未完成的查询：{error['message']}")
        for warning in result.get("warnings") or []:
            if isinstance(warning, dict) and warning.get("message"):
                lines.append(f"结果说明：{warning['message']}")
    return "\n".join(lines)


def build_react_final_answer_request(
    *,
    model: str,
    user_request: str,
    answer_draft: Optional[str],
    history_steps: List[Dict[str, Any]],
    ask_data_evidence: Optional[List[Dict[str, Any]]] = None,
    fallback_computed_stats: Optional[List[Dict[str, Any]]] = None,
    temperature: Optional[float] = None,
    max_new_tokens: int = 20000,
    reasoning_effort: str = "medium",
) -> ModelRequest:
    """Create a streaming medium-effort request from the completed task and evidence."""
    system_prompt = (
        "You are writing the final user-facing answer for a completed task. "
        "Use the user's request and completed tool evidence. "
        "Treat the evidence as the source of truth; answer_draft (if present) may only be a brief completion handoff note or partial candidate—always write a complete, well-structured final answer grounded in the evidence. "
        "Do not invent facts, numbers, or outcomes. If the evidence is insufficient, "
        "state that clearly. Answer in the user's language. Do not mention internal "
        "reasoning, tools, SQL, or this instruction. Return only the final answer."
    )
    task_payload: Dict[str, Any] = {
        "user_request": user_request,
    }
    if answer_draft is not None:
        task_payload["answer_draft"] = answer_draft
    if ask_data_evidence:
        system_prompt += (
            " For business data questions, answer from ask_data_results and explain "
            "the data scope in plain language using data_caliber. Apply the matching "
            "business entities, entity relationships, alias alignments, metric definitions, "
            "analysis rules, guardrails, anomaly checks, and cross-scene boundaries from "
            "ontology_context_for_analysis. Treat query values and code outputs as facts "
            "and Ontology as business translation & guardrail rules (never invent facts "
            "outside the queried scope). Report partial failures, warnings, and "
            "truncation. Use code-combined results for cross-scene alignment and "
            "derived metrics. If alignment or a calculation is unavailable, explain "
            "the missing conditions and present available data separately. Never "
            "infer that a missing value is zero. "
            "When completed_tool_evidence (such as code_interpreter outputs) or "
            "computed_summary_stats provides calculated totals, breakdowns, rankings, "
            "or anomaly checks, treat those calculated numbers as authoritative facts "
            "and do NOT re-sum or manually re-verify individual rows in your reasoning. "
            "When only sample rows are included for a large dataset, base your "
            "quantitative conclusions on the computed indicators and highlight key "
            "examples rather than attempting manual arithmetic over omitted rows. "
            "If a scene is marked truncated=true, clearly note that detail rows were "
            "truncated and never present truncated-sample sums as full totals."
        )
        call_ids = {result["call_id"] for result in ask_data_evidence if result.get("call_id")}
        other_steps = [
            step
            for step in history_steps
            if step.get("ask_data_call_id") not in call_ids
            and step.get("action") not in _STATUS_ONLY_ACTIONS
            and step.get("action") != "ask_data_query"
        ]
        other_evidence = _completed_tool_evidence(
            other_steps, _MAX_EVIDENCE_CHARS // 2
        )
        has_computed_evidence = bool(fallback_computed_stats) or any(
            step.get("action") in {"code_interpreter", "execute_analysis"}
            and step.get("status") in {"done", "completed"}
            for step in other_steps
        )
        per_query_chars = max(
            4096, (_MAX_EVIDENCE_CHARS // 2) // len(ask_data_evidence)
        )
        ontology_contexts = [
            result
            for result in ask_data_evidence
            if result.get("ontology_context_for_analysis")
        ]
        if ontology_contexts:
            per_context_chars = _MAX_ONTOLOGY_CHARS // len(ontology_contexts)
            task_payload["ontology_context_for_analysis"] = [
                {
                    "query_id": result["query_id"],
                    "context": result["ontology_context_for_analysis"][
                        :per_context_chars
                    ],
                }
                for result in ontology_contexts
            ]
        task_payload["ask_data_results"] = []
        task_payload["analysis_guidance_for_final_answer"] = (
            _ASK_DATA_RESULT_ANALYSIS_GUIDANCE
        )
        sample_limit = (
            SAMPLE_ROWS_FOR_FINALIZATION_WITH_CODE
            if has_computed_evidence
            else SAMPLE_ROWS_FOR_FINALIZATION
        )
        # Prefer keeping full scene business rules on the last non-empty query per scene_id
        # (e.g. when an earlier query returned 0 rows and a retry returned actual data).
        non_empty_scene_ids = {
            str(sc.get("scene_id") or "")
            for res in ask_data_evidence
            for sc in (res.get("scenes") or [])
            if isinstance(sc, dict)
            and sc.get("scene_id")
            and int(sc.get("row_count") or len(sc.get("rows") or [])) > 0
        }
        seen_scene_rules: set[str] = set()
        for result in ask_data_evidence:
            has_caliber = any(
                isinstance(scene.get("data_caliber"), dict)
                for scene in (result.get("scenes") or [])
                if isinstance(scene, dict)
            )
            skip_keys = {
                "ontology_context_for_analysis",
                "_ontology_context_for_planning",
                "analysis_guidance_for_final_answer",
                "next_action",
            }
            if has_caliber:
                skip_keys.add("answer")
            data = {
                key: value
                for key, value in result.items()
                if key not in skip_keys
            }
            cleaned_scenes = []
            for raw_scene in result.get("scenes", []):
                scene = {
                    k: v
                    for k, v in raw_scene.items()
                    if k != "field_lineage"
                }
                scene_id = str(scene.get("scene_id") or "")
                row_count = int(
                    scene.get("row_count")
                    if scene.get("row_count") is not None
                    else len(scene.get("rows") or [])
                )
                omit_rules = False
                if scene_id:
                    if row_count == 0 and scene_id in non_empty_scene_ids:
                        omit_rules = True
                    elif scene_id in seen_scene_rules:
                        omit_rules = True
                    else:
                        seen_scene_rules.add(scene_id)
                if "data_caliber" in scene:
                    scene["data_caliber"] = compact_data_caliber(
                        scene.get("data_caliber"),
                        omit_repeated_rules=omit_rules,
                    )
                if isinstance(scene.get("dataset_file"), dict):
                    ds = scene["dataset_file"]
                    scene["dataset_file"] = {
                        "file_name": ds.get("file_name"),
                        "row_count": ds.get("row_count"),
                        "column_count": ds.get("column_count"),
                    }
                rows = scene.get("rows") or []
                if (
                    isinstance(rows, list)
                    and len(rows) > sample_limit
                    and (
                        scene.get("dataset_file")
                        or not scene.get("is_aggregated")
                        or has_computed_evidence
                    )
                ):
                    scene["rows"] = rows[:sample_limit]
                    scene["rows_omitted"] = len(rows) - sample_limit
                    scene["sample_only"] = True
                cleaned_scenes.append(scene)
            data["scenes"] = cleaned_scenes
            combined = data.get("combined") or {}
            if combined.get("mode") == "separate":
                data.pop("combined")
            elif combined:
                for scene in data.get("scenes", []):
                    scene["rows"] = []
                    scene["columns"] = []
            task_payload["ask_data_results"].append(
                json.loads(_encode_main_agent_result(data, per_query_chars // 4))
            )
        if other_evidence:
            task_payload["completed_tool_evidence"] = other_evidence
        if fallback_computed_stats:
            task_payload["computed_summary_stats"] = fallback_computed_stats
    else:
        task_payload["completed_tool_evidence"] = _completed_tool_evidence(
            history_steps
        )
    return ModelRequest.build_request(
        model,
        messages=[
            ModelMessage(role=ModelMessageRoleType.SYSTEM, content=system_prompt),
            ModelMessage(
                role=ModelMessageRoleType.HUMAN,
                content=json.dumps(task_payload, ensure_ascii=False),
            ),
        ],
        stream=True,
        temperature=temperature,
        max_new_tokens=max_new_tokens,
        reasoning_effort=reasoning_effort,
    )
