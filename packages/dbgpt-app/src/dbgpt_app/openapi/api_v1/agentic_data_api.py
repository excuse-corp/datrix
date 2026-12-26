# ruff: noqa: E501

import asyncio
import csv
import io
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from time import monotonic
from typing import TYPE_CHECKING, Any, AsyncGenerator, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import StreamingResponse

from dbgpt._private.config import Config
from dbgpt._private.pydantic import BaseModel as _BaseModel
from dbgpt.agent.core.context import ContextBudgetConfig
from dbgpt.agent.resource.tool.base import tool
from dbgpt.agent.skill.manage import get_skill_manager
from dbgpt.component import ComponentType
from dbgpt.configs.model_config import SKILLS_DIR, resolve_root_path
from dbgpt.core import PromptTemplate
from dbgpt.model.cluster import WorkerManagerFactory
from dbgpt_app.openapi.api_view_model import (
    ConversationVo,
    Result,
)
from dbgpt_app.openapi.api_v1.react_session_state import (
    infer_active_skill_from_messages,
    build_react_task_continuation_prompt,
    is_react_continuation_request,
    is_react_plan_revision_request,
    is_skill_maintenance_request,
    get_existing_ask_data_datasets,
    load_react_session_state,
    maybe_cleanup_expired_ask_data_datasets,
    record_active_skill,
    record_uploaded_attachment,
    recover_react_task_checkpoint_from_messages,
    render_react_session_context,
    restore_react_task_plan,
    save_react_session_state,
    start_react_task_checkpoint,
    update_react_task_checkpoint,
    update_attachment_parse_metadata,
    update_react_session_after_turn,
)
from dbgpt_app.openapi.api_v1.react_finalization import (
    build_react_final_answer_request,
    render_ask_data_fallback,
)
from dbgpt_app.openapi.api_v1.tools.ask_data import (
    compute_deterministic_ask_data_summary,
    evidence_needs_code_analysis,
)
from dbgpt_app.scene.conversation_context import (
    DEFAULT_CONTEXT_TOKEN_BUDGET,
    build_conversation_context,
)
from dbgpt_app.openapi.api_v1.skill_state import (
    normalize_skill_path,
    remove_skill_state,
    set_skill_enabled,
    skill_enabled,
)
from dbgpt_app.openapi.api_v1.upload_limits import MAX_CHAT_UPLOAD_FILES
from dbgpt_serve.utils.auth import UserRequest, get_user_from_headers

router = APIRouter()
CFG = Config()
logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from dbgpt.agent.core.memory.gpts import GptsMemory
    from dbgpt.agent.resource.connector.manager import ConnectorManager
    from dbgpt.agent.resource.tool.base import BaseTool

REACT_AGENT_MEMORY_CACHE: Dict[str, "GptsMemory"] = {}
REACT_ASK_DATA_PENDING: Dict[str, Dict[str, str]] = {}
REACT_AGENT_RUNS: Dict[str, Dict[str, Any]] = {}
REACT_ACTIVE_RUNS_BY_SESSION: Dict[Tuple[str, str], str] = {}
_REACT_RUN_LOCK = threading.Lock()


def _react_run_key(user_id: str, conv_uid: str) -> Tuple[str, str]:
    return str(user_id), str(conv_uid)


def _claim_react_run(
    run_id: str, user_id: str, conv_uid: str
) -> Optional[str]:
    """Atomically reserve one ReAct run for a user and conversation.

    The lock is process-local. Deployments with multiple workers need a shared
    lease store, but this still closes the race between requests in the current
    single-process service.
    """
    key = _react_run_key(user_id, conv_uid)
    with _REACT_RUN_LOCK:
        if run_id in REACT_AGENT_RUNS:
            return run_id

        active_run_id = REACT_ACTIVE_RUNS_BY_SESSION.get(key)
        if active_run_id:
            if active_run_id in REACT_AGENT_RUNS:
                return active_run_id
            REACT_ACTIVE_RUNS_BY_SESSION.pop(key, None)

        REACT_ACTIVE_RUNS_BY_SESSION[key] = run_id
        REACT_AGENT_RUNS[run_id] = {
            "conv_uid": conv_uid,
            "user_id": str(user_id),
            "cancel_event": asyncio.Event(),
            "attachment_service": None,
        }
    return None


def _release_react_run(run_id: str) -> Optional[Dict[str, Any]]:
    """Remove a run and release its session lease exactly once."""
    with _REACT_RUN_LOCK:
        run_state = REACT_AGENT_RUNS.pop(run_id, None)
        if run_state:
            key = _react_run_key(run_state.get("user_id", ""), run_state.get("conv_uid", ""))
            if REACT_ACTIVE_RUNS_BY_SESSION.get(key) == run_id:
                REACT_ACTIVE_RUNS_BY_SESSION.pop(key, None)
        return run_state

DEFAULT_SKILLS_DIR = SKILLS_DIR
PROTECTED_SKILL_NAMES = {
    "csv-data-analysis",
    "document-data-filler",
    "skill-creator",
}
AUTO_DATA_MARKER_PATTERN = re.compile(
    r"###([A-Z0-9_]+)_START###\s*(.*?)\s*###\1_END###", re.DOTALL
)

REACT_STATUS_COMPLETED = "completed"
REACT_STATUS_INCOMPLETE = "incomplete"
REACT_STATUS_FAILED = "failed"
REACT_STATUS_CANCELLED = "cancelled"

REACT_REASON_TERMINATE = "terminate"
REACT_REASON_MAX_STEPS = "max_steps_exceeded"
REACT_REASON_LLM_ERROR = "llm_error"
REACT_REASON_PARSE_ERROR = "parse_error"
REACT_REASON_TOOL_ERROR = "tool_error"
REACT_REASON_TASK_PLAN_INCOMPLETE = "task_plan_incomplete"
REACT_REASON_REPEATED_ACTION = "repeated_action"
REACT_REASON_CANCELLED = "cancelled"
REACT_REASON_EXCEPTION = "exception"
REACT_REASON_STOPPED_WITHOUT_TERMINATE = "stopped_without_terminate"
REACT_REASON_STREAM_IDLE_TIMEOUT = "stream_idle_timeout"

_LLM_ERROR_TEXT_MARKERS = (
    "LLMServer Generate Error",
    "LLM Chat Generrate Error",
    "LLM generate stream is null",
    "APIConnectionError",
    "Connection error",
    "ModelNotFound",
)


def _env_int(
    name: str,
    default: int,
    *,
    min_value: Optional[int] = None,
    max_value: Optional[int] = None,
) -> int:
    raw = os.getenv(name)
    try:
        value = int(raw) if raw not in (None, "") else default
    except Exception:
        value = default
    if min_value is not None:
        value = max(min_value, value)
    if max_value is not None:
        value = min(max_value, value)
    return value


def _looks_like_llm_error_text(text: Any) -> bool:
    if not isinstance(text, str) or not text:
        return False
    return any(marker in text for marker in _LLM_ERROR_TEXT_MARKERS) or bool(
        "Model " in text and " not found" in text
    )


def _is_skill_like_react_task(
    user_input: str,
    pre_matched_skill: Optional[Any] = None,
) -> bool:
    if pre_matched_skill is not None:
        return True
    text = (user_input or "").lower()
    return any(
        marker in text
        for marker in (
            "skill",
            "技能",
            "data-report",
            "report",
            "模板",
            "脚本",
            "优化开发",
        )
    )


def _react_max_steps_for(user_input: str, pre_matched_skill: Optional[Any]) -> int:
    hard_limit = _env_int("DATAMAN_REACT_MAX_STEPS_HARD_LIMIT", 100, min_value=1)
    default_steps = _env_int(
        "DATAMAN_REACT_MAX_STEPS_DEFAULT", 100, min_value=1, max_value=hard_limit
    )
    skill_steps = _env_int(
        "DATAMAN_REACT_MAX_STEPS_SKILL", 100, min_value=1, max_value=hard_limit
    )
    return (
        skill_steps
        if _is_skill_like_react_task(user_input, pre_matched_skill)
        else default_steps
    )


def _react_llm_error_limit() -> int:
    return _env_int("DATAMAN_REACT_LLM_ERROR_LIMIT", 2, min_value=1)


def _react_parse_error_limit() -> int:
    # One initial response plus one format-correction retry.
    return _env_int("DATAMAN_REACT_PARSE_ERROR_LIMIT", 2, min_value=1)


def _react_same_action_repeat_limit() -> int:
    return _env_int("DATAMAN_REACT_SAME_ACTION_REPEAT_LIMIT", 3, min_value=1)


def _react_stream_idle_timeout() -> int:
    return _env_int("DATAMAN_REACT_STREAM_IDLE_TIMEOUT", 300, min_value=0)


def _react_step_counts(history_steps: List[Dict[str, Any]]) -> Dict[str, int]:
    completed_steps = sum(1 for item in history_steps if item.get("status") == "done")
    failed_steps = sum(1 for item in history_steps if item.get("status") == "failed")
    cancelled_steps = sum(
        1 for item in history_steps if item.get("status") == REACT_STATUS_CANCELLED
    )
    return {
        "steps_count": len(history_steps),
        "completed_steps": completed_steps,
        "failed_steps": failed_steps,
        "cancelled_steps": cancelled_steps,
    }


def _has_open_task_plan(todo_list: List[Dict[str, Any]]) -> bool:
    return any(
        item.get("status") in {"pending", "in_progress", "failed"}
        for item in todo_list or []
    )


def _should_directly_finalize_ask_data(
    action_output: Any,
    *,
    requested_call_id: Optional[str],
    evidence: Optional[Dict[str, Any]],
    cancelled: bool,
    has_open_tasks: bool,
    has_active_skill: bool,
    has_pending_query: bool,
) -> bool:
    return bool(
        action_output.action == "ask_data_query"
        and action_output.is_exe_success
        and requested_call_id
        and evidence
        and evidence.get("scenes")
        and not evidence_needs_code_analysis(evidence)
        and not cancelled
        and not has_open_tasks
        and not has_active_skill
        and not has_pending_query
    )


def _last_execution_step(
    history_steps: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Return the last executed step, ignoring todo bookkeeping updates."""
    for step in reversed(history_steps or []):
        if step.get("action") != "todowrite":
            return step
    return None


def _detect_streamed_react_action(streamed_text: str) -> Optional[str]:
    """Detect a completed `Action: <tool>` line from streamed visible ReAct text.

    Requires a newline or `Action Input` after the action name so partially
    streamed tokens (e.g. `Action: code` before `_interpreter`) never misfire.
    """
    if not streamed_text:
        return None
    cleaned = re.sub(
        r"```+\s*vis-thinking[\s\S]*?```+",
        "",
        streamed_text,
        flags=re.IGNORECASE,
    )
    match = re.search(
        r"(?:^|\n)\s*Action\s*:\s*([a-zA-Z0-9_.-]+)[ \t]*(?:\r?\n|Action\s+Input\b)",
        cleaned,
    )
    if not match:
        return None
    return match.group(1).strip() or None


def _live_action_step_spec(action_name: str) -> tuple[str, str, str, bool]:
    """Map a detected ReAct action to `(title, detail, sse_action, is_transient)`."""
    normalized = (action_name or "").strip().lower()
    if normalized == "terminate":
        return ("正在整理结果", "即将生成最终回复", "react_thinking", True)
    if normalized == "ask_data_query":
        return ("正在准备业务查询", "正在构建业务数据查询请求", "react_thinking", True)
    if normalized == "todowrite":
        return ("正在更新任务规划", "正在整理执行步骤", "react_thinking", True)
    return (action_name.strip(), "Thought/Action/Observation", action_name.strip(), False)


def _extract_terminate_result(raw_content: str, parser: Any) -> tuple[str, bool]:
    """Extract the `result` string from a ReAct terminate output.

    Returns `(content, strictly_parsed)`:
    - `(result, True)` when `Action Input` parses cleanly as JSON with a `result` key.
    - `(recovered, False)` when a fallback strips a malformed `{"result": "..."}` wrapper
      (e.g. unescaped quotes inside Markdown) so raw `vis-thinking` / `Action: terminate`
      syntax never leaks into the finalizer draft.
    """
    text = raw_content or ""
    action_input: Any = None
    try:
        steps = parser.parse(text)
        if steps:
            action_input = steps[0].action_input
    except Exception:
        action_input = None

    if action_input is not None:
        try:
            parsed_input = (
                json.loads(action_input)
                if isinstance(action_input, str)
                else action_input
            )
            if isinstance(parsed_input, dict) and "result" in parsed_input:
                return str(parsed_input["result"]), True
        except Exception:
            pass
        if isinstance(action_input, str):
            stripped = action_input.strip()
            m = re.match(
                r'^\{\s*"result"\s*:\s*"([\s\S]*)"\s*\}\s*$',
                stripped,
            )
            if m:
                recovered = (
                    m.group(1)
                    .replace('\\"', '"')
                    .replace("\\n", "\n")
                    .replace("\\t", "\t")
                    .replace("\\\\", "\\")
                )
                return recovered, False
    return text, False


def _should_stream_react_result_directly(
    *,
    completed: bool,
    terminated: bool,
    result_parsed: bool,
    final_content: str,
    ask_data_evidence: Optional[List[Dict[str, Any]]],
) -> bool:
    """Skip the extra finalization LLM pass when it has nothing to add.

    The finalization pass exists to merge AskData evidence (data caliber,
    ontology context) into the answer. When this turn made no AskData query and
    the agent already returned a complete terminate result, re-writing it only
    repeats the same answer.
    """
    return bool(
        completed
        and terminated
        and result_parsed
        and (final_content or "").strip()
        and not ask_data_evidence
    )


async def _resolve_llm_model_name(
    llm_client: Any, preferred_model_name: Optional[str]
) -> Optional[str]:
    """Use the conversation's selected model without an unnecessary model-list call."""
    if preferred_model_name:
        return preferred_model_name
    models = await llm_client.models()
    if not models:
        return None
    from dbgpt_serve.model.api.endpoints import order_llm_model_names

    ordered = order_llm_model_names(
        m.model for m in models if getattr(m, "model", None)
    )
    return ordered[0] if ordered else None


def _todo_is_report_like(value: Optional[str]) -> bool:
    text = (value or "").strip().lower()
    return any(
        keyword in text
        for keyword in (
            "report",
            "html",
            "dashboard",
            "visual",
            "visualization",
            "图表",
            "报告",
            "报表",
            "可视化",
            "渲染",
            "展示",
        )
    )


def _should_advance_todo_after_action(
    todo_list: List[Dict[str, Any]], action_name: Optional[str], observation: Any
) -> bool:
    """Only infer report-task completion from a successful HTML render.

    Other plan items require an explicit todowrite status update. A planned
    transition or an unrelated tool call is not evidence that a task finished.
    """
    if (action_name or "").strip().lower() != "html_interpreter":
        return False

    active_todo = next(
        (item for item in todo_list if item.get("status") == "in_progress"), None
    )
    if not active_todo or not _todo_is_report_like(active_todo.get("content")):
        return False

    parsed = observation
    if isinstance(observation, str):
        try:
            parsed = json.loads(observation)
        except (TypeError, ValueError):
            return False
    if not isinstance(parsed, dict):
        return False

    chunks = parsed.get("chunks")
    return isinstance(chunks, list) and any(
        isinstance(chunk, dict)
        and chunk.get("output_type") == "html"
        and isinstance(chunk.get("content"), str)
        and bool(chunk["content"].strip())
        for chunk in chunks
    )


def _last_failed_step_error_type(history_steps: List[Dict[str, Any]]) -> Optional[str]:
    for item in reversed(history_steps):
        if item.get("status") != "failed":
            continue
        error_type = item.get("error_type")
        if error_type:
            return str(error_type)
        step_text = "\n".join(
            str(part)
            for part in (
                item.get("thought"),
                item.get("detail"),
                item.get("action"),
                item.get("error_message"),
                item.get("outputs"),
            )
            if part
        )
        if _looks_like_llm_error_text(step_text):
            return REACT_REASON_LLM_ERROR
        if not item.get("action"):
            return REACT_REASON_PARSE_ERROR
        return REACT_REASON_TOOL_ERROR
    return None


def _mark_recovered_parse_errors(
    history_steps: List[Dict[str, Any]],
) -> List[str]:
    """Mark prior parse failures as recovered while preserving their error records."""
    recovered_ids = []
    for item in history_steps:
        if (
            item.get("status") == "failed"
            and item.get("error_type") == REACT_REASON_PARSE_ERROR
            and not item.get("retry_resolved")
        ):
            item["retry_resolved"] = True
            if item.get("id"):
                recovered_ids.append(str(item["id"]))
    return recovered_ids


def _react_outcome_payload(
    *,
    status: str,
    termination_reason: str,
    history_steps: List[Dict[str, Any]],
    max_steps: int,
    error_message: Optional[str] = None,
) -> Dict[str, Any]:
    summary = _react_step_counts(history_steps)
    return {
        "status": status,
        "termination_reason": termination_reason,
        "error_message": error_message,
        "max_steps": max_steps,
        **summary,
    }


def _compute_react_run_outcome(
    reply: Any,
    history_steps: List[Dict[str, Any]],
    todo_list: List[Dict[str, Any]],
    max_steps: int,
) -> Dict[str, Any]:
    action_report = getattr(reply, "action_report", None)
    reply_content = getattr(reply, "content", "") or ""
    reply_success = bool(getattr(reply, "success", True))

    if not reply_success:
        error_message = getattr(action_report, "error_message", None) or reply_content
        error_type = getattr(action_report, "error_type", None)
        if error_type == REACT_REASON_REPEATED_ACTION:
            return _react_outcome_payload(
                status=REACT_STATUS_INCOMPLETE,
                termination_reason=REACT_REASON_REPEATED_ACTION,
                history_steps=history_steps,
                max_steps=max_steps,
                error_message=error_message,
            )
        if error_type == REACT_REASON_PARSE_ERROR:
            reason = REACT_REASON_PARSE_ERROR
        elif error_type == REACT_REASON_LLM_ERROR or _looks_like_llm_error_text(
            error_message
        ):
            reason = REACT_REASON_LLM_ERROR
        else:
            reason = (
                _last_failed_step_error_type(history_steps) or REACT_REASON_EXCEPTION
            )
        return _react_outcome_payload(
            status=REACT_STATUS_FAILED,
            termination_reason=reason,
            history_steps=history_steps,
            max_steps=max_steps,
            error_message=error_message,
        )

    if action_report and getattr(action_report, "terminate", False):
        return _react_outcome_payload(
            status=REACT_STATUS_COMPLETED,
            termination_reason=REACT_REASON_TERMINATE,
            history_steps=history_steps,
            max_steps=max_steps,
        )

    if action_report and not getattr(action_report, "is_exe_success", True):
        error_type = getattr(action_report, "error_type", None)
        if error_type == REACT_REASON_REPEATED_ACTION:
            return _react_outcome_payload(
                status=REACT_STATUS_INCOMPLETE,
                termination_reason=REACT_REASON_REPEATED_ACTION,
                history_steps=history_steps,
                max_steps=max_steps,
                error_message=getattr(action_report, "error_message", None)
                or getattr(action_report, "content", None),
            )
        reason = (
            REACT_REASON_LLM_ERROR
            if error_type == REACT_REASON_LLM_ERROR
            else REACT_REASON_PARSE_ERROR
            if error_type == REACT_REASON_PARSE_ERROR
            else REACT_REASON_TOOL_ERROR
        )
        return _react_outcome_payload(
            status=REACT_STATUS_FAILED,
            termination_reason=reason,
            history_steps=history_steps,
            max_steps=max_steps,
            error_message=getattr(action_report, "error_message", None)
            or getattr(action_report, "content", None),
        )

    reason = (
        REACT_REASON_MAX_STEPS
        if len(history_steps) >= max_steps
        else REACT_REASON_STOPPED_WITHOUT_TERMINATE
    )
    return _react_outcome_payload(
        status=REACT_STATUS_INCOMPLETE,
        termination_reason=reason,
        history_steps=history_steps,
        max_steps=max_steps,
    )


def _final_content_for_outcome(final_content: str, outcome: Dict[str, Any]) -> str:
    status = outcome.get("status")
    reason = outcome.get("termination_reason")
    error_message = (outcome.get("error_message") or "").strip()
    if status == REACT_STATUS_COMPLETED:
        return final_content or "任务已完成。"
    if status == REACT_STATUS_FAILED:
        if reason == REACT_REASON_LLM_ERROR:
            base = "任务失败：模型调用失败，已停止执行。"
        elif reason == REACT_REASON_PARSE_ERROR:
            base = "任务失败：模型连续返回无法解析的 ReAct 格式。"
        else:
            base = "任务失败：执行过程中出现错误。"
        return f"{base}\n{error_message}".strip() if error_message else base
    if reason == REACT_REASON_MAX_STEPS:
        return "任务未完成：已达到最大执行轮数，未收到 terminate。"
    if reason == REACT_REASON_TASK_PLAN_INCOMPLETE:
        return final_content or "任务未完成：执行流结束时仍有计划项未完成。"
    if reason == REACT_REASON_REPEATED_ACTION:
        return "任务未完成：检测到连续重复动作且没有新的有效产出。"
    return final_content or "任务未完成：执行流结束但未收到 terminate。"


def _should_handle_pending_ask_data(
    pending_ask_data: Optional[Dict[str, Any]],
    user_id: str,
    *,
    is_continuation: bool,
    active_task: Any,
) -> bool:
    if not pending_ask_data or pending_ask_data.get("user_id") != user_id:
        return False
    return not (is_continuation and isinstance(active_task, dict))


def _skill_root_name(file_path: str) -> str:
    parts = PurePosixPath(str(file_path or "")).parts
    if not parts:
        return ""
    if parts[0] == "user" and len(parts) > 1:
        return parts[1]
    if parts[0] == "claude" and len(parts) > 1:
        return parts[1]
    return parts[0]


def _is_protected_skill_path(file_path: str, skill_name: Optional[str] = None) -> bool:
    root_name = _skill_root_name(file_path)
    name = skill_name or root_name
    parts = PurePosixPath(str(file_path or "")).parts
    return bool(
        name in PROTECTED_SKILL_NAMES
        or root_name in PROTECTED_SKILL_NAMES
        or (parts and parts[0] == "claude")
    )


def _skill_category(file_path: str, skill_name: Optional[str] = None) -> str:
    parts = PurePosixPath(str(file_path or "")).parts
    if _is_protected_skill_path(file_path, skill_name):
        return "official"
    if parts and parts[0] == "claude":
        return "official"
    return "personal"


def _resolve_skill_delete_target(file_path: str) -> Tuple[Path, str]:
    skills_dir = Path(DEFAULT_SKILLS_DIR).expanduser().resolve()
    rel_path = normalize_skill_path(file_path, skills_dir=str(skills_dir))
    target = (skills_dir / rel_path).resolve()
    try:
        target.relative_to(skills_dir)
    except Exception as exc:
        raise ValueError("Invalid skill file path") from exc

    if not target.exists():
        raise FileNotFoundError("Skill file not found")

    delete_target = target
    if target.is_file() and target.name == "SKILL.md":
        delete_target = target.parent
    return delete_target, rel_path


def _skill_tool_text_result(content: str) -> str:
    return json.dumps(
        {"chunks": [{"output_type": "text", "content": content}]},
        ensure_ascii=False,
    )


def _skill_file_for_state(skill_path: str) -> str:
    path = Path(skill_path).expanduser().resolve()
    skill_md = path / "SKILL.md"
    return str(skill_md if skill_md.is_file() else path)


def _skill_unavailable_message(skill_name: str, skill_manager: Any) -> Optional[str]:
    try:
        skill_path = skill_manager._get_skill_path(skill_name)
    except Exception:
        return None

    if not skill_path or not Path(skill_path).expanduser().exists():
        return f"Skill '{skill_name}' no longer exists"
    try:
        if not skill_enabled(
            _skill_file_for_state(skill_path), skills_dir=DEFAULT_SKILLS_DIR
        ):
            return f"Skill '{skill_name}' is disabled"
    except Exception:
        return None
    return None


async def _resolve_model_context_tokens(
    llm_client: Any, model_name: Optional[str]
) -> Optional[int]:
    """Resolve model context window from runtime model metadata."""
    if not llm_client or not model_name:
        return None

    try:
        metadata = await llm_client.get_model_metadata(model_name)
        context_length = getattr(metadata, "context_length", None)
        if isinstance(context_length, int) and context_length > 0:
            return context_length
    except Exception:
        logger.debug(
            "Failed to resolve context window for model %s", model_name, exc_info=True
        )
    return None


async def _load_context_budget_config(
    llm_client: Any = None,
    model_name: Optional[str] = None,
) -> ContextBudgetConfig:
    """Build context budget config from app TOML and model metadata."""
    defaults = ContextBudgetConfig()

    def _value(agent_context: Any, field_name: str, default: Any) -> Any:
        if agent_context is None:
            return default
        value = getattr(agent_context, field_name, default)
        return default if value is None else value

    try:
        app_config = CFG.SYSTEM_APP.config.configs.get("app_config")
        web_config = getattr(getattr(app_config, "service", None), "web", None)
        agent_context = getattr(web_config, "agent_context", None)
        max_context_tokens = _value(
            agent_context, "max_context_tokens", defaults.max_context_tokens
        )
        return ContextBudgetConfig(
            max_context_tokens=max_context_tokens,
            warning_threshold=_value(
                agent_context, "warning_threshold", defaults.warning_threshold
            ),
            error_threshold=_value(
                agent_context, "error_threshold", defaults.error_threshold
            ),
            critical_threshold=_value(
                agent_context, "critical_threshold", defaults.critical_threshold
            ),
            reserved_tokens=_value(
                agent_context, "reserved_tokens", defaults.reserved_tokens
            ),
            min_keep_recent_rounds=_value(
                agent_context,
                "min_keep_recent_rounds",
                defaults.min_keep_recent_rounds,
            ),
            max_compact_failures=_value(
                agent_context,
                "max_compact_failures",
                defaults.max_compact_failures,
            ),
            max_observation_age_rounds=_value(
                agent_context,
                "max_observation_age_rounds",
                defaults.max_observation_age_rounds,
            ),
            truncated_observation_max_chars=(
                _value(
                    agent_context,
                    "truncated_observation_max_chars",
                    defaults.truncated_observation_max_chars,
                )
            ),
            min_keep_tokens=_value(
                agent_context,
                "min_keep_tokens",
                defaults.min_keep_tokens,
            ),
        )
    except Exception:
        logger.debug(
            "Failed to load agent context config; using defaults", exc_info=True
        )
        return defaults


def _json_load_object(value: str) -> Any:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        start = text.find("{")
        if start < 0:
            return None
        try:
            payload, _ = json.JSONDecoder().raw_decode(text[start:])
            return payload
        except Exception:
            return None


def _extract_ask_data_payload(
    value: Any, *, depth: int = 0
) -> Optional[Dict[str, Any]]:
    if depth > 5 or value is None:
        return None
    if isinstance(value, str):
        parsed = _json_load_object(value)
        if parsed is None:
            return None
        return _extract_ask_data_payload(parsed, depth=depth + 1)
    if not isinstance(value, dict):
        return None
    if value.get("status") and (
        isinstance(value.get("scenes"), list)
        or isinstance(value.get("results"), list)
        or isinstance(value.get("scene_summaries"), list)
    ):
        return value
    chunks = value.get("chunks")
    if isinstance(chunks, list):
        for chunk in reversed(chunks):
            if isinstance(chunk, dict):
                nested = _extract_ask_data_payload(
                    chunk.get("content"), depth=depth + 1
                )
                if nested:
                    return nested
    for key in ("content", "data", "payload", "result"):
        nested = _extract_ask_data_payload(value.get(key), depth=depth + 1)
        if nested:
            return nested
    return None


def _extract_auto_data_markers(text: str) -> tuple[str, Dict[str, str]]:
    """Extract generic marker blocks from script output text.

    Marker format:
        ###KEY_START###...###KEY_END###
    """

    if not text or "###" not in text:
        return text, {}

    extracted: Dict[str, str] = {}

    def _replace(match: re.Match) -> str:
        key = match.group(1)
        value = match.group(2).strip()
        if value:
            extracted[key] = value
        return ""

    cleaned = AUTO_DATA_MARKER_PATTERN.sub(_replace, text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, extracted


def _parse_connector_ids(ext_info: Optional[Dict[str, Any]]) -> List[str]:
    """Extract connector IDs from ``ext_info``.

    Supports two shapes:
    - ``ext_info.connector_ids`` — a list of UUID strings (preferred).
    - ``ext_info.connector_id``  — a single UUID string (legacy back-compat).

    Returns an empty list when no valid IDs are found.
    """
    if not ext_info or not isinstance(ext_info, dict):
        return []
    raw_ids = ext_info.get("connector_ids")
    if isinstance(raw_ids, list):
        return [cid for cid in raw_ids if isinstance(cid, str) and cid]
    legacy = ext_info.get("connector_id")
    if isinstance(legacy, str) and legacy:
        return [legacy]
    return []


def _parse_scene_ids(ext_info: Optional[Dict[str, Any]]) -> List[str]:
    """Extract AskData scene IDs pinned by the user from ``ext_info``."""
    if not ext_info or not isinstance(ext_info, dict):
        return []
    raw_ids = ext_info.get("scene_ids")
    candidates: List[Any] = []
    if isinstance(raw_ids, list):
        candidates = raw_ids
    else:
        legacy = ext_info.get("scene_id")
        if isinstance(legacy, str) and legacy.strip():
            candidates = [legacy]
    result: List[str] = []
    for item in candidates:
        if not isinstance(item, str):
            continue
        scene_id = item.strip()
        if scene_id and scene_id not in result:
            result.append(scene_id)
        if len(result) >= 10:
            break
    return result


def _validate_requested_scene_ids(
    requested_scene_ids: List[str],
    principal: Any,
) -> List[str]:
    """Ensure every pinned scene_id is authorized for the caller and active."""
    if not requested_scene_ids:
        return []
    from dbgpt_app.scene.ask_data.api import scenes as ask_data_scenes

    authorizer = getattr(ask_data_scenes, "_authorizer", None)
    if authorizer is not None and principal is not None:
        unauthorized = [
            scene_id
            for scene_id in requested_scene_ids
            if not principal.can_access_scene(scene_id)
        ]
        if unauthorized:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "SCENE_ACCESS_FORBIDDEN",
                    "message": "您没有访问所选查数场景的权限，请刷新页面后重试。",
                    "scene_ids": unauthorized,
                },
            )

    visible_ids = {
        snapshot.scene_id
        for snapshot in ask_data_scenes.visible_active_snapshots(principal)
    }
    unavailable = [
        scene_id for scene_id in requested_scene_ids if scene_id not in visible_ids
    ]
    if unavailable:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "SCENE_NOT_ACTIVE",
                "message": "所选查数场景已停用或不可用，请刷新页面后重试。",
                "scene_ids": unavailable,
            },
        )
    return requested_scene_ids


def _select_connector_tools(
    connector_ids: List[str],
    connector_manager: Optional["ConnectorManager"],
) -> Tuple[List["BaseTool"], List[str]]:
    """Resolve connector_ids to flat list of BaseTool ready for ToolPack injection.

    Internally each connector is an MCPToolPack containing multiple BaseTool
    (one per MCP server tool). We flatten here so callers can directly compose
    them into a parent ToolPack without nesting issues -- nested ResourcePack
    would otherwise be inserted as a single dict entry under pack.name,
    making prefixed tool names un-lookup-able from the outer ToolPack.

    Args:
        connector_ids: IDs the user selected in the frontend.
        connector_manager: A :class:`ConnectorManager` instance (or ``None``).

    Returns:
        A tuple of ``(tools, missing_ids)`` where *tools* is the flat list
        of :class:`BaseTool` objects (each one a single MCP tool with its
        server URL captured in the call closure) and *missing_ids* lists
        IDs that could not be resolved (e.g. deleted mid-conversation).
    """
    from dbgpt.agent.resource.tool.base import BaseTool

    tools: List["BaseTool"] = []
    missing_ids: List[str] = []
    if connector_manager is None or not connector_ids:
        return tools, missing_ids
    for cid in connector_ids:
        pack = connector_manager.get_connector_tools(cid)
        if pack is None:
            missing_ids.append(cid)
            continue
        # Flatten: extract BaseTool instances from the pack
        for sub_tool in pack.sub_resources:
            if isinstance(sub_tool, BaseTool):
                tools.append(sub_tool)
    return tools, missing_ids


def _as_base_tool(tool_like: Any) -> Optional["BaseTool"]:
    """Return the underlying BaseTool for direct tool callables or BaseTool objects."""
    from dbgpt.agent.resource.tool.base import BaseTool

    if isinstance(tool_like, BaseTool):
        return tool_like
    wrapped = getattr(tool_like, "_tool", None)
    if isinstance(wrapped, BaseTool):
        return wrapped
    return None


def _render_tool_parameters(tool_resource: "BaseTool") -> str:
    """Render exact Action Input schema from the registered tool metadata."""
    if not tool_resource.args:
        return "{}"
    parts: List[str] = []
    for name, meta in tool_resource.args.items():
        arg_type = getattr(meta, "type", None) or "any"
        required = "required" if getattr(meta, "required", True) else "optional"
        description = (
            getattr(meta, "description", None) or getattr(meta, "title", None) or name
        )
        if len(description) > 120:
            description = description[:117] + "..."
        parts.append(f'"{name}": <{arg_type}, {required}, {description}>')
    return "{" + ", ".join(parts) + "}"


def _render_direct_tool_schema_prompt(
    title: str,
    tools: List[Any],
    *,
    extra_rules: Optional[List[str]] = None,
) -> str:
    """Render direct-call tool schemas that are otherwise easy to omit from prompts.

    The ReAct agent uses text protocol instead of native function-calling, so every
    directly callable runtime tool must have its exact Action Input schema in the
    system prompt.  This renderer consumes the same Tool metadata used by ToolPack
    execution to avoid hand-written schema drift.
    """
    rendered_tools = []
    for item in tools:
        tool_resource = _as_base_tool(item)
        if tool_resource is None:
            continue
        rendered_tools.append(
            f"- **{tool_resource.name}**: {tool_resource.description}\n"
            f"  Parameters: {_render_tool_parameters(tool_resource)}"
        )
    if not rendered_tools:
        return ""
    lines = [
        f"## {title}",
        "These tools are directly callable with `Action: <tool_name>`. Use the exact parameter names shown below.",
        *rendered_tools,
    ]
    if extra_rules:
        lines.extend(extra_rules)
    return "\n".join(lines)


async def _execute_skill_script_impl(
    skill_name: str, script_name: str, args: dict
) -> str:
    """Execute a script from a skill (implementation)."""
    skill_manager = get_skill_manager(CFG.SYSTEM_APP)
    unavailable = _skill_unavailable_message(skill_name, skill_manager)
    if unavailable:
        return _skill_tool_text_result(unavailable)
    result = await skill_manager.execute_script(skill_name, script_name, args)
    return result


@tool(
    description='执行技能中的脚本。参数: {"skill_name": "技能名称", '
    '"script_name": "脚本名称", "args": {参数}}'
)
async def execute_skill_script(skill_name: str, script_name: str, args: dict) -> str:
    """Execute a script from a skill."""
    return await _execute_skill_script_impl(skill_name, script_name, args)


@tool(
    description="获取技能资源文件内容。"
    "根据路径读取技能中的参考文档、配置文件等非脚本资源。"
    '参数: {"skill_name": "技能名称", "resource_path": "资源路径"}'
    "\\n示例:"
    '\\n- 读取参考文档: {"skill_name": "my-skill", '
    '"resource_path": "references/analysis_framework.md"}'
    "\n注意: 执行脚本请使用 shell_interpreter 工具"
)
async def get_skill_resource(
    skill_name: str, resource_path: str, args: Optional[dict] = None
) -> str:
    from dbgpt.agent.skill.manage import get_skill_manager

    try:
        sm = get_skill_manager(CFG.SYSTEM_APP)
        unavailable = _skill_unavailable_message(skill_name, sm)
        if unavailable:
            return json.dumps(
                {"error": True, "message": unavailable},
                ensure_ascii=False,
            )
        result = await sm.get_skill_resource(skill_name, resource_path, args or {})
        return result
    except Exception as e:
        import json

        return json.dumps(
            {"error": True, "message": f"Error: {str(e)}"},
            ensure_ascii=False,
        )


@tool(
    description="执行技能scripts目录下的脚本文件。参数: "
    '{"skill_name": "技能名称", "script_file_name": "脚本文件名", "args": {参数}}'
)
async def execute_skill_script_file(
    skill_name: str, script_file_name: str, args: Optional[dict] = None
) -> str:
    """Execute a script file from a skill's scripts directory."""
    from dbgpt.agent.skill.manage import get_skill_manager

    try:
        sm = get_skill_manager(CFG.SYSTEM_APP)
        unavailable = _skill_unavailable_message(skill_name, sm)
        if unavailable:
            return _skill_tool_text_result(unavailable)
        result = await sm.execute_skill_script_file(
            skill_name, script_file_name, args or {}
        )
        return result
    except Exception as e:
        import json

        return json.dumps(
            {"chunks": [{"output_type": "text", "content": f"Error: {str(e)}"}]},
            ensure_ascii=False,
        )


@router.get("/v1/skills/list", response_model=Result)
async def list_skills(
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """List all available skills from the skills directory.

    Returns a list of skills with their metadata, including:
    - id: Unique identifier for the skill
    - name: Display name of the skill
    - description: Brief description of what the skill does
    - version: Skill version
    - author: Skill author
    - skill_type: Type of skill (e.g., data_analysis, chat, coding)
    - tags: List of tags for categorization
    - type: 'official' for claude/ directory, 'personal' for user/ directory
    - file_path: Relative path to the skill file
    """
    from dbgpt.agent.skill.loader import SkillLoader

    skills_data = []
    skills_dir = DEFAULT_SKILLS_DIR
    skills_dir_resolved = Path(skills_dir).expanduser().resolve()

    try:
        loader = SkillLoader()
        skills = loader.load_skills_from_directory(skills_dir, recursive=True)

        for skill in skills:
            if not skill or not skill.metadata:
                continue

            metadata = skill.metadata
            # Determine if the skill is official or personal based on file path
            file_path = getattr(metadata, "file_path", None) or ""
            if not file_path and hasattr(skill, "_config"):
                file_path = skill._config.get("file_path", "")

            # Convert absolute file_path to relative (relative to skills_dir)
            if file_path:
                try:
                    file_path = str(
                        Path(file_path)
                        .expanduser()
                        .resolve()
                        .relative_to(skills_dir_resolved)
                    )
                except Exception:
                    pass

            skill_type_category = _skill_category(file_path, metadata.name)
            is_protected = _is_protected_skill_path(file_path, metadata.name)
            enabled = True
            if file_path:
                try:
                    enabled = skill_enabled(
                        file_path, skills_dir=str(skills_dir_resolved)
                    )
                except Exception:
                    enabled = True

            # Get skill_type value
            skill_type_val = metadata.skill_type
            if hasattr(skill_type_val, "value"):
                skill_type_val = skill_type_val.value

            skill_info = {
                "id": metadata.name,
                "name": metadata.name,
                "description": metadata.description or "",
                "version": getattr(metadata, "version", "1.0.0") or "1.0.0",
                "author": getattr(metadata, "author", None),
                "skill_type": skill_type_val,
                "tags": getattr(metadata, "tags", []) or [],
                "type": skill_type_category,
                "file_path": file_path,
                "enabled": enabled,
                "deletable": not is_protected,
            }
            skills_data.append(skill_info)

        # Sort skills: official first, then by name
        skills_data.sort(key=lambda x: (0 if x["type"] == "official" else 1, x["name"]))

        return Result.succ(skills_data)
    except Exception as e:
        logger.exception("Failed to load skills from directory")
        return Result.failed(code="E5001", msg=f"Failed to load skills: {str(e)}")


@router.get("/v1/skills/detail", response_model=Result)
async def skill_detail(
    skill_name: str = Query("", description="Skill name"),
    file_path: str = Query("", description="Skill file path"),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Load a skill detail, including file tree and SKILL.md content."""
    if not file_path:
        return Result.failed(code="E4001", msg="file_path is required")

    skills_dir = Path(DEFAULT_SKILLS_DIR).expanduser().resolve()

    # Always treat file_path as relative to skills_dir.
    # If an absolute path was provided (legacy), try to make it relative first.
    fp = Path(file_path).expanduser()
    if fp.is_absolute():
        try:
            fp = fp.resolve().relative_to(skills_dir)
        except Exception:
            return Result.failed(code="E4002", msg="Invalid skill file path")
    target = (skills_dir / fp).resolve()

    # Security: ensure target is under skills_dir
    try:
        target.relative_to(skills_dir)
    except Exception:
        return Result.failed(code="E4002", msg="Invalid skill file path")

    if not target.exists():
        return Result.failed(code="E4040", msg="Skill file not found")

    root_dir = target if target.is_dir() else target.parent

    def build_tree(path: Path, base: Path) -> Dict[str, Any]:
        rel = path.relative_to(base)
        node: Dict[str, Any] = {
            "title": path.name,
            "key": str(rel),
        }
        if path.is_dir():
            children = sorted(
                [p for p in path.iterdir() if not p.name.startswith(".")],
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
            node["children"] = [build_tree(child, base) for child in children]
        return node

    tree = build_tree(root_dir, root_dir)

    skill_md_path = root_dir / "SKILL.md"
    frontmatter = ""
    instructions = ""
    raw_content = ""
    content_type = ""

    if skill_md_path.exists():
        raw_content = skill_md_path.read_text(encoding="utf-8")
        content_type = "skill_md"
        content = raw_content.strip()
        if content.startswith("---"):
            parts = content.split("---", 2)
            if len(parts) >= 3:
                frontmatter = parts[1].strip()
                instructions = parts[2].strip()
            else:
                instructions = content
        else:
            instructions = content
    elif target.is_file():
        raw_content = target.read_text(encoding="utf-8")
        suffix = target.suffix.lower()
        if suffix in {".yaml", ".yml"}:
            content_type = "yaml"
            frontmatter = raw_content
        elif suffix == ".json":
            content_type = "json"
            frontmatter = raw_content
        else:
            content_type = "text"
            instructions = raw_content

    metadata: Dict[str, Any] = {}
    try:
        from dbgpt.agent.skill.loader import SkillLoader

        loader = SkillLoader()
        skill = loader.load_skill_from_file(str(target))
        if skill and getattr(skill, "metadata", None):
            try:
                metadata = skill.metadata.to_dict()  # type: ignore[attr-defined]
            except Exception:
                metadata = {
                    "name": getattr(skill.metadata, "name", ""),
                    "description": getattr(skill.metadata, "description", ""),
                    "version": getattr(skill.metadata, "version", ""),
                    "author": getattr(skill.metadata, "author", ""),
                    "skill_type": getattr(skill.metadata, "skill_type", ""),
                    "tags": getattr(skill.metadata, "tags", []) or [],
                }
    except Exception:
        metadata = {}

    if not frontmatter and metadata:
        frontmatter = "\n".join(
            [
                f"name: {metadata.get('name', '')}",
                f"description: {metadata.get('description', '')}",
                f"version: {metadata.get('version', '')}",
                f"author: {metadata.get('author', '')}",
                f"skill_type: {metadata.get('skill_type', '')}",
            ]
        ).strip()

    display_path = str(target)
    display_root = str(root_dir)
    try:
        display_path = str(target.relative_to(skills_dir))
        display_root = str(root_dir.relative_to(skills_dir))
    except Exception:
        pass

    return Result.succ(
        {
            "skill_name": skill_name or metadata.get("name", ""),
            "file_path": display_path,
            "root_dir": display_root,
            "tree": tree,
            "frontmatter": frontmatter,
            "instructions": instructions,
            "raw_content": raw_content,
            "content_type": content_type,
            "metadata": metadata,
        }
    )


@router.post("/v1/skills/toggle", response_model=Result)
async def toggle_skill(
    payload: Dict[str, Any] = Body(...),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Enable or disable a skill for selection and ReAct auto-matching."""
    file_path = str(payload.get("file_path") or "").strip()
    skill_name = str(payload.get("skill_name") or payload.get("name") or "").strip()
    if not file_path:
        return Result.failed(code="E4001", msg="file_path is required")
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        return Result.failed(code="E4002", msg="enabled must be a boolean")

    try:
        state_entry = set_skill_enabled(
            file_path,
            enabled,
            skill_name=skill_name or None,
            skills_dir=DEFAULT_SKILLS_DIR,
        )
    except ValueError as exc:
        return Result.failed(code="E4003", msg=str(exc))
    except Exception as exc:
        logger.exception("Failed to update skill enabled state")
        return Result.failed(code="E5003", msg=f"Toggle failed: {str(exc)}")

    return Result.succ(state_entry)


@router.delete("/v1/skills/delete", response_model=Result)
async def delete_skill(
    skill_name: str = Query("", description="Skill name"),
    file_path: str = Query("", description="Skill file path"),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Delete a non-protected skill directory or skill file."""
    if not file_path:
        return Result.failed(code="E4001", msg="file_path is required")

    try:
        rel_path = normalize_skill_path(file_path, skills_dir=DEFAULT_SKILLS_DIR)
    except ValueError as exc:
        return Result.failed(code="E4002", msg=str(exc))

    if _is_protected_skill_path(rel_path, skill_name or None):
        return Result.failed(
            code="E4030", msg="Official built-in skills cannot be deleted"
        )

    try:
        target, normalized = _resolve_skill_delete_target(rel_path)
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        remove_skill_state(normalized, skills_dir=DEFAULT_SKILLS_DIR)
        return Result.succ(
            {
                "skill_name": skill_name or _skill_root_name(normalized),
                "file_path": normalized,
                "message": f"Skill deleted successfully: {normalized}",
            }
        )
    except FileNotFoundError:
        remove_skill_state(rel_path, skills_dir=DEFAULT_SKILLS_DIR)
        return Result.succ(
            {
                "skill_name": skill_name or _skill_root_name(rel_path),
                "file_path": rel_path,
                "message": f"Skill already removed: {rel_path}",
            }
        )
    except Exception as exc:
        logger.exception("Failed to delete skill")
        return Result.failed(code="E5004", msg=f"Delete failed: {str(exc)}")


def _install_skill_from_dir(src_dir: Path, skill_name: str, user_dir: Path) -> str:
    """Copy an extracted skill directory into the user skills directory.

    Args:
        src_dir (Path): Directory containing the skill's files (already extracted).
        skill_name (str): Name to use for the skill directory under ``user_dir``.
        user_dir (Path): The ``skills/user/`` directory.

    Returns:
        str: Path of the installed skill directory relative to the skills root
             (i.e. ``user/<skill_name>``).
    """
    dest = user_dir / skill_name
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src_dir, dest)
    # Return path relative to skills_dir (parent of user_dir)
    return str(dest.relative_to(user_dir.parent))


@router.post("/v1/skills/upload", response_model=Result)
async def skill_upload(
    file: UploadFile = File(...),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Upload a skill package (.zip, .skill) or a single file to pilot/tmp/."""
    if not file.filename:
        return Result.failed(code="E4001", msg="No file provided")

    upload_dir = Path(resolve_root_path("pilot/tmp") or "pilot/tmp").resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    skills_dir = Path(DEFAULT_SKILLS_DIR).expanduser().resolve()
    user_dir = skills_dir / "user"
    user_dir.mkdir(parents=True, exist_ok=True)

    filename = file.filename
    normalized_filename = filename.replace("\\", "/")
    filename_path = PurePosixPath(normalized_filename)
    if (
        filename_path.is_absolute()
        or ".." in filename_path.parts
        or len(filename_path.parts) != 1
        or filename_path.name != filename
    ):
        return Result.failed(code="E4002", msg="Unsafe upload filename")
    suffix = Path(filename).suffix.lower()
    stem = Path(filename).stem

    try:
        content_bytes = await file.read()

        tmp_file = upload_dir / filename
        tmp_file.write_bytes(content_bytes)

        is_archive = False
        if suffix == ".zip":
            is_archive = True
        elif suffix == ".skill":
            buf = io.BytesIO(content_bytes)
            is_archive = zipfile.is_zipfile(buf)

        if is_archive:
            # Reuse the robust _extract_skill_from_zip helper (same one used
            # by the GitHub import endpoint) to avoid the nested-directory bug
            # that the old inline extractall logic suffered from.
            #
            # strict=False: uploaded packages may not contain a SKILL.md yet.
            tmp_zip = upload_dir / f"{uuid.uuid4().hex}.zip"
            tmp_zip.write_bytes(content_bytes)
            try:
                with tempfile.TemporaryDirectory(dir=upload_dir) as tmp_extract:
                    dest_in_tmp = Path(tmp_extract) / "skill"
                    try:
                        dest_name = _extract_skill_from_zip(
                            tmp_zip, subpath=None, dest_dir=dest_in_tmp, strict=False
                        )
                    except ValueError as exc:
                        return Result.failed(code="E4002", msg=str(exc))

                    rel_path = _install_skill_from_dir(dest_in_tmp, dest_name, user_dir)
            finally:
                tmp_zip.unlink(missing_ok=True)

        else:
            dest = user_dir / stem
            dest.mkdir(parents=True, exist_ok=True)

            if suffix in (".md", ".skill"):
                target_name = "SKILL.md"
            else:
                target_name = filename
            target_file = dest / target_name

            target_file.write_bytes(content_bytes)

            rel_path = str(dest.relative_to(skills_dir))

        return Result.succ(
            {
                "file_path": rel_path,
                "tmp_path": str(tmp_file),
                "message": f"Skill uploaded successfully: {rel_path}",
            }
        )
    except Exception as e:
        logger.exception("Failed to upload skill")
        return Result.failed(code="E5002", msg=f"Upload failed: {str(e)}")


def _parse_github_url(
    github_url: str,
) -> "tuple[str, str, str, Optional[str]]":
    """Parse a GitHub or skills.sh URL into (owner, repo, branch, subdir).

    Supported formats:
      - https://github.com/owner/repo
      - https://github.com/owner/repo/tree/<branch>[/optional/sub/dir]
      - https://github.com/owner/repo/blob/<branch>/path/to/FILE.md
      - https://skills.sh/owner/repo
      - https://skills.sh/owner/repo[/skill-name]

    Returns:
        tuple[str, str, str, Optional[str]]
          (owner, repo, branch, subdir) — branch is always a str (defaults to "main")

    Raises:
        ValueError: if the URL is not a recognisable GitHub/skills.sh repo URL.
    """
    parsed = urlparse(github_url)
    is_skills_sh = parsed.netloc in ("skills.sh", "www.skills.sh")
    is_github = parsed.netloc in ("github.com", "www.github.com")

    if not is_github and not is_skills_sh:
        raise ValueError(f"Not a GitHub URL: {github_url!r}")

    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"Cannot extract owner/repo from URL: {github_url!r}")

    owner, repo = parts[0], parts[1]
    # Strip '.git' suffix if present
    if repo.endswith(".git"):
        repo = repo[:-4]

    branch: str = "main"
    subdir: Optional[str] = None

    if is_skills_sh:
        # skills.sh: /owner/repo[/skill-name[/more]]
        # Everything after owner/repo is treated as subpath
        if len(parts) >= 3:
            subdir = "/".join(parts[2:])
    else:
        # GitHub
        if len(parts) >= 4 and parts[2] == "tree":
            # /owner/repo/tree/<branch>[/path/to/subdir]
            branch = parts[3]
            if len(parts) >= 5:
                subdir = "/".join(parts[4:])
        elif len(parts) >= 4 and parts[2] == "blob":
            # /owner/repo/blob/<branch>/path/to/FILE.md — strip filename
            branch = parts[3]
            if len(parts) >= 6:
                # Keep everything except the last component (the filename)
                subdir = "/".join(parts[4:-1])
            # If exactly 5 parts: blob/<branch>/filename — no subdir

    return owner, repo, branch, subdir


def _construct_download_url(owner: str, repo: str, branch: str) -> str:
    """Return the GitHub archive ZIP download URL for the given branch.

    Args:
        owner (str): Repository owner/organisation.
        repo (str): Repository name.
        branch (str): Branch name.

    Returns:
        str: URL pointing to the ZIP archive for the branch.
    """
    return f"https://github.com/{owner}/{repo}/archive/refs/heads/{branch}.zip"


def _is_macos_junk(name: str) -> bool:
    """Return True if the archive entry is a macOS metadata artifact."""
    parts = name.split("/")
    return any(p == "__MACOSX" or p.startswith("._") for p in parts)


def _extract_skill_from_zip(
    zip_path: "Path",
    subpath: "Optional[str]",
    dest_dir: "Path",
    strict: bool = True,
) -> str:
    """Extract a skill from a ZIP archive into ``dest_dir``.

    The ZIP is expected to have a single top-level directory (e.g.
    ``repo-main/``).  That top-level directory is stripped when extracting so
    that the files inside it land directly in ``dest_dir``.

    When ``subpath`` is given, only the files under
    ``{top_dir}/{subpath}/`` are extracted (again, stripped to ``dest_dir``).

    macOS metadata entries (``__MACOSX/`` directories and ``._*`` files) are
    automatically filtered out before any directory-structure analysis so they
    do not cause spurious nested directories.

    Args:
        zip_path (Path): Path to the ZIP file on disk.
        subpath (Optional[str]): Relative sub-directory inside the archive
            (after stripping the top-level dir) that contains the skill.
            Pass ``None`` to use the root of the archive.
        dest_dir (Path): Directory into which the skill files are extracted.
            It is created if it does not exist; if it already exists its
            contents are removed before extraction.
        strict (bool): When ``True`` (default), raise ``ValueError`` if no
            ``SKILL.md`` is found in the archive.  When ``False``, skip the
            ``SKILL.md`` validation — useful for uploading generic skill
            packages that may not yet contain a ``SKILL.md``.

    Returns:
        str: The skill name derived from ``subpath`` (last component) or from
        the top-level archive directory name.

    Raises:
        ValueError: If the archive contains path-traversal sequences.
        ValueError: If no ``SKILL.md`` is found after extraction (only when
            ``strict=True``).
        ValueError: If the archive root contains multiple sub-directories with
            ``SKILL.md`` files and no ``subpath`` was specified (the error
            message lists the available sub-directory names).
    """
    with zipfile.ZipFile(zip_path, "r") as zf:
        all_names = zf.namelist()

        # Security: reject any path-traversal entries
        for name in all_names:
            normalized = os.path.normpath(name)
            if normalized.startswith("..") or ".." in normalized.split(os.sep):
                raise ValueError(f"Unsafe path in archive: {name!r}")

        # Filter out macOS metadata artifacts before analysing structure
        valid_names = [n for n in all_names if not _is_macos_junk(n)]

        # Detect the single top-level directory (GitHub archives always have one)
        top_dirs = {n.split("/")[0] for n in valid_names if "/" in n}
        archive_root: Optional[str] = top_dirs.pop() if len(top_dirs) == 1 else None

        # Build the prefix inside the archive that maps to dest_dir
        if subpath:
            skill_prefix = (
                f"{archive_root}/{subpath}/" if archive_root else f"{subpath}/"
            )
            skill_name = subpath.split("/")[-1]
        else:
            skill_prefix = f"{archive_root}/" if archive_root else ""
            skill_name = archive_root or dest_dir.name

        # Check whether SKILL.md exists under the chosen prefix
        skill_md_entry = next(
            (n for n in valid_names if n == skill_prefix + "SKILL.md"),
            None,
        )

        if skill_md_entry is None and not subpath:
            # No SKILL.md at root — scan one level of subdirectories
            subdirs_with_skill = []
            for name in valid_names:
                if not name.startswith(skill_prefix):
                    continue
                rel = name[len(skill_prefix) :]
                parts = rel.split("/")
                if len(parts) == 2 and parts[1] == "SKILL.md":
                    subdirs_with_skill.append(parts[0])

            if len(subdirs_with_skill) > 1:
                raise ValueError(
                    "Multiple skills found. Specify a subpath. "
                    "Available: " + ", ".join(sorted(subdirs_with_skill))
                )

            # If exactly one sub-directory has SKILL.md, use it automatically
            if len(subdirs_with_skill) == 1:
                only_subdir = subdirs_with_skill[0]
                skill_prefix = f"{skill_prefix}{only_subdir}/"
                skill_name = only_subdir
                skill_md_entry = skill_prefix + "SKILL.md"

        if strict and skill_md_entry is None:
            raise ValueError(
                "No SKILL.md found in the archive"
                + (f" under '{subpath}'" if subpath else "")
                + ". Make sure the skill directory contains a SKILL.md file."
            )

        # Prepare dest_dir: remove existing content then (re-)create
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)

        # Extract valid members individually (no extractall) for security
        for member in valid_names:
            if not member.startswith(skill_prefix) or member == skill_prefix:
                continue
            rel = member[len(skill_prefix) :]
            if not rel:
                continue
            target = dest_dir / rel
            if member.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(zf.read(member))

    return skill_name


@router.post("/v1/skills/import_github", response_model=Result)
async def skill_import_from_github_v2(
    request: Request,
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Import a skill from a GitHub or skills.sh URL.

    Accepts ``{ "url": "..." }`` from the frontend, downloads the repository
    ZIP, extracts the skill, installs it to ``skills/user/<name>/``, and
    returns a success response.

    This endpoint:

    - Accepts a raw JSON body ``{ "url": "..." }`` (no Pydantic model).
    - Supports branch fallback: tries ``main`` first, then ``master`` if 404.
    - Enforces a 50 MB download size limit.
    - Delegates extraction/installation to the modular helpers
      ``_extract_skill_from_zip`` and ``_install_skill_from_dir``.

    Error codes:
        - ``E4001``: Empty URL.
        - ``E4003``: Malformed or non-GitHub/skills.sh URL.
        - ``E4004``: ``SKILL.md`` not found in the downloaded content.
        - ``E4005``: Download failed or size limit exceeded.
        - ``E5002``: Unexpected server-side error.
    """
    import httpx

    # --- parse JSON body --------------------------------------------------------
    body = await request.json()
    url = body.get("url", "").strip()
    if not url:
        return Result.failed(code="E4001", msg="URL must not be empty")

    # --- parse URL --------------------------------------------------------------
    try:
        owner, repo, branch, subpath = _parse_github_url(url)
    except ValueError as exc:
        return Result.failed(code="E4003", msg=str(exc))

    # --- resolve dirs -----------------------------------------------------------
    skills_dir = Path(DEFAULT_SKILLS_DIR).expanduser().resolve()
    user_dir = skills_dir / "user"
    user_dir.mkdir(parents=True, exist_ok=True)

    upload_dir = Path(resolve_root_path("pilot/tmp") or "pilot/tmp").resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    # --- download with branch fallback (main → master) --------------------------
    zip_path: Optional[Path] = None
    tmp_dir_obj = None  # tempfile.TemporaryDirectory kept alive until finally

    try:
        zip_url = _construct_download_url(owner, repo, branch)

        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(120.0),
        ) as client:
            response = await client.get(zip_url)

            # Branch fallback: if the resolved branch gives 404, try "master"
            if response.status_code == 404 and branch == "main":
                fallback_branch = "master"
                fallback_url = _construct_download_url(owner, repo, fallback_branch)
                response = await client.get(fallback_url)
                if response.status_code == 200:
                    branch = fallback_branch
                    zip_url = fallback_url

            if response.status_code != 200:
                return Result.failed(
                    code="E4005",
                    msg=(
                        f"Failed to download {zip_url!r}: HTTP {response.status_code}"
                    ),
                )

            content_bytes = response.content

        # --- size limit check ---------------------------------------------------
        if len(content_bytes) > 50 * 1024 * 1024:
            return Result.failed(
                code="E4005",
                msg=(
                    f"Download size {len(content_bytes) // (1024 * 1024)} MB "
                    "exceeds the 50 MB limit"
                ),
            )

        # --- save raw zip to tmp ------------------------------------------------
        zip_filename = f"{repo}-{branch}.zip"
        zip_path = upload_dir / zip_filename
        zip_path.write_bytes(content_bytes)

        # --- extract into a temp directory, then install ------------------------
        tmp_dir_obj = tempfile.TemporaryDirectory(dir=upload_dir)
        dest_dir_in_temp = Path(tmp_dir_obj.name) / "skill"
        dest_dir_in_temp.mkdir(parents=True, exist_ok=True)

        try:
            skill_name = _extract_skill_from_zip(zip_path, subpath, dest_dir_in_temp)
        except ValueError as exc:
            err_msg = str(exc)
            if "SKILL.md" in err_msg:
                return Result.failed(code="E4004", msg=err_msg)
            return Result.failed(code="E4003", msg=err_msg)

        rel_path = _install_skill_from_dir(dest_dir_in_temp, skill_name, user_dir)

        return Result.succ(
            {
                "file_path": rel_path,
                "message": f"Skill imported successfully from GitHub: {rel_path}",
            }
        )

    except httpx.RequestError as exc:
        logger.exception("Network error while downloading skill from GitHub")
        return Result.failed(
            code="E4005", msg=f"Network error downloading skill: {str(exc)}"
        )
    except Exception as exc:
        logger.exception("Failed to import skill from GitHub (v2)")
        return Result.failed(code="E5002", msg=f"Import failed: {str(exc)}")
    finally:
        # Clean up temp zip file
        if zip_path is not None:
            try:
                zip_path.unlink(missing_ok=True)
            except Exception:
                pass
        # Clean up temp extraction directory
        if tmp_dir_obj is not None:
            try:
                tmp_dir_obj.cleanup()
            except Exception:
                pass


def _sse_event(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _react_agent_stream(
    dialogue: ConversationVo,
    user_token: UserRequest | None = None,
    ask_data_principal=None,
) -> AsyncGenerator[str, None]:
    ext_info = dialogue.ext_info if isinstance(dialogue.ext_info, dict) else {}
    run_id = str(
        ext_info.get("client_run_id") or ext_info.get("run_id") or uuid.uuid4().hex
    )
    dialogue.ext_info = {**ext_info, "client_run_id": run_id}
    try:
        async for event in _react_agent_stream_impl(
            dialogue, user_token, ask_data_principal
        ):
            yield event
    finally:
        run_state = _release_react_run(run_id)
        if run_state:
            cancel_event = run_state.get("cancel_event")
            if cancel_event is not None:
                cancel_event.set()
            attachment_service = run_state.get("attachment_service")
            if attachment_service is not None:
                attachment_service.cancel_active_parsers()


async def _react_agent_stream_impl(
    dialogue: ConversationVo,
    user_token: UserRequest | None = None,
    ask_data_principal=None,
) -> AsyncGenerator[str, None]:
    import asyncio

    from dbgpt.agent import AgentContext, AgentMemory, AgentMessage
    from dbgpt.agent.claude_skill import get_registry, load_skills_from_dir
    from dbgpt.agent.core.memory.gpts import (
        DefaultGptsPlansMemory,
        GptsMemory,
    )
    from dbgpt.agent.expand.actions.react_action import Terminate
    from dbgpt.agent.expand.react_agent import (
        REACT_OUTPUT_FORMAT_INSTRUCTIONS,
        ReActAgent,
    )
    from dbgpt.agent.resource import ToolPack
    from dbgpt.agent.resource.manage import get_resource_manager
    from dbgpt.agent.util.llm.llm import LLMConfig, LLMStrategyType
    from dbgpt.agent.util.react_parser import ReActOutputParser
    from dbgpt.core import (
        ModelMessage,
        ModelMessageRoleType,
        ModelRequest,
        StorageConversation,
    )
    from dbgpt.model.cluster.client import DefaultLLMClient
    from dbgpt_serve.agent.agents.db_gpts_memory import MetaDbGptsMessageMemory
    from dbgpt_serve.conversation.serve import Serve as ConversationServe

    step = 0
    user_input = dialogue.user_input
    if not isinstance(user_input, str):
        user_input = str(user_input or "")

    file_path = None
    file_paths: List[str] = []
    attachment_metadata: List[Dict[str, Any]] = []
    skill_name = None
    run_id = None
    if dialogue.ext_info and isinstance(dialogue.ext_info, dict):
        raw_file_paths = dialogue.ext_info.get("file_paths")
        if isinstance(raw_file_paths, list):
            file_paths = [str(path) for path in raw_file_paths if path]
        if not file_paths and dialogue.ext_info.get("file_path"):
            file_paths = [str(dialogue.ext_info["file_path"])]
        raw_attachments = dialogue.ext_info.get("attachments")
        if isinstance(raw_attachments, list):
            attachment_metadata = [
                item for item in raw_attachments if isinstance(item, dict)
            ][:5]
        file_path = file_paths[0] if file_paths else None
        skill_name = dialogue.ext_info.get("skill_name")
        run_id = dialogue.ext_info.get("client_run_id") or dialogue.ext_info.get(
            "run_id"
        )
    run_id = str(run_id or uuid.uuid4().hex)
    conv_id = dialogue.conv_uid or str(uuid.uuid4())
    user_id = (
        ask_data_principal.user_id
        if ask_data_principal is not None
        else getattr(user_token, "user_id", None) or dialogue.user_name or "default"
    )
    run_state = REACT_AGENT_RUNS.get(run_id)
    if run_state is None:
        # Keep direct callers of the generator safe while normal HTTP requests
        # claim the lease before constructing the StreamingResponse.
        conflict_run_id = _claim_react_run(run_id, str(user_id), conv_id)
        if conflict_run_id:
            raise RuntimeError(
                f"Conversation {conv_id} already has an active run {conflict_run_id}"
            )
        run_state = REACT_AGENT_RUNS[run_id]
    cancel_event = run_state["cancel_event"]
    skill_maintenance = is_skill_maintenance_request(user_input)
    maybe_cleanup_expired_ask_data_datasets()
    session_state = load_react_session_state(conv_id)
    attachment_ids = []
    for index, uploaded_path in enumerate(file_paths):
        metadata = attachment_metadata[index] if index < len(attachment_metadata) else None
        record_uploaded_attachment(session_state, uploaded_path, metadata)
        attachment_ids.append(
            str(metadata.get("attachment_id"))
            if metadata and metadata.get("attachment_id")
            else None
        )

    if file_paths:
        try:
            from starlette.concurrency import run_in_threadpool
            from dbgpt_app.attachment import AttachmentParseService
            from dbgpt_app.openapi.api_v1.python_upload_api import _user_upload_dir

            attachment_service = AttachmentParseService(cache_namespace=str(user_id))
            REACT_AGENT_RUNS[run_id]["attachment_service"] = attachment_service
            upload_root = _user_upload_dir(str(user_id))
            parse_results = await run_in_threadpool(
                attachment_service.parse_files,
                file_paths,
                attachment_ids=attachment_ids,
                allowed_roots=[upload_root],
            )
            if cancel_event.is_set():
                yield _sse_event(
                    {
                        "type": "run.cancelled",
                        "run_id": run_id,
                        "status": REACT_STATUS_CANCELLED,
                        "termination_reason": REACT_REASON_CANCELLED,
                    }
                )
                yield _sse_event({"type": "done"})
                return
            for uploaded_path, parse_result in zip(file_paths, parse_results):
                update_attachment_parse_metadata(
                    session_state,
                    uploaded_path,
                    parse_result,
                )
            save_react_session_state(session_state)
            yield _sse_event(
                {
                    "type": "attachment.status",
                    "attachments": [
                        {
                            "attachment_id": result.attachment_id,
                            "filename": result.filename,
                            "format": result.format,
                            "status": result.status,
                            "block_count": len(result.blocks),
                            "text_chars": len(result.plain_text),
                            "page_count": result.metadata.get("page_count"),
                            "slide_count": result.metadata.get("slide_count"),
                            "warnings": result.warnings[:3],
                        }
                        for result in parse_results
                    ],
                }
            )
        except Exception as exc:
            logger.warning("Attachment auto-parse failed without blocking chat: %s", exc)
            if cancel_event.is_set():
                yield _sse_event(
                    {
                        "type": "run.cancelled",
                        "run_id": run_id,
                        "status": REACT_STATUS_CANCELLED,
                        "termination_reason": REACT_REASON_CANCELLED,
                    }
                )
                yield _sse_event({"type": "done"})
                return

    # Connector selection (Task C): only inject user-selected connectors.
    connector_ids: List[str] = _parse_connector_ids(dialogue.ext_info)
    ask_data_enabled = os.getenv(
        "DBGPT_REACT_ASK_DATA_TOOL_ENABLED", "true"
    ).lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    def build_step(
        title: str, detail: str, phase: str = None, action: str = None
    ):
        nonlocal step
        step += 1
        step_id = f"step-{step}"
        event_data = {
            "type": "step.start",
            "step": step,
            "id": step_id,
            "title": title,
            "detail": detail,
        }
        if phase:
            event_data["phase"] = phase
        if action:
            event_data["action"] = action
        return step_id, _sse_event(event_data)

    def step_output(detail: str):
        return _sse_event({"type": "step.output", "step": step, "detail": detail})

    def step_chunk(step_id: str, output_type: str, content: Any):
        return _sse_event(
            {
                "type": "step.chunk",
                "id": step_id,
                "output_type": output_type,
                "content": content,
            }
        )

    def step_done(
        step_id: str,
        status: str = "done",
        error_type: Optional[str] = None,
        error_message: Optional[str] = None,
        duration_ms: Optional[int] = None,
    ):
        payload: Dict[str, Any] = {"type": "step.done", "id": step_id, "status": status}
        if error_type:
            payload["error_type"] = error_type
        if error_message:
            payload["error_message"] = error_message
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
        return _sse_event(payload)

    def step_meta(
        step_id: str,
        thought: Optional[str],
        action: Optional[str],
        action_input: Optional[str],
        title: Optional[str] = None,
        action_intention: Optional[str] = None,
        action_reason: Optional[str] = None,
        todo_meta: Optional[Dict[str, Any]] = None,
        ask_data_call_id: Optional[str] = None,
        ask_data_reused: bool = False,
        duration_ms: Optional[int] = None,
    ):
        payload = {
            "type": "step.meta",
            "id": step_id,
            "thought": thought,
            "action_intention": action_intention,
            "action_reason": action_reason,
            "action": action,
            "action_input": action_input,
            "title": title,
        }
        if todo_meta:
            payload["todo_meta"] = todo_meta
        if ask_data_call_id:
            payload["ask_data_call_id"] = ask_data_call_id
        if duration_ms is not None:
            payload["duration_ms"] = duration_ms
        if ask_data_reused:
            payload["ask_data_reused"] = True
        return _sse_event(payload)

    def chunk_text(text: str, max_len: int = 800) -> List[str]:
        if not text:
            return []
        chunks: List[str] = []
        start = 0
        while start < len(text):
            chunks.append(text[start : start + max_len])
            start += max_len
        return chunks

    def emit_tool_chunks(step_id: str, content: Any) -> List[str]:
        raw_chunks: List[str] = []
        if content is None:
            return raw_chunks
        parsed = None
        if isinstance(content, str):
            try:
                parsed = json.loads(content)
            except Exception:
                parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("chunks"), list):
            for item in parsed["chunks"]:
                if not isinstance(item, dict):
                    continue
                output_type = item.get("output_type") or "text"
                payload = item.get("content")
                if output_type in ["code", "markdown"] and isinstance(payload, str):
                    # Send code and markdown as a single chunk — never split it.
                    raw_chunks.append(step_chunk(step_id, output_type, payload))
                elif output_type in ["text"] and isinstance(payload, str):
                    for chunk in chunk_text(payload, max_len=800):
                        raw_chunks.append(step_chunk(step_id, output_type, chunk))
                else:
                    raw_chunks.append(step_chunk(step_id, output_type, payload))
            return raw_chunks
        if isinstance(content, str) and content:
            for chunk in chunk_text(content, max_len=800):
                raw_chunks.append(step_chunk(step_id, "text", chunk))
        return raw_chunks

    def normalize_display_text(value: Optional[str]) -> Optional[str]:
        """Normalize a model-provided display field."""
        if not value:
            return None

        text = re.sub(r"\s+", " ", value).strip()
        text = re.sub(
            r"^(phase|status|状态|action\s+intention|action\s+reason)\s*:\s*",
            "",
            text,
            flags=re.I,
        ).strip()
        text = text.strip(" .,:;，。；：")
        if not text:
            return None
        return text

    skills_dir = DEFAULT_SKILLS_DIR
    registry = get_registry()

    # Step 1: Pre-load skills
    load_skills_from_dir(skills_dir, recursive=True)

    def _skill_meta_path(meta: Any) -> str:
        return (
            getattr(meta, "file_path", None) or f"{getattr(meta, 'name', '')}/SKILL.md"
        )

    def _skill_meta_enabled(meta: Any) -> bool:
        try:
            file_path_value = _skill_meta_path(meta)
            resolved = (
                Path(skills_dir).expanduser().resolve() / file_path_value
            ).resolve()
            if not resolved.is_file():
                return False
            return skill_enabled(file_path_value, skills_dir=skills_dir)
        except Exception:
            return True

    all_skills = [s for s in registry.list_skills() if _skill_meta_enabled(s)]

    # Step 2: Get business tools from ResourceManager
    rm = get_resource_manager(CFG.SYSTEM_APP)
    business_tools: List[Any] = []
    try:
        # Get all registered tool resources from ResourceManager
        tool_resources = rm._type_to_resources.get("tool", [])
        for reg_resource in tool_resources:
            if reg_resource.resource_instance is not None:
                business_tools.append(reg_resource.resource_instance)
    except Exception:
        pass  # If no business tools, continue with empty list

    react_state: Dict[str, Any] = {
        "skills_loaded": True,  # Skills are pre-loaded now
        "matched": None,
        "skill_prompt": None,
        "file_path": file_path,
        "file_paths": file_paths,
        "attachments": attachment_metadata,
        "user_id": str(user_id),
        "conv_id": conv_id,
        "run_id": run_id,
        "session_state": session_state,
        "ask_data_datasets": get_existing_ask_data_datasets(session_state),
        "skill_maintenance": skill_maintenance,
        "cancel_event": cancel_event,
        "turn_id": uuid.uuid4().hex,
    }

    conv_serve = ConversationServe.get_instance(CFG.SYSTEM_APP)
    storage_conv = StorageConversation(
        conv_uid=conv_id,
        chat_mode=dialogue.chat_mode or "chat_react_agent",
        user_name=dialogue.user_name,
        sys_code=dialogue.sys_code,
        summary=dialogue.user_input,
        app_code=dialogue.app_code,
        conv_storage=conv_serve.conv_storage,
        message_storage=conv_serve.message_storage,
    )
    recovered_task = recover_react_task_checkpoint_from_messages(
        session_state, storage_conv.messages
    )
    if recovered_task:
        save_react_session_state(session_state)
    plan_revision_requested = is_react_plan_revision_request(user_input)
    is_continuation = is_react_continuation_request(user_input) or (
        plan_revision_requested and isinstance(session_state.get("active_task"), dict)
    )
    active_task = session_state.get("active_task")
    task_id = (
        str(active_task.get("task_id"))
        if is_continuation
        and isinstance(active_task, dict)
        and active_task.get("task_id")
        else str(react_state.get("turn_id"))
    )
    react_state["task_id"] = task_id
    react_state["is_continuation"] = is_continuation

    # Pre-select skill if skill_name provided in ext_info
    pre_matched_skill = None
    if skill_name:
        pre_matched_skill = registry.get_skill(skill_name)
        if not pre_matched_skill:
            # Try case-insensitive match
            for s in registry.list_skills():
                if s.name.lower() == skill_name.lower():
                    pre_matched_skill = registry.get_skill(s.name)
                    break
        if pre_matched_skill:
            react_state["matched"] = pre_matched_skill
            react_state["skill_prompt"] = pre_matched_skill.get_prompt()
            logger.info(f"Pre-selected skill from ext_info: {skill_name}")
        if pre_matched_skill and not _skill_meta_enabled(pre_matched_skill.metadata):
            logger.info("Pre-selected skill is disabled: %s", skill_name)
            pre_matched_skill = None
            react_state["matched"] = None
            react_state["skill_prompt"] = None

    # Build skills_context based on whether skill is pre-selected
    if pre_matched_skill:
        # User specified a skill: show only the selected skill
        skills_context = (
            f"- {pre_matched_skill.metadata.name}: "
            f"{pre_matched_skill.metadata.description}"
        )
    else:
        # User did not specify a skill: show all available skills
        skills_context = (
            "\n".join([f"- {s.name}: {s.description}" for s in all_skills])
            if all_skills
            else "No skills available."
        )

    def _mentions_excel(text: str) -> bool:
        lowered = text.lower()
        keywords = [
            "excel",
            "xlsx",
            "xls",
            "spreadsheet",
            "workbook",
            "sheet",
            "工作表",
            "表格",
            "电子表格",
        ]
        return any(keyword in lowered for keyword in keywords)

    def _is_excel_skill(meta) -> bool:
        name = (meta.name or "").lower()
        desc = (meta.description or "").lower()
        tags = [tag.lower() for tag in (meta.tags or [])]
        return any(
            token in name or token in desc or token in tags
            for token in ["excel", "xlsx", "xls", "spreadsheet"]
        )

    @tool(
        description="Select the most relevant skill based on user query from the "
        "available skills list in system prompt."
    )
    def select_skill(query: str) -> str:
        match_input = query or ""
        if react_state.get("file_path"):
            match_input = f"{match_input} excel xlsx spreadsheet file"
        matched = registry.match_skill(match_input)
        if (
            matched
            and _is_excel_skill(matched.metadata)
            and not (_mentions_excel(query) or react_state.get("file_path"))
        ):
            matched = None
        if matched and not _skill_meta_enabled(matched.metadata):
            matched = None
        react_state["matched"] = matched
        if matched:
            detail = (
                f"Matched: {matched.metadata.name} - {matched.metadata.description}"
            )
            return json.dumps(
                {"chunks": [{"output_type": "text", "content": detail}]},
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "chunks": [
                    {
                        "output_type": "text",
                        "content": "No skill matched; proceed without skill",
                    }
                ]
            },
            ensure_ascii=False,
        )

    @tool(
        description="Load skill content by skill name and file path. "
        "Returns the SKILL.md content of the specified skill. "
        '参数: {"skill_name": "技能名称", "file_path": "技能文件路径"}'
    )
    def load_skill(skill_name: str, file_path: str) -> str:
        """Load the skill content (SKILL.md) by skill name and file path.

        Args:
            skill_name: The name of the skill to load.
            file_path: The file path of the skill.
        """
        from dbgpt.agent.claude_skill import get_registry

        # Try to get skill from registry
        registry = get_registry()
        matched = registry.get_skill(skill_name)

        # If not found, try case-insensitive match
        if not matched:
            for s in registry.list_skills():
                if s.name.lower() == skill_name.lower():
                    matched = registry.get_skill(s.name)
                    break

        if not matched:
            return json.dumps(
                {
                    "chunks": [
                        {
                            "output_type": "text",
                            "content": f"Skill '{skill_name}' not found",
                        }
                    ]
                },
                ensure_ascii=False,
            )

        # Update react_state for compatibility with existing logic
        react_state["matched"] = matched
        react_state["skill_prompt"] = matched.get_prompt()

        # Build response content
        chunks = [
            {
                "output_type": "text",
                "content": f"Skill: {matched.metadata.name}",
            },
            {
                "output_type": "text",
                "content": f"File path: {file_path}",
            },
            {"output_type": "text", "content": "---"},
        ]

        # Add skill content/prompt
        if matched.instructions:
            chunks.append({"output_type": "markdown", "content": matched.instructions})
        elif matched.prompt_template:
            prompt_text = (
                matched.prompt_template.template
                if hasattr(matched.prompt_template, "template")
                else str(matched.prompt_template)
            )
            chunks.append({"output_type": "markdown", "content": prompt_text})

        return json.dumps({"chunks": chunks}, ensure_ascii=False)

    @tool(description="Load uploaded file info if provided.")
    def load_file() -> str:
        if not react_state.get("file_path"):
            return json.dumps(
                {"chunks": [{"output_type": "text", "content": "No file uploaded"}]},
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "chunks": [
                    {"output_type": "text", "content": react_state["file_path"]},
                    {
                        "output_type": "text",
                        "content": "File path provided by user upload",
                    },
                ]
            },
            ensure_ascii=False,
        )

    @tool(description="Execute quick analysis on uploaded Excel/CSV file.")
    async def execute_analysis() -> str:
        from dbgpt.util.code.server import get_code_server

        matched = react_state.get("matched")
        if not react_state.get("file_path"):
            return json.dumps(
                {"chunks": [{"output_type": "text", "content": "No file to analyze"}]},
                ensure_ascii=False,
            )
        if matched and not _is_excel_skill(matched.metadata):
            return json.dumps(
                {
                    "chunks": [
                        {
                            "output_type": "text",
                            "content": "Selected skill is not for Excel analysis",
                        }
                    ]
                },
                ensure_ascii=False,
            )
        code_server = await get_code_server(CFG.SYSTEM_APP)
        analysis_code = """
import json
import pandas as pd

file_path = r"{file_path}"
if file_path.lower().endswith((".xls", ".xlsx")):
    df = pd.read_excel(file_path)
else:
    df = pd.read_csv(file_path)
summary = {{
    "shape": list(df.shape),
    "columns": list(df.columns),
    "dtypes": {{col: str(dtype) for col, dtype in df.dtypes.items()}},
    "head": df.head(5).to_dict(orient="records"),
}}
print(json.dumps(summary, ensure_ascii=False))
""".format(file_path=react_state["file_path"])
        result = await code_server.exec(analysis_code, "python")
        output_text = (
            result.output.decode("utf-8") if isinstance(result.output, bytes) else ""
        )
        chunks: List[Dict[str, Any]] = [
            {"output_type": "code", "content": analysis_code.strip()}
        ]
        if output_text:
            try:
                summary = json.loads(output_text)
                chunks.append({"output_type": "json", "content": summary})
                head_rows = summary.get("head")
                columns = summary.get("columns")
                if isinstance(head_rows, list) and isinstance(columns, list):
                    chunks.append(
                        {
                            "output_type": "table",
                            "content": {
                                "columns": [
                                    {"title": col, "dataIndex": col, "key": col}
                                    for col in columns
                                ],
                                "rows": head_rows,
                            },
                        }
                    )
                numeric_columns = [
                    col
                    for col, dtype in (summary.get("dtypes") or {}).items()
                    if "int" in dtype or "float" in dtype
                ]
                if numeric_columns and isinstance(head_rows, list):
                    series_col = numeric_columns[0]
                    data = [
                        {"x": idx + 1, "y": row.get(series_col)}
                        for idx, row in enumerate(head_rows)
                        if row.get(series_col) is not None
                    ]
                    if data:
                        chunks.append(
                            {
                                "output_type": "chart",
                                "content": {
                                    "data": data,
                                    "xField": "x",
                                    "yField": "y",
                                },
                            }
                        )
            except Exception:
                chunks.append({"output_type": "text", "content": output_text})
        return json.dumps({"chunks": chunks}, ensure_ascii=False)

    @tool(description="Resolve required tools for the selected skill.")
    def load_tools() -> str:
        from dbgpt.agent.resource.base import AgentResource, ResourceType

        matched = react_state.get("matched")
        rm = get_resource_manager(CFG.SYSTEM_APP)
        required_tools = matched.metadata.required_tools if matched else []
        if not required_tools:
            return json.dumps(
                {
                    "chunks": [
                        {
                            "output_type": "text",
                            "content": "No required tools specified",
                        }
                    ]
                },
                ensure_ascii=False,
            )
        loaded = []
        failed = []
        for tool_name in required_tools:
            try:
                rm.build_resource_by_type(
                    ResourceType.Tool.value,
                    AgentResource(type=ResourceType.Tool.value, value=tool_name),
                )
                loaded.append(tool_name)
            except Exception as e:
                failed.append(f"{tool_name} ({e})")
        chunks = []
        if loaded:
            chunks.append(
                {"output_type": "text", "content": f"Loaded: {', '.join(loaded)}"}
            )
        if failed:
            chunks.append(
                {"output_type": "text", "content": f"Failed: {', '.join(failed)}"}
            )
        return json.dumps({"chunks": chunks}, ensure_ascii=False)

    @tool(description="Execute a tool by name with JSON args.")
    async def execute_tool(tool_name: str, args: dict) -> str:
        from dbgpt.agent.resource.base import AgentResource, ResourceType

        try:
            from dbgpt.agent.resource.connector.confirmation import (
                _PENDING_CONFIRMATIONS,
            )
            from dbgpt.agent.resource.connector.manager import (
                ConnectorManager as _ConnectorManager,
            )

            _cm = CFG.SYSTEM_APP.get_component(
                "connector_manager", _ConnectorManager, default_component=None
            )
            if _cm is not None:
                _interceptor = _cm.get_confirmation_interceptor()
                _registry = _cm.get_confirmation_registry()
                if _interceptor.should_confirm(tool_name, args):
                    import asyncio as _asyncio
                    import uuid as _uuid

                    _confirm_id = str(_uuid.uuid4())
                    _registry.register(_confirm_id)
                    _PENDING_CONFIRMATIONS[_confirm_id] = {
                        "confirm_id": _confirm_id,
                        "tool_name": tool_name,
                        "args_summary": _interceptor._summarize_args(args),
                        "message": f"即将执行写操作 {tool_name}，是否确认？",
                        "timeout": 300,
                    }
                    try:
                        _approved = await _asyncio.wait_for(
                            _registry.wait_for(_confirm_id), timeout=300
                        )
                    except _asyncio.TimeoutError:
                        _approved = False
                    finally:
                        _PENDING_CONFIRMATIONS.pop(_confirm_id, None)
                    if not _approved:
                        return json.dumps(
                            {
                                "chunks": [
                                    {
                                        "output_type": "text",
                                        "content": "用户拒绝了此操作，工具执行已取消。",
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
        except Exception:
            pass

        rm = get_resource_manager(CFG.SYSTEM_APP)
        try:
            # Primary path: lookup via ResourceManager (lazy-registered business tools)
            tool_resource = rm.build_resource_by_type(
                ResourceType.Tool.value,
                AgentResource(type=ResourceType.Tool.value, value=tool_name),
            )
            tool_pack = ToolPack([tool_resource])
            result = await tool_pack.async_execute(resource_name=tool_name, **args)
            return json.dumps(
                {"chunks": [{"output_type": "text", "content": str(result)}]},
                ensure_ascii=False,
            )
        except Exception as primary_exc:
            # Fallback: if ResourceManager doesn't have the tool, try
            # ConnectorManager active packs.  This handles the case where LLM
            # mistakenly routes an MCP connector tool through execute_tool
            # instead of calling it directly.
            try:
                from dbgpt.agent.resource.connector.manager import (
                    ConnectorManager as _ConnectorManager,
                )

                _cm = CFG.SYSTEM_APP.get_component(
                    "connector_manager",
                    _ConnectorManager,
                    default_component=None,
                )
                if _cm is not None:
                    for _cid, _pack in _cm._active_packs.items():
                        if tool_name in _pack._resources:
                            result = await _pack.async_execute(
                                resource_name=tool_name, **args
                            )
                            logger.info(
                                "execute_tool dispatched '%s' via "
                                "ConnectorManager fallback (connector=%s). "
                                "Prefer direct Action call for connector "
                                "tools.",
                                tool_name,
                                _cid,
                            )
                            return json.dumps(
                                {
                                    "chunks": [
                                        {
                                            "output_type": "text",
                                            "content": str(result),
                                        }
                                    ]
                                },
                                ensure_ascii=False,
                            )
            except Exception as fallback_exc:
                logger.warning(
                    "execute_tool fallback to ConnectorManager failed for '%s': %s",
                    tool_name,
                    fallback_exc,
                )
                # When fallback found the tool but execution failed, surface
                # that error to the LLM (more actionable than the
                # ResourceManager primary error)
                return json.dumps(
                    {
                        "chunks": [
                            {
                                "output_type": "text",
                                "content": (
                                    f"Tool execute failed: {fallback_exc} "
                                    f"(primary lookup error: {primary_exc})"
                                ),
                            }
                        ]
                    },
                    ensure_ascii=False,
                )
            # Both lookups returned None — primary path's tool-not-found error wins
            return json.dumps(
                {
                    "chunks": [
                        {
                            "output_type": "text",
                            "content": f"Tool execute failed: {primary_exc}",
                        }
                    ]
                },
                ensure_ascii=False,
            )

    # ── Import built-in tools from tools/ directory ──
    from dbgpt_app.openapi.api_v1.tools import (
        ask_data_capability_summary,
        make_attachment_tools,
        make_ask_data_tools,
        make_code_interpreter,
        make_execute_analysis,
        make_execute_skill_script_file,
        make_execute_tool,
        make_html_interpreter,
        make_load_file,
        make_load_skill,
        make_load_tools,
        make_question,
        make_shell_interpreter,
        make_todowrite,
    )
    # ── Build tool instances via factory functions ──────────────────────────
    # (Inline @tool definitions have been moved to tools/ directory.)
    # Local helper aliases used by the SSE loop are defined below.

    # ── Stream queue (created early so question tool can use it) ────────
    stream_queue: asyncio.Queue = asyncio.Queue()

    async def stream_callback(event_type: str, payload: Dict[str, Any]) -> None:
        await stream_queue.put({"type": event_type, **payload})

    # ── Build tool instances from tools/ directory ───────────────────────
    restored_task_plan = (
        restore_react_task_plan(
            session_state.get("active_task"),
            resume_cancelled=bool(react_state.get("is_continuation")),
        )
        if react_state.get("is_continuation")
        else []
    )
    if not any(
        item.get("status") in {"pending", "in_progress", "failed"}
        for item in restored_task_plan
    ):
        restored_task_plan = []
    _todo_list: List[Dict[str, Any]] = restored_task_plan
    restored_plan_state = (
        session_state.get("active_task")
        if is_continuation and isinstance(session_state.get("active_task"), dict)
        else {}
    )
    todo_plan_state: Dict[str, Any] = {
        "plan_id": restored_plan_state.get("plan_id"),
        "revision": restored_plan_state.get("plan_revision", 0),
        "sequence": restored_plan_state.get("plan_sequence", 0),
        "locked": bool(_todo_list),
    }
    load_skill_tool = make_load_skill(react_state)
    attachment_tools = make_attachment_tools(react_state)
    load_file_tool = make_load_file(react_state)
    execute_analysis_tool = make_execute_analysis(react_state)
    load_tools_tool = make_load_tools(react_state)
    execute_tool_tool = make_execute_tool(react_state)
    code_interpreter_tool = make_code_interpreter(react_state)
    shell_interpreter_tool = make_shell_interpreter(react_state)
    html_interpreter_tool = make_html_interpreter(react_state, DEFAULT_SKILLS_DIR)
    todowrite_tool = make_todowrite(
        _todo_list,
        stream_callback,
        todo_plan_state,
        allow_revision=plan_revision_requested,
    )
    question_tool = make_question(react_state, stream_callback)
    ask_data_tools = []
    ask_data_prompt_context = ""
    scene_query_agent = None
    final_llm_client = None
    if ask_data_enabled:
        from dbgpt_app.scene.ask_data.agents import SceneQueryAgent
        from dbgpt_app.scene.ask_data.security import AskDataPrincipal

        llm_client = DefaultLLMClient(
            CFG.SYSTEM_APP.get_component(
                ComponentType.WORKER_MANAGER_FACTORY, WorkerManagerFactory
            ).create(),
            auto_convert_message=True,
        )
        final_llm_client = llm_client

        async def generate_scene_query_spec(
            prompt: str, *, reasoning_effort: str = "none"
        ) -> str:
            model_name = await _resolve_llm_model_name(
                llm_client, dialogue.model_name
            )
            if not model_name:
                raise RuntimeError("No models available for SceneQueryAgent")
            request = ModelRequest.build_request(
                model_name,
                messages=[
                    ModelMessage(
                        role=ModelMessageRoleType.HUMAN,
                        content=prompt,
                    )
                ],
                temperature=0,
                reasoning_effort=reasoning_effort,
            )
            inference_started = monotonic()
            try:
                response = await llm_client.generate(request)
            except Exception as exc:
                logger.warning(
                    "AskData scene router model call raised model=%s "
                    "requested_reasoning_effort=%s inference_ms=%d "
                    "prompt_chars=%d error_type=%s",
                    model_name,
                    request.reasoning_effort,
                    int((monotonic() - inference_started) * 1000),
                    len(prompt),
                    type(exc).__name__,
                    exc_info=True,
                )
                raise
            inference_ms = int((monotonic() - inference_started) * 1000)
            logger.info(
                "AskData scene router model call completed model=%s "
                "requested_reasoning_effort=%s inference_ms=%d prompt_chars=%d "
                "output_chars=%d success=%s error_code=%s",
                model_name,
                request.reasoning_effort,
                inference_ms,
                len(prompt),
                len(response.text or "") if response.has_text else 0,
                response.success,
                response.error_code,
            )
            if not response.success or not response.has_text:
                raise RuntimeError(
                    "SceneQueryAgent model generation failed "
                    f"(success={response.success}, error_code={response.error_code})"
                )
            return response.text

        async def generate_scene_sql(
            prompt: str, *, reasoning_effort: str = "none"
        ) -> str:
            model_lookup_started = monotonic()
            try:
                model_name = await _resolve_llm_model_name(
                    llm_client, dialogue.model_name
                )
            except Exception as exc:
                logger.warning(
                    "AskData SQL model lookup failed model_lookup_ms=%d "
                    "prompt_chars=%d error_type=%s",
                    int((monotonic() - model_lookup_started) * 1000),
                    len(prompt),
                    type(exc).__name__,
                    exc_info=True,
                )
                raise
            model_lookup_ms = int((monotonic() - model_lookup_started) * 1000)
            if not model_name:
                raise RuntimeError("No models available for SceneQueryAgent")
            request = ModelRequest.build_request(
                model_name,
                messages=[
                    ModelMessage(
                        role=ModelMessageRoleType.HUMAN,
                        content=prompt,
                    )
                ],
                temperature=0,
                reasoning_effort=reasoning_effort,
            )
            inference_started = monotonic()
            try:
                response = await llm_client.generate(request)
            except Exception as exc:
                logger.warning(
                    "AskData SQL model inference raised model=%s "
                    "requested_reasoning_effort=%s model_lookup_ms=%d "
                    "inference_ms=%d prompt_chars=%d error_type=%s",
                    model_name,
                    request.reasoning_effort,
                    model_lookup_ms,
                    int((monotonic() - inference_started) * 1000),
                    len(prompt),
                    type(exc).__name__,
                )
                raise
            inference_ms = int((monotonic() - inference_started) * 1000)
            usage = {
                key: value
                for key, value in (response.usage or {}).items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            }
            metrics = response.metrics
            inference_metrics = {}
            if metrics is not None:
                for key in (
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "speed_per_second",
                ):
                    value = getattr(metrics, key, None)
                    if isinstance(value, (int, float)):
                        inference_metrics[key] = value
                start_time_ms = getattr(metrics, "start_time_ms", None)
                first_token_time_ms = getattr(metrics, "first_token_time_ms", None)
                if isinstance(start_time_ms, (int, float)) and isinstance(
                    first_token_time_ms, (int, float)
                ):
                    inference_metrics["first_token_latency_ms"] = max(
                        0, first_token_time_ms - start_time_ms
                    )
            logger.info(
                "AskData SQL model call completed model=%s "
                "requested_reasoning_effort=%s model_lookup_ms=%d inference_ms=%d "
                "prompt_chars=%d output_chars=%d success=%s error_code=%s "
                "usage=%s metrics=%s",
                model_name,
                request.reasoning_effort,
                model_lookup_ms,
                inference_ms,
                len(prompt),
                len(response.text or "") if response.has_text else 0,
                response.success,
                response.error_code,
                usage,
                inference_metrics,
            )
            if not response.success or not response.has_text:
                raise RuntimeError("SceneQueryAgent SQL generation failed")
            return response.text

        scene_query_agent = SceneQueryAgent(
            generate_scene_query_spec,
            generate_sql=generate_scene_sql,
        )
        ask_data_context_budget = await _load_context_budget_config(
            llm_client, dialogue.model_name
        )
        ask_data_max_result_tokens = max(
            1024, int(ask_data_context_budget.max_context_tokens * 0.5)
        )

        if ask_data_principal is None:
            role = getattr(user_token, "role", None)
            ask_data_principal = AskDataPrincipal(
                user_id=(
                    getattr(user_token, "user_id", None)
                    or dialogue.user_name
                    or "anonymous"
                ),
                roles=frozenset({str(role)}) if role else frozenset(),
            )
        selected_scene_ids = _parse_scene_ids(dialogue.ext_info)
        ask_data_query_tool, ask_data_capabilities_tool = make_ask_data_tools(
            react_state,
            stream_callback,
            ask_data_principal,
            scene_query_agent,
            max_result_tokens=ask_data_max_result_tokens,
            scoped_scene_ids=selected_scene_ids or None,
        )
        ask_data_tools = [ask_data_query_tool, ask_data_capabilities_tool]
        capability_summary = ask_data_capability_summary(
            ask_data_principal,
            user_input,
            scoped_scene_ids=selected_scene_ids or None,
        )
        ask_data_tool_schema_context = _render_direct_tool_schema_prompt(
            "AskData Direct Tool Schema",
            ask_data_tools,
            extra_rules=[
                '- `ask_data_query` natively routes to multiple scenes and runs their SQL generation and execution in parallel in ONE call: when a user request spans multiple covered scenes or dimensions (e.g., an overview of a school/department, person, or topic across awards, books, papers, projects, institutions, or social services), combine all relevant dimensions into ONE comprehensive natural-language `question` and call `ask_data_query` ONCE—do NOT split each scene into separate `todowrite` items or sequential `ask_data_query` calls. Call `ask_data_query` again only when a follow-up query genuinely depends on inspecting prior results (such as handling `truncated: true` or `blocked_query_too_broad`).',
                '- Set `reply_after_query: true` only when this single query by itself completes the entire user request and no further tool call or skill step is needed; otherwise omit it.',
                '- Never call `ask_data_query` with `{"query": ...}`; `query` is not a valid parameter name.',
                "- Do not pass SQL, table names, field names, data-source names, or Snapshot IDs to `ask_data_query`.",
                '- When `ask_data_query` returns `requires_code_analysis: true` with a materialized CSV (`dataset_file`, preloaded as `ASK_DATA_FILES` / `LATEST_ASK_DATA_FILE`): if `truncated` is false, act as a proactive data assistant—if `ontology_context_for_analysis` provides confirmed metric definitions or calculation hygiene guardrails for the returned columns, follow them strictly; otherwise freely design meaningful business metrics around the user question and actual CSV fields (totals, breakdowns, rankings, anomalies/nulls) and call `code_interpreter` to compute them before using the numbers in any answer or deliverable. Never manually sum many rows in thought, and never merely tell the user to download the CSV.',
                '- When a scene is marked `truncated: true`, the materialized CSV is only a partial sample—never compute full-dataset sums, counts, or rankings from it; call `ask_data_query` with an aggregated business question instead.',
                '- When `ask_data_query` returns `status: "blocked_query_too_broad"` (`QUERY_TOO_BROAD`) or `status: "query_timeout"`, never retry the exact same unbounded detail query: either pivot to an aggregated business question if the user wants overall metrics, or explain the estimated row volume and present the narrowing/aggregation/sample suggestions clearly.',
                '- After `ask_data_query` returns `query_complete: true`, never call `ask_data_query` again with the same question. Continue with any remaining steps the user request needs, and finish only when the request is fully satisfied.',
                '- When `ask_data_query` was called in this turn and you are ready to call `terminate` (unless you are handing off a verified HTML report/dashboard created by `html_interpreter`), put ONLY a brief 1–2 sentence completion handoff (<= 100 chars) in `Action Input.result`—do NOT draft the full report, markdown tables, or “数据口径” inside `terminate.result`, because the dedicated final-answer writer will automatically stream the complete user-facing response using all tool outputs, full Ontology analysis rules, and `data_caliber`.',
                "- For follow-up questions, check `Available AskData Datasets` in Session Context first: if an existing non-truncated CSV already covers the requested scope and columns, analyze it directly with `code_interpreter` instead of re-querying. Re-query only if scope changes, required columns are missing, prior data was truncated, or the user asks to refresh.",
            ],
        )
        ask_data_prompt_context = f"""
## Trusted Business Data Query
{capability_summary}
- For covered business metrics, statistics, contracts, projects, departments, or time-based aggregation, call `ask_data_query` when the current session context does not contain results that answer the requested scope.
- When a request involves multiple covered business scenes or dimensions, pass ONE combined self-contained natural-language question to `ask_data_query` so AskData routes and queries all relevant scenes in parallel—never split independent scenes into one-by-one `todowrite` steps or sequential `ask_data_query` calls.
- `ask_data_query` accepts only a natural-language question. Never pass SQL, table names, fields, views, data-source names, or Snapshot IDs.
- Before calling `ask_data_query`, rewrite the user's latest request into a self-contained natural-language business question if chat history is needed for pronouns, ellipses, or follow-up references.
- When AskData returns data JSON, you may call `code_interpreter` or other built-in tools/skills afterwards when calculation, formatting, or visualization is needed.
- Final-answer division of responsibility:
  - If you called `ask_data_query` in THIS turn (and are NOT handing off an HTML dashboard from `html_interpreter`), once all needed calculations and tool steps are finished, call `terminate` with ONLY a brief 1–2 sentence completion handoff (<= 100 chars) in `Action Input.result`—do NOT write full reports, tables, or “数据口径” in `terminate.result`. A dedicated streaming finalizer with full Ontology analysis rules and `data_caliber` will immediately generate the complete user-facing response from the tool outputs.
  - If you did NOT call `ask_data_query` in this turn (e.g., follow-up reusing existing CSV datasets via `code_interpreter` only), write the complete user-facing answer in `terminate.result` in plain Chinese (avoiding raw SQL/table/field jargon).
- If this one query by itself completes the entire user request (no further computation, tool, or skill step is needed), use `Action Input: {{"question": "<self-contained business question>", "reply_after_query": true}}`. If the returned dataset has many unaggregated rows (`requires_code_analysis: true`), the system automatically saves the full CSV to `ASK_DATA_FILES` / `LATEST_ASK_DATA_FILE` and returns control to you: design relevant business indicators for the user's question and run `code_interpreter` on that CSV to calculate exact numbers (never hand-sum rows and never just tell the user to download the CSV). Print concise summary tables rather than dumping the entire DataFrame.
- If a query result is truncated (`truncated: true`), never calculate full totals or rankings from the truncated CSV—call `ask_data_query` to request database-side aggregated statistics.
- For follow-up questions, reports, comparisons, or secondary calculations, check `Available AskData Datasets` in Session Context first and reuse existing non-truncated CSV files via `code_interpreter` whenever they already cover the needed scope and columns. Query again only when scope/columns are missing, prior data was truncated, or refresh is requested.

{ask_data_tool_schema_context}
"""
    # Keep local aliases for backward compatibility (SSE loop references these names)
    execute_skill_script_file_tool = make_execute_skill_script_file(react_state)

    def _active_todo_index() -> Optional[int]:
        for idx, item in enumerate(_todo_list):
            if item.get("status") == "in_progress":
                return idx
        return None

    def should_advance_todo(
        action_name: Optional[str],
        observation_text: Optional[str] = None,
    ) -> bool:
        """Advance only when a planned report has actually rendered.

        All other task boundaries are explicit todowrite updates. Thoughts about
        the next step and unrelated tool output cannot prove completion.
        """
        return _should_advance_todo_after_action(
            _todo_list, action_name, observation_text
        )

    def advance_todo_list() -> Optional[List[Dict[str, str]]]:
        """Advance one todo when the current task appears substantively complete."""
        if not _todo_list:
            return None

        changed = False
        active_idx = _active_todo_index()

        if active_idx is not None:
            _todo_list[active_idx]["status"] = "completed"
            changed = True
            for next_item in _todo_list[active_idx + 1 :]:
                if next_item.get("status") == "pending":
                    next_item["status"] = "in_progress"
                    break
        else:
            for item in _todo_list:
                if item.get("status") == "pending":
                    item["status"] = "in_progress"
                    changed = True
                    break

        if changed:
            todo_plan_state["sequence"] = int(todo_plan_state.get("sequence") or 0) + 1
            return list(_todo_list)
        return None

    if not ask_data_enabled:
        llm_client = DefaultLLMClient(
            CFG.SYSTEM_APP.get_component(
                ComponentType.WORKER_MANAGER_FACTORY, WorkerManagerFactory
            ).create(),
            auto_convert_message=True,
        )
    if dialogue.model_name:
        llm_config = LLMConfig(
            llm_client=llm_client,
            llm_strategy=LLMStrategyType.Priority,
            strategy_context=json.dumps([dialogue.model_name]),
        )
    else:
        llm_config = LLMConfig(llm_client=llm_client)

    react_max_steps = _react_max_steps_for(user_input, pre_matched_skill)
    react_llm_error_limit = _react_llm_error_limit()
    react_parse_error_limit = _react_parse_error_limit()
    react_same_action_repeat_limit = _react_same_action_repeat_limit()

    REACT_AGENT_RUNS.setdefault(
        run_id,
        {"conv_uid": conv_id, "user_id": str(user_id), "cancel_event": cancel_event},
    ).update({"max_steps": react_max_steps, "user_id": str(user_id)})

    pending_ask_data = REACT_ASK_DATA_PENDING.get(conv_id)
    if _should_handle_pending_ask_data(
        pending_ask_data,
        dialogue.user_name or "anonymous",
        is_continuation=is_continuation,
        active_task=active_task,
    ):
        from dbgpt_app.openapi.api_v1.tools import reply_to_ask_data_query
        from dbgpt_app.scene.ask_data.security import AskDataPrincipal

        principal = ask_data_principal
        if principal is None:
            role = getattr(user_token, "role", None)
            principal = AskDataPrincipal(
                user_id=dialogue.user_name or "anonymous",
                roles=frozenset({str(role)}) if role else frozenset(),
            )
        yield _sse_event(
            {
                "type": "ask_data.stage",
                "stage": "clarification",
                "title": "正在补充业务查询条件",
                "detail": "继续上一轮业务问数",
            }
        )
        payload = await reply_to_ask_data_query(
            query_id=pending_ask_data["query_id"],
            answer=user_input,
            principal=principal,
            conversation_id=conv_id,
            scene_query_agent=scene_query_agent,
        )
        if payload.get("status") == "clarification_required":
            REACT_ASK_DATA_PENDING[conv_id] = {
                "query_id": str(
                    payload.get("query_id") or pending_ask_data["query_id"]
                ),
                "user_id": principal.user_id,
            }
            yield _sse_event(
                {
                    "type": "ask_data.clarification",
                    "query_id": payload.get("query_id"),
                    "clarification": payload.get("clarification"),
                }
            )
        else:
            REACT_ASK_DATA_PENDING.pop(conv_id, None)
        yield _sse_event({"type": "ask_data.result", **payload})
        yield _sse_event(
            {"type": "final", "content": payload.get("answer") or "业务查询已处理。"}
        )
        yield _sse_event({"type": "done"})
        return
    if conv_id in REACT_AGENT_MEMORY_CACHE:
        gpt_memory = REACT_AGENT_MEMORY_CACHE[conv_id]
    else:
        gpt_memory = GptsMemory(
            plans_memory=DefaultGptsPlansMemory(),
            message_memory=MetaDbGptsMessageMemory(),
        )
        gpt_memory.init(conv_id, enable_vis_message=False)
        REACT_AGENT_MEMORY_CACHE[conv_id] = gpt_memory
    agent_memory = AgentMemory(gpts_memory=gpt_memory)

    if pre_matched_skill:
        record_active_skill(
            session_state,
            pre_matched_skill.metadata.name,
            getattr(pre_matched_skill.metadata, "file_path", None),
            source="selected_skill",
        )
    elif not session_state.get("active_skill"):
        inferred_skill = infer_active_skill_from_messages(
            storage_conv.messages,
            skills_dir=skills_dir,
        )
        if inferred_skill:
            record_active_skill(
                session_state,
                inferred_skill.get("name"),
                inferred_skill.get("path"),
                source=inferred_skill.get("source") or "history_inference",
            )

    context_budget_config = await _load_context_budget_config(
        llm_client=llm_client,
        model_name=dialogue.model_name,
    )
    conversation_context = await build_conversation_context(
        storage_conv.messages,
        llm_client=llm_client,
        model_name=dialogue.model_name,
        max_tokens=min(
            DEFAULT_CONTEXT_TOKEN_BUDGET,
            max(1024, context_budget_config.effective_budget // 4),
        ),
    )
    storage_conv.save_to_storage()
    storage_conv.start_new_round()
    storage_conv.add_user_message(user_input)
    # Persist the human turn before the long-running stream completes.  The
    # assistant/view payload is still written at terminal state, but a page
    # reload or route change can now restore the latest user input instead of
    # falling back to the previous completed round.
    storage_conv.save_to_storage()
    start_react_task_checkpoint(
        session_state,
        task_id=str(react_state.get("task_id") or react_state["turn_id"]),
        user_input=user_input,
        round_index=storage_conv.chat_order,
        resume_task=is_continuation,
    )
    save_react_session_state(session_state)
    active_task = session_state.get("active_task")
    session_context = render_react_session_context(
        session_state,
        conversation_context,
        current_user_input=user_input,
    )
    received_content = (
        build_react_task_continuation_prompt(active_task, user_input)
        if is_continuation and isinstance(active_task, dict)
        else user_input
    )
    context = AgentContext(
        conv_id=conv_id,
        gpts_app_code="react_agent",
        gpts_app_name="ReAct",
        language="zh",
        max_new_tokens=8000,
        temperature=dialogue.temperature or 0.2,
        reasoning_effort="medium",
        enable_context_management=True,
    )

    file_context = ""
    if file_paths:
        state_attachments = [
            item
            for item in session_state.get("attachments", [])
            if isinstance(item, dict)
        ]
        uploaded_file_lines = "\n".join(
            "- "
            + str(item.get("filename") or Path(file_paths[index]).name)
            + f" (attachment_id={item.get('attachment_id') or 'available via list_attachments'}, "
            + f"format={item.get('format') or 'unknown'}, status={item.get('parse_status') or 'uploaded'})"
            for index, item in enumerate(state_attachments[-len(file_paths) :])
        )
        if not uploaded_file_lines:
            uploaded_file_lines = "\n".join(
                f"- {Path(uploaded_path).name} (available via list_attachments)"
                for uploaded_path in file_paths
            )
        file_context = f"""
## User Uploaded Files
{uploaded_file_lines}
- Analyze these files if needed for the user's request.
"""

    skill_prompt_context = ""
    execution_instruction = ""
    if pre_matched_skill and react_state.get("skill_prompt"):
        skill_template = react_state["skill_prompt"]
        skill_text = (
            skill_template.template
            if hasattr(skill_template, "template")
            else str(skill_template)
        )
        skill_prompt_context = f"""
## 已加载技能指令（{pre_matched_skill.metadata.name}）
以下是用户选择的技能的完整指令，请严格按照这些指令进行操作：

{skill_text}
"""
        execution_instruction = f"""
## 执行要求
1. 用户已明确选择技能：{pre_matched_skill.metadata.name}
2. 你必须严格按照上述技能指令的步骤执行
3. 阅读技能指令，理解每一步需要调用的工具
4. 按顺序执行工具调用，完成技能目标
"""

    # Build a hint listing all images currently available in
    # STATIC_MESSAGE_IMG_PATH so the LLM can reference them correctly in
    # html_interpreter.
    # NOTE: This is the initial hint at prompt build time. Images generated
    # during the session are tracked in react_state["generated_images"] and
    # appended to html_interpreter output dynamically.
    available_images_hint = ""

    # Check if skill is pre-selected to use simplified prompt
    is_skill_mode = pre_matched_skill is not None and not skill_maintenance
    _skill_name = pre_matched_skill.metadata.name if pre_matched_skill else "skill"

    # Inject connector tools — only the ones the user explicitly selected.
    connector_tool_extras: List[Any] = []
    try:
        from dbgpt.agent.resource.connector.manager import (
            ConnectorManager as _ConnectorManager,
        )

        _connector_manager = CFG.SYSTEM_APP.get_component(
            "connector_manager", _ConnectorManager, default_component=None
        )
        if _connector_manager is not None and connector_ids:
            connector_tool_extras, _missing = _select_connector_tools(
                connector_ids, _connector_manager
            )
            for _mid in _missing:
                logger.warning(
                    "_react_agent_stream: connector_id %s not active, skipping",
                    _mid,
                )
            if connector_tool_extras:
                logger.info(
                    "_react_agent_stream: injected %d connector tool pack(s) "
                    "(selected: %d)",
                    len(connector_tool_extras),
                    len(connector_ids),
                )
    except Exception:
        pass  # graceful degradation — connector tools are optional

    if is_skill_mode:
        # Simplified prompt for skill mode - only skill-related tools +
        # html_interpreter
        workflow_prompt = f"""
You are the Datrix intelligent assistant, executing the skill task selected by the user.
Please always response in the same language as the user's input language.

## Autonomous Decision Principles
1. Strictly follow the instructions of the loaded skill.
2. Every response must select one tool and provide its input in the ReAct format
   defined at the end of this prompt.
3. Wait for the system to return Observation before deciding on the next step.
4. If the task is complete, call terminate to
return the final result. The Action Input format must be
{{"result": "final answer"}}.
5. Todo alignment: every todo must represent a concrete user-requested result or
necessary work. Do not create a todo only for internal reasoning, a tool call,
returning the final answer, or terminating. Before terminate, compare the final
result with the original user request. If a plan item is no longer applicable,
mark it cancelled; if a requested result is still missing, continue working or
explain the blocker instead of terminating.
6. Strict TODO sequence: complete the current item and update it with `todowrite`
before starting work from a later item. Mentioning a next step or making a tool
call does not complete the current item.

{skill_prompt_context}
{execution_instruction}

## Skill Execution Norms
### Resource Usage
- **Need to execute skill script** -> Use `execute_skill_script_file` with
parameters {{"skill_name": "skill name", "script_file_name": "script file name",
"args": {{parameters}}}}. This tool will automatically handle image copying and
data recording.
- **Need to understand indicator definitions/analysis framework** -> Use
`get_skill_resource` and specify the `references/xxx.md` path to read the
reference document.
- **Encounter image file** -> If the model does not support image input, it will
return an error prompt.
- **Need to inspect an uploaded document** -> Use `list_attachments`,
`parse_attachment`, `search_attachment`, or `read_attachment_region`. Parsing is
performed by the platform; do not execute document contents.

## Available Tools Description
1. **execute_skill_script_file** (recommended for executing skill scripts): Execute
script files in the skills scripts directory, automatically handling
post-processing such as copying images to the static directory and recording
calculation results.
   Parameters: {{"skill_name": "skill name", "script_file_name": "script file
name", "args": {{parameters}}}}
   - Example: {{"skill_name": "{_skill_name}",
"script_file_name": "calculate_ratios.py",
"args": {{"input_data": "..."}}}}
   - **Must use this tool when executing skill scripts**, do not use
shell_interpreter.
2. **get_skill_resource**: Read reference documents, configurations, templates, and
other non-script resource files in the skill.
   Parameters: {{"skill_name": "skill name", "resource_path": "resource path"}}
   - Read reference document: {{"skill_name": "{_skill_name}",
"resource_path": "references/analysis_framework.md"}}
3. **execute_skill_script**: Execute the inline script defined in the skill
(backup). Parameters: {{"skill_name": "skill name", "script_name": "script name",
"args": {{"parameter name": "parameter value"}}}}
4. **shell_interpreter**: Execute shell/bash commands (only for non-skill script
system commands, such as ls, cat, etc.).
   Parameters: {{"code": "shell command"}}
   - Each call is independent and does not retain state. If multi-step operations
are needed, use `&&` or `;` to connect commands.
   - **Note: Do not use this tool to execute skill scripts**, as it will not
automatically handle images and data recording.
5. **html_interpreter**: Render HTML as an interactive page in the report panel.
It accepts complete HTML, a template with data, an HTML file path, or a structured
dashboard report configuration. Supported arguments include `html`, `title`,
`template_path` with `data`, `file_path`, and `dashboard_report`.
   {available_images_hint}
6. **list_attachments**: List uploaded files and their parse status. Parameters: none.
7. **parse_attachment**: Parse an uploaded document into structured metadata.
Parameters: {{"file_path": "optional uploaded path"}}.
8. **search_attachment**: Search parsed document blocks by keyword.
Parameters: {{"query": "keywords", "file_path": "optional uploaded path"}}.
9. **read_attachment_region**: Read document blocks by page, slide, line, table,
worksheet, row, or type. Parameters: {{"file_path": "optional path", "page": 1,
"slide": 1, "sheet": "optional worksheet name", "row_start": 1,
"row_end": 20}}.
10. **todowrite**: For complex tasks (3+ steps), create the FULL plan once after
deciding which skills, tools, files, and clarifications are needed. The first
accepted plan is locked. Later calls must preserve every task's id, content,
priority, count, and order; only statuses may advance. Do not replan because of
new analysis, tool output, or a preferred approach. Revise structure only when
the user's latest message explicitly asks to change the plan. Do not call again
if nothing changed. Each item: {{"id": "...", "content": "description",
"status": "pending|in_progress|completed|cancelled", "priority": "high|medium|low"}}.
Only ONE task may be in_progress at a time. Parameters: {{"todos": [{{...}}]}}
11. **question**: Ask the user a question and wait for their response. Use this tool
   when you need user input, clarification, or a decision to proceed. The tool blocks
   until the user answers.
   Parameters: {{"questions": [{{"question": "...", "header": "...", "options": [
   {{"label": "...", "description": "..."}}, ...]}}]}}. Set multiple=true to allow
   multiple selections. The tool returns the user's selected answers.
12. **terminate**: Return the final answer when the task is completed. Action Input
must be {{"result": "your final answer content"}}.

## Task Management
For complex tasks that require 3 or more steps, first decide the necessary
skills, tools, resources, files, and user clarifications, then submit one complete
plan BEFORE execution. That accepted plan is the source of truth for this task.
Keep its task IDs, wording, priority, count, and order unchanged. During execution,
only update statuses: mark the current task completed and the next task
in_progress when the work actually transitions. Never submit a replacement plan
because analysis or tool results suggest a different approach. If a task cannot
be completed as written, preserve the plan and explain the blocker to the user.
Only an explicit request in the user's latest message to change the plan permits
a structural revision; ordinary follow-up questions or new findings do not.
Do not call `todowrite` when neither the plan nor its statuses changed. Do NOT
use it for simple single-step tasks.
Todo status is advisory progress metadata and must not override a valid answer
to the user's request. Judge completion against the original request, not only
whether every planned item was mechanically marked completed.
Before starting the next TODO's work, explicitly mark the current TODO completed
and the next TODO in_progress with `todowrite`. Do not generate or render a
report while an earlier data-gathering or comparison TODO is still active.

{file_context}
{session_context}
{{{{ task_progress }}}}
{ask_data_prompt_context}
""".strip()

        tool_pack = ToolPack(
            [
                execute_skill_script,
                get_skill_resource,
                execute_skill_script_file_tool,
                *attachment_tools,
                shell_interpreter_tool,
                html_interpreter_tool,
                todowrite_tool,
                question_tool,
                Terminate(),
            ]
            + ask_data_tools
            + business_tools
            + connector_tool_extras
        )
    else:
        # Full prompt with all tools when no skill is pre-selected
        workflow_prompt = f"""
You are the Datrix intelligent assistant, capable of autonomously selecting tools
to solve problems based on user tasks.
Please always response in the same language as the user's input language.

## Autonomous Decision Principles
1. Carefully analyze the user's task requirements.
2. Review the available skills list. When a skill is relevant to the task, use
`load_skill` to read its instructions and follow its workflow.
3. Select the tools needed for the task based on its requirements.
4. Every response must select one tool and provide its input in the ReAct format
   defined at the end of this prompt.
5. Wait for the system to return Observation before deciding on the next step.
6. When the task is completed, call the terminate tool to return the final result.
The Action Input format must be {{"result": "final answer"}}.
7. Todo alignment: every todo must represent a concrete user-requested result or
necessary work. Do not create a todo only for internal reasoning, a tool call,
returning the final answer, or terminating. Before terminate, compare the final
result with the original user request. If a plan item is no longer applicable,
mark it cancelled; if a requested result is still missing, continue working or
explain the blocker instead of terminating.
8. Strict TODO sequence: complete the current item and update it with `todowrite`
before starting work from a later item. Mentioning a next step or making a tool
call does not complete the current item.

## Task Management
For complex tasks that require 3 or more steps, decide which skills, tools,
resources, files, and clarifications are needed before submitting one complete
plan BEFORE execution. The accepted plan is the source of truth. Keep task IDs,
wording, priorities, count, and order unchanged. During execution, update only
statuses as work actually transitions. Never replace the plan because analysis or
tool results suggest a different approach. If a step is blocked, preserve the plan
and explain the blocker. Revise structure only when the user's latest message
explicitly asks to change the plan; ordinary follow-up questions or new findings
do not authorize it. Do not call `todowrite` when nothing changed. Do NOT use it
for simple single-step tasks.
Todo status is advisory progress metadata and must not override a valid answer
to the user's request. Judge completion against the original request, not only
whether every planned item was mechanically marked completed.
Before starting the next TODO's work, explicitly mark the current TODO completed
and the next TODO in_progress with `todowrite`. Do not generate or render a
report while an earlier data-gathering or comparison TODO is still active.

## Available Skills List (Pre-loaded)
{skills_context}

## Skill Execution Norms (Important)
When using a skill, the following rules must be followed:

### 1. Understand the Workflow
After loading the skill, carefully read the **Core Workflow** section in SKILL.md
and execute it in order. If a step explicitly states conditions to skip (such as
when user intent is clear), directly skip to the next step; do not force the
execution of every step. Prioritize producing results quickly, and perform
iterative optimization in subsequent steps.

### 2. Resource Usage Timing
- **Need to calculate/process data** -> Use `execute_skill_script_file` to execute
scripts in the skill's scripts directory (this tool automatically handles images
and data recording). Parameters are {{"skill_name": "skill name",
"script_file_name": "script.py", "args": {{parameters}}}}.
- **Need to understand indicator definitions/analysis framework** -> Use
`get_skill_resource` and specify the `references/xxx.md` path to read the
reference document.
- **Encounter image file** -> If the model does not support image input, it will
return an error prompt.

### 3. Execution Order
Complete each workflow step before moving to the next. Do not mix multiple tool
calls in the same step.

## Available Tools Description
1. **load_skill**: Load skill content by skill name and file path.
Parameters: {{"skill_name": "skill name", "file_path": "skill file path"}}
2. **execute_skill_script_file**: Execute script files in the skill's scripts
directory. Parameters: {{"skill_name": "skill name",
"script_file_name": "script file name", "args": {{parameters}}}}
3. **get_skill_resource**: Read reference documents in the skill.
Parameters: {{"skill_name": "skill name", "resource_path": "resource path"}}
4. **execute_skill_script**: Execute the inline script defined in the skill.
Parameters: {{"skill_name": "skill name", "script_name": "script name",
"args": {{parameters}}}}
5. **shell_interpreter**: Execute shell/bash commands.
Parameters: {{"code": "shell command"}}
6. **code_interpreter**: Execute arbitrary Python code.
Parameters: {{"code": "python code string"}}
7. **load_file**: Load uploaded file info. Parameters: none.
8. **execute_analysis**: Execute quick analysis on uploaded Excel/CSV file.
9. **list_attachments**: List uploaded files and parse status. Parameters: none.
10. **parse_attachment**: Parse uploaded documents into structured blocks.
Parameters: {{"file_path": "optional uploaded path"}}.
11. **search_attachment**: Search parsed document blocks by keyword.
Parameters: {{"query": "keywords", "file_path": "optional uploaded path"}}.
12. **read_attachment_region**: Read blocks filtered by page, slide, line, table,
worksheet, row, or type. Parameters include `sheet`, `row_start`, and `row_end`.
13. **load_tools**: Resolve required tools for the selected skill. Parameters: none.
14. **execute_tool**: Execute a tool by name with JSON args.
Parameters: {{"tool_name": "tool name", "args": {{parameters}}}}
11. **html_interpreter**: Render HTML as an interactive page in the report panel.
It accepts complete HTML, a template with data, an HTML file path, or a structured
dashboard report configuration. Supported arguments include `html`, `title`,
`template_path` with `data`, `file_path`, and `dashboard_report`.
12. **todowrite**: Create a full plan once for complex tasks, after deciding the
needed skills/tools/resources. The first accepted plan locks task IDs, wording,
priority, count, and order. Subsequent calls may only update statuses; do not
replan unless the user's latest message explicitly requests a plan change. Do not
call again when unchanged. Each item has id, content, status (pending | in_progress
| completed | cancelled), and priority.
Parameters: {{"todos": [{{...}}]}}
13. **question**: Ask the user a question and wait for their response. Use this tool
   when you need user input, clarification, or a decision to proceed. The tool blocks
   until the user answers.
   Parameters: {{"questions": [{{"question": "...", "header": "...", "options": [
   {{"label": "...", "description": "..."}}, ...]}}]}}. Set multiple=true to allow
   multiple selections. The tool returns the user's selected answers.
14. **terminate**: Finish the task. Parameters: {{"result": "final answer"}}

{file_context}
{session_context}
{{{{ task_progress }}}}
{ask_data_prompt_context}
""".strip()

        tool_pack = ToolPack(
            [
                load_skill_tool,
                load_tools_tool,
                execute_skill_script,
                get_skill_resource,
                execute_skill_script_file_tool,
                code_interpreter_tool,
                load_file_tool,
                execute_analysis_tool,
                *attachment_tools,
                shell_interpreter_tool,
                html_interpreter_tool,
                todowrite_tool,
                execute_tool_tool,
                question_tool,
                Terminate(),
            ]
            + ask_data_tools
            + business_tools
            + connector_tool_extras
        )

    # Debug: print all registered tools
    logger.info(f"ToolPack resources: {list(tool_pack._resources.keys())}")
    if "execute_skill_script" not in tool_pack._resources:
        logger.error("execute_skill_script NOT in ToolPack!")

    # --- Connector system prompt injection (T11) ---
    try:
        from dbgpt.agent.resource.connector.manager import (
            ConnectorManager as _ConnectorManager,
        )

        _cm = CFG.SYSTEM_APP.get_component(
            "connector_manager", _ConnectorManager, default_component=None
        )
        if _cm is not None and connector_ids:
            _active = _cm.list_active()
            # Only describe connectors the user explicitly selected.
            # Iterate connector_ids (not _active) so prompt order matches
            # user selection order and stays consistent with _select_connector_tools.
            _active_map = {c["connector_id"]: c for c in _active if isinstance(c, dict)}
            _selected = [
                _active_map[cid] for cid in connector_ids if cid in _active_map
            ]
            if _selected:
                _connector_lines = []
                for _c in _selected:
                    _tool_lines = []
                    for t in _c.get("tools", []):
                        _name = t.get("name", "unknown")
                        _desc = t.get("description", "") or "(no description)"
                        _args_schema = t.get("args", {}) or {}
                        # Render args schema as concise Parameters description
                        if _args_schema:
                            _param_parts = []
                            for _arg_name, _arg_meta in _args_schema.items():
                                if isinstance(_arg_meta, dict):
                                    _arg_type = _arg_meta.get("type", "any")
                                    _req = (
                                        "required"
                                        if _arg_meta.get("required")
                                        else "optional"
                                    )
                                    _arg_desc = _arg_meta.get("description", "")
                                    if _arg_desc:
                                        _trimmed_desc = (
                                            _arg_desc[:120] + "..."
                                            if len(_arg_desc) > 120
                                            else _arg_desc
                                        )
                                        _param_parts.append(
                                            f'"{_arg_name}": <{_arg_type}, {_req}, '
                                            f"{_trimmed_desc}>"
                                        )
                                    else:
                                        _param_parts.append(
                                            f'"{_arg_name}": <{_arg_type}, {_req}>'
                                        )
                                else:
                                    _param_parts.append(f'"{_arg_name}": <any>')
                            _params_str = "{" + ", ".join(_param_parts) + "}"
                        else:
                            _params_str = "{}"
                        _tool_lines.append(
                            f"  - **{_name}**: {_desc}\n    Parameters: {_params_str}"
                        )
                    _connector_lines.append(
                        f"### {_c.get('name', 'unknown')} "
                        f"({_c.get('connector_type', 'unknown')})\n"
                        f"{_c.get('description', '') or '(no description)'}\n\n"
                        f"Tools (call directly with `Action: <tool_name>`):\n"
                        + "\n".join(_tool_lines)
                        + "\n\nNote: Write operations require user confirmation."
                    )
                _connector_prompt = (
                    "\n\n## Available MCP Connector Tools\n"
                    "You have access to the following external MCP connectors. "
                    "All listed tools are pre-registered — invoke them directly "
                    "with `Action: <tool_name>`, NOT through `execute_tool`.\n"
                    + "\n\n".join(_connector_lines)
                )
                workflow_prompt += _connector_prompt
    except Exception:
        pass  # graceful degradation
    # --- End connector system prompt injection ---

    # Keep one canonical output contract at the end of both skill and regular
    # prompts so model-specific reasoning text cannot replace the executable step.
    workflow_prompt += "\n\n" + REACT_OUTPUT_FORMAT_INSTRUCTIONS
    if ask_data_prompt_context:
        workflow_prompt += (
            "\n\nException for AskData turns: If you called `ask_data_query` in this turn "
            "and are NOT delivering an HTML report via `html_interpreter`, do NOT write full "
            "tables, multi-section analysis, or “数据口径” inside `terminate`'s "
            "`Action Input.result`; pass only a 1-sentence handoff note (<= 100 chars) so the "
            "dedicated final-answer writer can stream the full answer from tool evidence, "
            "full Ontology analysis rules, and `data_caliber`."
        )

    # Convert workflow_prompt to PromptTemplate so it is used as system prompt
    # Use jinja2 format to avoid issues with JSON braces { } in the prompt
    workflow_prompt_template = PromptTemplate(
        template=workflow_prompt,
        input_variables=[],
        template_format="jinja2",
    )

    class DataChatAgent(ReActAgent):
        async def act(self, *args, **kwargs):
            output = await super().act(*args, **kwargs)
            requested_call_id = react_state.pop("ask_data_reply_call_id", None)
            evidence = (
                react_state.get("ask_data_evidence", {}).get(requested_call_id)
                if requested_call_id
                else None
            )
            if _should_directly_finalize_ask_data(
                output,
                requested_call_id=requested_call_id,
                evidence=evidence,
                cancelled=cancel_event.is_set(),
                has_open_tasks=_has_open_task_plan(_todo_list),
                has_active_skill=bool(react_state.get("matched")),
                has_pending_query=bool(react_state.get("ask_data_pending_query_id")),
            ):
                output.terminate = True
            return output

    agent_builder = (
        DataChatAgent(
            max_retry_count=react_max_steps,
            llm_inference_retry_count=react_llm_error_limit,
            llm_error_retry_limit=react_llm_error_limit,
            parse_error_retry_limit=react_parse_error_limit,
            same_action_repeat_limit=react_same_action_repeat_limit,
        )
        .bind(context)
        .bind(agent_memory)
        .bind(llm_config)
        .bind(tool_pack)
        .bind(workflow_prompt_template)
    )

    agent = await agent_builder.build()

    parser = ReActOutputParser()
    received = AgentMessage(content=received_content)
    # stream_queue and stream_callback were created earlier (before ToolPack)
    # so that the question tool can use them.

    # Wire up context-management status events into the SSE stream.
    async def _context_status_callback(status: Dict[str, Any]) -> None:
        await stream_queue.put({"type": "context.status", **status})

    agent.init_context_management(
        config=context_budget_config,
        model_name=dialogue.model_name,
        on_status_event=_context_status_callback,
    )

    async def run_agent():
        return await agent.generate_reply(
            received_message=received,
            sender=agent,
            stream_callback=stream_callback,
        )

    agent_task = asyncio.create_task(run_agent())
    round_step_map: Dict[int, str] = {}
    round_step_started: Dict[int, float] = {}
    round_stream_text: Dict[int, str] = {}
    round_detected_action: Dict[int, str] = {}
    round_placeholder_only: set[int] = set()
    pending_action_intentions: Dict[int, str] = {}
    pending_action_reasons: Dict[int, str] = {}
    # --- History persistence: collect step data during streaming ---
    history_steps: List[Dict[str, Any]] = []
    current_history_step: Optional[Dict[str, Any]] = None
    ask_data_stage_started: Dict[str, float] = {}
    ask_data_finished_at: Optional[float] = None
    ask_data_call_duration_ms: Dict[str, int] = {}

    def persist_task_checkpoint(
        status: str,
        final_content: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        try:
            checkpoint = update_react_task_checkpoint(
                session_state,
                task_id=str(react_state.get("task_id") or react_state["turn_id"]),
                original_request=user_input,
                task_plan=list(_todo_list),
                history_steps=history_steps,
                status=status,
                plan_id=todo_plan_state.get("plan_id"),
                plan_revision=todo_plan_state.get("revision", 0),
                plan_sequence=todo_plan_state.get("sequence", 0),
                final_content=final_content,
                error_message=error_message,
                round_index=storage_conv.chat_order,
            )
            if checkpoint:
                save_react_session_state(session_state)
        except Exception:
            logger.debug("Failed to persist ReAct task checkpoint", exc_info=True)

    def render_ask_data_stage_output(item: Dict[str, Any]) -> str:
        lines = [
            f"### {item.get('title') or 'AskData'}",
            f"- 阶段：`{item.get('stage') or 'query'}`",
            f"- 状态：`{item.get('status') or 'running'}`",
        ]
        duration_ms = item.get("duration_ms")
        if isinstance(duration_ms, (int, float)):
            lines.append(f"- 耗时：{duration_ms / 1000:.2f} 秒")
        detail = item.get("detail")
        if detail:
            lines.append(f"- 说明：{detail}")
        scene = item.get("scene")
        if isinstance(scene, dict):
            if scene.get("name"):
                lines.append(f"- 场景：`{scene['name']}`")
            if scene.get("scene_id"):
                lines.append(f"- 场景 ID：`{scene['scene_id']}`")
        result = item.get("result")
        if isinstance(result, dict):
            for key, label in (
                ("row_count", "返回行数"),
                ("truncated", "结果已截断"),
                ("result_count", "成功任务数"),
                ("error_count", "失败任务数"),
                ("status", "查询状态"),
                ("query_id", "Query ID"),
            ):
                if key in result and result[key] is not None:
                    lines.append(f"- {label}：{result[key]}")
        error = item.get("error")
        if isinstance(error, dict) and error.get("message"):
            lines.append(f"- 错误：{error['message']}")
        return "\n".join(lines)

    def finalize_open_ask_data_stages(status: str) -> None:
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        for item in history_steps:
            if item.get("action") != "ask_data_stage" or item.get("status") != "running":
                continue
            item["status"] = status
            item["ended_at"] = now
            started = ask_data_stage_started.pop(str(item.get("id") or ""), None)
            if started is not None:
                item["duration_ms"] = max(0, int((monotonic() - started) * 1000))
            outputs = item.get("outputs") or []
            if outputs:
                outputs[0]["content"] = render_ask_data_stage_output(item)

    def record_ask_data_stage_for_history(event: Dict[str, Any]) -> None:
        stage = str(event.get("stage") or "query")
        call_id = str(event.get("call_id") or "legacy")
        title = str(event.get("title") or "AskData")
        detail = str(event.get("detail") or "")
        duration_ms = event.get("duration_ms")
        status_raw = str(event.get("status") or "").lower()
        if status_raw in {"error", "failed"}:
            status = "failed"
        elif status_raw in {"running", "done", "cancelled", "skipped"}:
            status = status_raw
        elif status_raw in {"succeeded", "completed"}:
            status = "done"
        elif not status_raw:
            status = "done"
        else:
            status = "failed"
        action = "ask_data_stage"
        step_id = str(event.get("node_id") or f"ask-data-{call_id}-{stage}")
        payload = {
            "id": step_id,
            "title": title,
            "detail": detail,
            "thought": None,
            "action_intention": None,
            "action_reason": None,
            "action": action,
            "action_input": None,
            "ask_data_call_id": call_id,
            "parent_id": event.get("parent_node_id")
            or (f"ask-data-{call_id}-query" if stage != "query" else None),
            "schema_version": event.get("schema_version", 1),
            "stage": stage,
            "scope": event.get("scope"),
            "task_id": event.get("task_id"),
            "scene": {
                "scene_id": event.get("scene_id"),
                "name": event.get("scene_name"),
            }
            if event.get("scene_id") or event.get("scene_name")
            else None,
            "started_at": event.get("started_at"),
            "ended_at": event.get("ended_at"),
            "duration_ms": duration_ms,
            "result": event.get("result"),
            "error": event.get("error"),
            "outputs": [],
            "status": status,
        }
        payload["outputs"] = [
            {
                "output_type": "markdown",
                "content": render_ask_data_stage_output(payload),
            }
        ]
        if status == "running":
            ask_data_stage_started[step_id] = monotonic()
        else:
            ask_data_stage_started.pop(step_id, None)
            if (
                stage == "query"
                and isinstance(duration_ms, (int, float))
                and status in {"done", "failed", "cancelled"}
            ):
                ask_data_call_duration_ms[call_id] = int(duration_ms)
        for idx, item in enumerate(history_steps):
            if item.get("id") == step_id:
                history_steps[idx] = payload
                return
        history_steps.append(payload)

    # Emit pre-loaded skill as an SSE step before agent starts processing
    if pre_matched_skill:
        skill_step_id, skill_step_event = build_step(
            f"Load Skill: {pre_matched_skill.metadata.name}",
            "Pre-loaded skill from user selection",
            phase="加载技能",
        )
        current_history_step = {
            "id": skill_step_id,
            "title": f"Load Skill: {pre_matched_skill.metadata.name}",
            "detail": "Pre-loaded skill from user selection",
            "phase": "加载技能",
            "thought": None,
            "action": None,
            "action_input": None,
            "outputs": [],
            "status": "done",
        }
        yield skill_step_event
        # Emit skill metadata as text chunk
        skill_desc = (
            f"Skill: {pre_matched_skill.metadata.name}"
            f" - {pre_matched_skill.metadata.description}"
        )
        yield step_chunk(skill_step_id, "text", skill_desc)
        current_history_step["outputs"].append(
            {"output_type": "text", "content": skill_desc}
        )
        # Emit skill instructions as markdown content (shows in right panel)
        if pre_matched_skill.instructions:
            yield step_chunk(skill_step_id, "markdown", pre_matched_skill.instructions)
            current_history_step["outputs"].append(
                {
                    "output_type": "markdown",
                    "content": pre_matched_skill.instructions,
                }
            )
        yield step_done(skill_step_id)
        history_steps.append(current_history_step)
        current_history_step = None

    stream_idle_timeout = _react_stream_idle_timeout()
    last_stream_activity = monotonic()
    planning_timeout = False
    while True:
        if cancel_event.is_set():
            break
        if agent_task.done() and stream_queue.empty():
            break
        try:
            event = await asyncio.wait_for(stream_queue.get(), timeout=0.1)
        except asyncio.CancelledError:
            cancel_event.set()
            if current_history_step is not None:
                current_history_step["status"] = "cancelled"
                history_steps.append(current_history_step)
                current_history_step = None
            for item in history_steps:
                if item.get("status") == "running":
                    item["status"] = "cancelled"
            finalize_open_ask_data_stages("cancelled")
            for item in _todo_list:
                if item.get("status") in {"pending", "in_progress"}:
                    item["status"] = "cancelled"

            final_content = "任务已取消。"
            outcome = _react_outcome_payload(
                status=REACT_STATUS_CANCELLED,
                termination_reason=REACT_REASON_CANCELLED,
                history_steps=history_steps,
                max_steps=react_max_steps,
                error_message="SSE stream disconnected before completion",
            )
            persist_task_checkpoint(
                outcome["status"], final_content, outcome.get("error_message")
            )
            try:
                update_react_session_after_turn(
                    session_state,
                    react_state,
                    history_steps,
                    final_content,
                    skills_dir=skills_dir,
                    status=outcome["status"],
                    termination_reason=outcome["termination_reason"],
                    error_message=outcome.get("error_message"),
                    run_summary=outcome,
                )
                save_react_session_state(session_state)
            except Exception:
                logger.debug(
                    "Failed to save disconnected ReAct session state", exc_info=True
                )
            try:
                history_payload = json.dumps(
                    {
                        "version": 2,
                        "type": "react-agent",
                        **outcome,
                        "turn_id": react_state.get("turn_id"),
                        "task_id": react_state.get("task_id"),
                        "round_index": storage_conv.chat_order,
                        "plan_id": todo_plan_state.get("plan_id"),
                        "plan_revision": todo_plan_state.get("revision", 0),
                        "plan_sequence": todo_plan_state.get("sequence", 0),
                        "final_content": final_content,
                        "steps": history_steps,
                        "task_plan": list(_todo_list),
                        "generated_images": react_state.get("generated_images", []),
                        "session_state": session_state,
                    },
                    ensure_ascii=False,
                )
                storage_conv.add_view_message(history_payload)
                storage_conv.end_current_round()
                storage_conv.save_to_storage()
            except Exception:
                logger.debug("Failed to persist disconnected ReAct run", exc_info=True)
            if not agent_task.done():
                agent_task.cancel()
            raise
        except asyncio.TimeoutError:
            if (
                stream_idle_timeout > 0
                and current_history_step is None
                and monotonic() - last_stream_activity >= stream_idle_timeout
            ):
                planning_timeout = True
                cancel_event.set()
                break
            continue

        last_stream_activity = monotonic()
        event_type = event.get("type")
        if event_type == "context.status":
            # Forward context-management status to frontend as-is.
            yield _sse_event(event)
        elif event_type.startswith("ask_data."):
            if event_type == "ask_data.stage":
                # Close any transient planning node once real AskData stages begin.
                for placeholder_round in list(round_placeholder_only):
                    round_placeholder_only.discard(placeholder_round)
                    placeholder_id = round_step_map.pop(placeholder_round, None)
                    if placeholder_id:
                        yield step_done(placeholder_id)
                record_ask_data_stage_for_history(event)
                if event.get("stage") == "query" and event.get("status") == "done":
                    ask_data_finished_at = monotonic()
            yield _sse_event(event)
        elif event_type in ("question.asked", "question.replied", "question.rejected"):
            # Forward human-in-the-loop question events to frontend as-is.
            yield _sse_event(event)
        elif event_type == "thinking":
            # Keep only the short action status for execution-step metadata.
            # ReAct reasoning stays private; final-response reasoning is streamed
            # by the dedicated finalizer after the task completes.
            round_num = int(event.get("round") or (len(round_step_map) + 1))
            llm_reply = event.get("llm_reply") or ""
            action_intention = None
            action_reason = None
            parsed_action = None
            try:
                steps = parser.parse(llm_reply)
                if steps:
                    action_intention = steps[0].action_intention
                    action_reason = steps[0].action_reason
                    parsed_action = steps[0].action
            except Exception:
                pass

            intention_text = normalize_display_text(action_intention)
            if intention_text:
                pending_action_intentions[round_num] = intention_text
            reason_text = normalize_display_text(action_reason)
            if reason_text:
                pending_action_reasons[round_num] = reason_text

            if parsed_action and round_num not in round_detected_action:
                round_detected_action[round_num] = parsed_action
                live_title, live_detail, live_action, is_transient = (
                    _live_action_step_spec(parsed_action)
                )
                if round_num in round_step_map:
                    if not is_transient:
                        round_placeholder_only.discard(round_num)
                    yield _sse_event(
                        {
                            "type": "step.start",
                            "step": step,
                            "id": round_step_map[round_num],
                            "title": live_title,
                            "detail": live_detail,
                            "action": live_action,
                        }
                    )
                else:
                    live_step_id, live_step_event = build_step(
                        live_title,
                        live_detail,
                        action=live_action,
                    )
                    round_step_map[round_num] = live_step_id
                    round_step_started[round_num] = monotonic()
                    if is_transient:
                        round_placeholder_only.add(round_num)
                    yield live_step_event

        elif event_type == "thinking_chunk":
            # Keep ReAct internal reasoning private, but surface a live running
            # timeline node and upgrade it in-place as soon as `Action: <tool>`
            # is streamed (e.g. `code_interpreter` -> "指标计算中").
            round_num = int(event.get("round") or (len(round_step_map) + 1))
            if round_num not in round_step_map:
                placeholder_id, placeholder_event = build_step(
                    "正在规划下一步",
                    "正在分析任务并决定下一步操作",
                    action="react_thinking",
                )
                round_step_map[round_num] = placeholder_id
                round_step_started[round_num] = monotonic()
                round_placeholder_only.add(round_num)
                yield placeholder_event
            delta_text = event.get("delta_text") or ""
            if delta_text:
                round_stream_text[round_num] = (
                    round_stream_text.get(round_num, "") + delta_text
                )
                if round_num not in round_detected_action:
                    detected_action = _detect_streamed_react_action(
                        round_stream_text[round_num]
                    )
                    if detected_action:
                        round_detected_action[round_num] = detected_action
                        live_title, live_detail, live_action, is_transient = (
                            _live_action_step_spec(detected_action)
                        )
                        if not is_transient:
                            round_placeholder_only.discard(round_num)
                        yield _sse_event(
                            {
                                "type": "step.start",
                                "step": step,
                                "id": round_step_map[round_num],
                                "title": live_title,
                                "detail": live_detail,
                                "action": live_action,
                            }
                        )
            continue

        elif event_type == "act":
            # Create step ONLY when action is confirmed
            round_num = int(event.get("round") or (len(round_step_map) + 1))

            action_output = event.get("action_output") or {}
            action = action_output.get("action")
            action_input = action_output.get("action_input")
            if action_output.get("is_exe_success", True):
                for recovered_step_id in _mark_recovered_parse_errors(history_steps):
                    yield _sse_event(
                        {
                            "type": "step.retry_resolved",
                            "id": recovered_step_id,
                        }
                    )
            action_input_data = None
            if action_input is not None:
                if isinstance(action_input, str):
                    try:
                        action_input_data = json.loads(action_input)
                    except Exception:
                        action_input_data = action_input
                else:
                    action_input_data = action_input

            # Skip step display for terminate action — its output will be
            # sent as a streaming "final" event instead of a step card.
            # Also skip emitting the thought for terminate since it's noise.
            # Note: TerminateAction.run() sets terminate=True but does NOT
            # set the action field, so we must check the terminate boolean.
            is_terminate = action_output.get("terminate") or (
                action and action.lower() == "terminate"
            )
            if is_terminate and action != "ask_data_query":
                pending_action_intentions.pop(round_num, None)
                pending_action_reasons.pop(round_num, None)
                round_placeholder_only.discard(round_num)
                round_step_started.pop(round_num, None)
                round_stream_text.pop(round_num, None)
                round_detected_action.pop(round_num, None)
                term_placeholder_id = round_step_map.pop(round_num, None)
                if term_placeholder_id:
                    yield step_done(term_placeholder_id)
                continue

            # ── TodoWrite: emit plan.update SSE and show step card ──
            if action and action.lower() == "todowrite":
                pending_action_intentions.pop(round_num, None)
                pending_action_reasons.pop(round_num, None)
                # Extract todos from observation JSON
                obs_text = action_output.get("observations") or action_output.get(
                    "content"
                )
                todos_payload: List[Dict[str, str]] = []
                plan_metadata: Dict[str, Any] = {}
                plan_changed = False
                if obs_text:
                    try:
                        obs_json = (
                            json.loads(obs_text)
                            if isinstance(obs_text, str)
                            else obs_text
                        )
                        if isinstance(obs_json, dict):
                            todos_payload = obs_json.get("__todos__", [])
                            plan_metadata = obs_json.get("__plan__", {})
                            plan_changed = bool(obs_json.get("__plan_update__"))
                    except Exception:
                        pass
                # Fallback: read from the closure variable
                if not todos_payload and _todo_list:
                    todos_payload = list(_todo_list)
                if not plan_metadata:
                    plan_metadata = {
                        "plan_id": todo_plan_state.get("plan_id"),
                        "revision": todo_plan_state.get("revision", 0),
                        "sequence": todo_plan_state.get("sequence", 0),
                    }
                if not plan_changed:
                    if current_history_step is not None:
                        current_history_step["status"] = "done"
                        history_steps.append(current_history_step)
                        current_history_step = None
                    round_placeholder_only.discard(round_num)
                    round_step_started.pop(round_num, None)
                    round_stream_text.pop(round_num, None)
                    round_detected_action.pop(round_num, None)
                    if round_num in round_step_map:
                        yield step_done(round_step_map.pop(round_num))
                    persist_task_checkpoint("in_progress")
                    continue
                yield _sse_event(
                    {
                        "type": "plan.update",
                        "tasks": todos_payload,
                        "plan_id": plan_metadata.get("plan_id"),
                        "revision": plan_metadata.get("revision", 0),
                        "sequence": plan_metadata.get("sequence", 0),
                    }
                )

                _td_total = len(todos_payload)
                _td_done = sum(
                    1 for t in todos_payload if t.get("status") == "completed"
                )
                if _td_done == 0:
                    todo_state = "init"
                elif _td_done == _td_total and _td_total > 0:
                    todo_state = "done"
                else:
                    todo_state = "progress"

                todo_meta = {
                    "state": todo_state,
                    "done": _td_done,
                    "total": _td_total,
                }
                _todo_step_title = (
                    f"TODO::{todo_state}:{_td_done}/{_td_total}"
                    if _td_total > 0
                    else f"TODO::{todo_state}"
                )

                # Emit or update the step card for this round
                # NOTE: Do NOT set phase — let it fall into the default
                # "Execution Steps" group so todowrite cards appear inline
                # alongside other action steps in chronological order.
                round_placeholder_only.discard(round_num)
                round_step_started.pop(round_num, None)
                round_stream_text.pop(round_num, None)
                round_detected_action.pop(round_num, None)
                if round_num in round_step_map:
                    todo_step_id = round_step_map[round_num]
                    yield _sse_event(
                        {
                            "type": "step.start",
                            "step": step,
                            "id": todo_step_id,
                            "title": _todo_step_title,
                            "detail": "todowrite",
                            "action": "todowrite",
                            "todo_meta": todo_meta,
                        }
                    )
                else:
                    todo_step_id, todo_step_event = build_step(
                        _todo_step_title,
                        "todowrite",
                    )
                    round_step_map[round_num] = todo_step_id
                    yield _sse_event(
                        {
                            "type": "step.start",
                            "step": step,
                            "id": todo_step_id,
                            "title": _todo_step_title,
                            "detail": "todowrite",
                            "todo_meta": todo_meta,
                        }
                    )

                yield step_meta(
                    round_step_map[round_num],
                    None,
                    action,
                    None,
                    _todo_step_title,
                    todo_meta=todo_meta,
                )
                history_steps.append(
                    {
                        "id": round_step_map[round_num],
                        "title": _todo_step_title,
                        "detail": "todowrite",
                        "thought": None,
                        "action_intention": None,
                        "action_reason": None,
                        "action": action,
                        "action_input": None,
                        "outputs": [],
                        "status": "done",
                        "todo_meta": todo_meta,
                    }
                )
                persist_task_checkpoint("in_progress")
                yield step_done(round_step_map[round_num])
                continue

            action_intention = normalize_display_text(
                action_output.get("action_intention")
                or pending_action_intentions.pop(round_num, None)
                or action_output.get("phase")
            )
            action_reason = normalize_display_text(
                action_output.get("action_reason")
                or pending_action_reasons.pop(round_num, None)
            )
            display_thought = None

            round_placeholder_only.discard(round_num)
            round_started_at = round_step_started.pop(round_num, None)
            round_stream_text.pop(round_num, None)
            round_detected_action.pop(round_num, None)

            # Use the actual action name as the step title (Manus-style UI)
            action_title = action or f"ReAct Round {round_num}"
            if round_num in round_step_map:
                # Step already exists (from thinking) - update title & action with same id
                react_step_id = round_step_map[round_num]
                updated_event = _sse_event(
                    {
                        "type": "step.start",
                        "step": step,
                        "id": react_step_id,
                        "title": action_title,
                        "detail": "Thought/Action/Observation",
                        **({"action": action} if action else {}),
                    }
                )
                yield updated_event
            else:
                react_step_id, react_step_event = build_step(
                    action_title,
                    "Thought/Action/Observation",
                    action=action,
                )
                round_step_map[round_num] = react_step_id
                yield react_step_event

            # --- History: create step record ---
            action_input_str = None
            if action_input is not None:
                action_input_str = (
                    action_input
                    if isinstance(action_input, str)
                    else json.dumps(action_input, ensure_ascii=False)
                )
            current_history_step = {
                "id": react_step_id,
                "title": action_title,
                "detail": "Thought/Action/Observation",
                "thought": display_thought,
                "action_intention": action_intention,
                "action_reason": action_reason,
                "action": action,
                "action_input": action_input_str,
                "outputs": [],
                "status": "running",
                "error_type": action_output.get("error_type"),
                "error_message": action_output.get("error_message"),
            }

            # Stream action code to frontend for right panel
            # (code_interpreter)
            code_payload = None
            if action == "code_interpreter" and isinstance(action_input_data, dict):
                code_payload = action_input_data.get("code")
            if isinstance(code_payload, str) and code_payload.strip():
                yield step_chunk(react_step_id, "code", code_payload)
                if current_history_step is not None:
                    current_history_step["outputs"].append(
                        {"output_type": "code", "content": code_payload}
                    )

            observation_text = action_output.get("observations") or action_output.get(
                "content"
            )
            if action == "html_interpreter":
                observation_text = action_output.get("content") or observation_text
            ask_data_result_payload = (
                _extract_ask_data_payload(observation_text)
                if action and action.lower() == "ask_data_query"
                else None
            )
            ask_data_call_id = (
                str(ask_data_result_payload.get("call_id"))
                if ask_data_result_payload and ask_data_result_payload.get("call_id")
                else None
            )
            ask_data_reused = bool(
                ask_data_result_payload and ask_data_result_payload.get("reused")
            )
            ask_data_duration_ms = (
                ask_data_call_duration_ms.get(ask_data_call_id)
                if ask_data_call_id and not ask_data_reused
                else None
            )
            step_duration_ms = (
                ask_data_duration_ms
                if ask_data_duration_ms is not None
                else (
                    max(0, int((monotonic() - round_started_at) * 1000))
                    if round_started_at is not None
                    else None
                )
            )
            if step_duration_ms is not None and current_history_step is not None:
                current_history_step["duration_ms"] = step_duration_ms

            # Emit thinking metadata
            if action or action_input:
                step_action_input = (
                    None if action == "code_interpreter" else action_input
                )
                yield step_meta(
                    react_step_id,
                    display_thought,
                    action,
                    step_action_input,
                    action_title,
                    action_intention=action_intention,
                    action_reason=action_reason,
                    ask_data_call_id=ask_data_call_id,
                    ask_data_reused=ask_data_reused,
                    duration_ms=step_duration_ms,
                )

            # Emit observation (action execution result)
            if observation_text:
                raw_chunks = emit_tool_chunks(react_step_id, observation_text)
                if raw_chunks:
                    for chunk in raw_chunks:
                        yield chunk
                else:
                    for chunk in chunk_text(str(observation_text), max_len=600):
                        yield step_chunk(react_step_id, "text", chunk)
                # --- History: collect outputs from observation ---
                if current_history_step is not None:
                    parsed_obs = None
                    if isinstance(observation_text, str):
                        try:
                            parsed_obs = json.loads(observation_text)
                        except Exception:
                            pass
                    if isinstance(parsed_obs, dict) and isinstance(
                        parsed_obs.get("chunks"), list
                    ):
                        for item in parsed_obs["chunks"]:
                            if isinstance(item, dict):
                                current_history_step["outputs"].append(
                                    {
                                        "output_type": item.get("output_type", "text"),
                                        "content": item.get("content"),
                                    }
                                )
                    elif isinstance(observation_text, str) and observation_text:
                        current_history_step["outputs"].append(
                            {
                                "output_type": "text",
                                "content": observation_text,
                            }
                        )

            # Mark step as done and track as last completed
            status = "done" if action_output.get("is_exe_success", True) else "failed"
            error_type = action_output.get("error_type")
            error_message = action_output.get("error_message")
            yield step_done(react_step_id, status, error_type, error_message, duration_ms=step_duration_ms)
            if (
                status == "done"
                and action
                and action.lower() != "todowrite"
                and should_advance_todo(action, observation_text)
            ):
                updated_todos = advance_todo_list()
                if updated_todos:
                    yield _sse_event(
                        {
                            "type": "plan.update",
                            "tasks": updated_todos,
                            "plan_id": todo_plan_state.get("plan_id"),
                            "revision": todo_plan_state.get("revision", 0),
                            "sequence": todo_plan_state.get("sequence", 0),
                        }
                    )
            # --- History: finalize step ---
            if current_history_step is not None:
                current_history_step["status"] = status
                if error_type:
                    current_history_step["error_type"] = error_type
                if error_message:
                    current_history_step["error_message"] = error_message
                if ask_data_call_id:
                    current_history_step["ask_data_call_id"] = ask_data_call_id
                if ask_data_reused:
                    current_history_step["ask_data_reused"] = True
                history_steps.append(current_history_step)
                current_history_step = None
            persist_task_checkpoint("in_progress")

    if cancel_event.is_set():
        if current_history_step is not None:
            current_history_step["status"] = "cancelled"
            history_steps.append(current_history_step)
            current_history_step = None
        for item in history_steps:
            if item.get("status") == "running":
                item["status"] = "cancelled"
        finalize_open_ask_data_stages("cancelled")
        if not planning_timeout:
            for item in _todo_list:
                if item.get("status") in {"pending", "in_progress"}:
                    item["status"] = "cancelled"
        if not agent_task.done():
            agent_task.cancel()
        try:
            await agent_task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.debug("Cancelled react agent task ended with error", exc_info=True)

        final_content = (
            "模型长时间未返回下一步规划，任务已暂停；输入“继续”可恢复。"
            if planning_timeout
            else "任务已取消。"
        )
        outcome = _react_outcome_payload(
            status=REACT_STATUS_INCOMPLETE
            if planning_timeout
            else REACT_STATUS_CANCELLED,
            termination_reason=REACT_REASON_STREAM_IDLE_TIMEOUT
            if planning_timeout
            else REACT_REASON_CANCELLED,
            history_steps=history_steps,
            max_steps=react_max_steps,
            error_message=(
                "No ReAct stream event received before the planning idle timeout."
                if planning_timeout
                else None
            ),
        )
        persist_task_checkpoint(outcome["status"], final_content)
        try:
            update_react_session_after_turn(
                session_state,
                react_state,
                history_steps,
                final_content,
                skills_dir=skills_dir,
                status=outcome["status"],
                termination_reason=outcome["termination_reason"],
                error_message=outcome.get("error_message"),
                run_summary=outcome,
            )
            save_react_session_state(session_state)
        except Exception:
            logger.debug("Failed to save cancelled ReAct session state", exc_info=True)
        history_payload = json.dumps(
            {
                "version": 2,
                "type": "react-agent",
                **outcome,
                "turn_id": react_state.get("turn_id"),
                "task_id": react_state.get("task_id"),
                "round_index": storage_conv.chat_order,
                "plan_id": todo_plan_state.get("plan_id"),
                "plan_revision": todo_plan_state.get("revision", 0),
                "plan_sequence": todo_plan_state.get("sequence", 0),
                "final_content": final_content,
                "steps": history_steps,
                "task_plan": list(_todo_list),
                "generated_images": react_state.get("generated_images", []),
                "session_state": session_state,
            },
            ensure_ascii=False,
        )
        storage_conv.add_view_message(history_payload)
        storage_conv.end_current_round()
        storage_conv.save_to_storage()
        yield _sse_event(
            {
                "type": "run.incomplete" if planning_timeout else "run.cancelled",
                "run_id": run_id,
                **outcome,
            }
        )
        yield _sse_event({"type": "final", "content": final_content, **outcome})
        yield _sse_event({"type": "done"})
        return

    try:
        reply = await agent_task
    except Exception as e:
        finalize_open_ask_data_stages("failed")
        err_msg = f"React agent failed: {e}"
        outcome = _react_outcome_payload(
            status=REACT_STATUS_FAILED,
            termination_reason=REACT_REASON_LLM_ERROR
            if _looks_like_llm_error_text(str(e))
            else REACT_REASON_EXCEPTION,
            history_steps=history_steps,
            max_steps=react_max_steps,
            error_message=str(e),
        )
        persist_task_checkpoint(
            outcome["status"], err_msg, outcome.get("error_message")
        )
        try:
            update_react_session_after_turn(
                session_state,
                react_state,
                history_steps,
                err_msg,
                skills_dir=skills_dir,
                status=outcome["status"],
                termination_reason=outcome["termination_reason"],
                error_message=outcome.get("error_message"),
                run_summary=outcome,
            )
            save_react_session_state(session_state)
        except Exception:
            logger.debug("Failed to save failed ReAct session state", exc_info=True)
        error_payload = json.dumps(
            {
                "version": 2,
                "type": "react-agent",
                **outcome,
                "turn_id": react_state.get("turn_id"),
                "task_id": react_state.get("task_id"),
                "round_index": storage_conv.chat_order,
                "plan_id": todo_plan_state.get("plan_id"),
                "plan_revision": todo_plan_state.get("revision", 0),
                "plan_sequence": todo_plan_state.get("sequence", 0),
                "final_content": err_msg,
                "steps": history_steps,
                "task_plan": list(_todo_list),
                "generated_images": react_state.get("generated_images", []),
                "session_state": session_state,
            },
            ensure_ascii=False,
        )
        storage_conv.add_view_message(error_payload)
        storage_conv.end_current_round()
        storage_conv.save_to_storage()
        yield _sse_event({"type": "run.failed", "run_id": run_id, **outcome})
        yield _sse_event({"type": "final", "content": err_msg, **outcome})
        yield _sse_event({"type": "done"})
        return

    direct_ask_data_reply = bool(
        reply.action_report
        and reply.action_report.terminate
        and reply.action_report.action == "ask_data_query"
    )
    ask_data_evidence = list(react_state.get("ask_data_evidence", {}).values())
    terminate_result_parsed = False
    if direct_ask_data_reply:
        final_content = ""
    elif reply.action_report and reply.action_report.terminate:
        raw_content = reply.action_report.content or ""
        # The terminate ActionOutput.content is the full raw LLM text, e.g.:
        # "Thought: ...\nAction: terminate\nAction Input: {"result": "..."}"
        # Extract the "result" value cleanly (including fallback when Markdown quotes break JSON).
        final_content, terminate_result_parsed = _extract_terminate_result(
            raw_content, parser
        )
    elif reply.action_report:
        # Loop ended without terminate (max retries or timeout).
        # reply.content is raw LLM output containing ReAct prefixes.
        # Try to extract a clean summary from the last step's thought.
        raw = reply.content or reply.action_report.content or ""
        final_content = raw
        try:
            steps = parser.parse(raw)
            if steps:
                last_step = steps[-1]
                # Prefer observation (execution result) > thought
                if last_step.observations:
                    final_content = last_step.observations
                elif last_step.thoughts:
                    final_content = last_step.thoughts
        except Exception:
            pass
        # Fallback: strip remaining ReAct prefixes via regex
        final_content = re.sub(
            r"^(Thought|Action|Action Input|Observation|Phase):\s*",
            "",
            final_content,
            flags=re.MULTILINE,
        ).strip()
        if not final_content:
            final_content = "任务执行已达到最大步数限制，请查看上方各步骤的执行结果。"
    else:
        final_content = reply.content or ""

    outcome = _compute_react_run_outcome(
        reply=reply,
        history_steps=history_steps,
        todo_list=list(_todo_list),
        max_steps=react_max_steps,
    )
    final_content = _final_content_for_outcome(final_content, outcome)

    if outcome["status"] == REACT_STATUS_COMPLETED and _has_open_task_plan(_todo_list):
        try:
            if final_llm_client is None:
                final_llm_client = DefaultLLMClient(
                    CFG.SYSTEM_APP.get_component(
                        ComponentType.WORKER_MANAGER_FACTORY, WorkerManagerFactory
                    ).create(),
                    auto_convert_message=True,
                )
            model_name = await _resolve_llm_model_name(final_llm_client, dialogue.model_name)
            evidence = []
            for history_step in history_steps:
                if history_step.get("action") in {"todowrite", "final_response"}:
                    continue
                evidence.append({
                    "action": history_step.get("action"),
                    "status": history_step.get("status"),
                    "input": str(history_step.get("action_input") or "")[:4000],
                    "outputs": [
                        {"type": output.get("output_type"), "content": str(output.get("content") or "")[:4000]}
                        for output in history_step.get("outputs", [])
                        if isinstance(output, dict) and output.get("output_type") not in {"code", "image"}
                    ],
                })
            request = ModelRequest.build_request(
                model_name,
                messages=[ModelMessage(
                    role=ModelMessageRoleType.HUMAN,
                    content=(
                        "Review the task plan against the execution evidence. Return only a JSON "
                        "array of IDs of open tasks that the evidence shows were actually completed. "
                        "Do not infer completion from the final answer alone, a tool call alone, "
                        "or a successful overall run. Leave uncertain, failed, and cancelled tasks out.\n"
                        + json.dumps({"plan": _todo_list, "evidence": evidence}, ensure_ascii=False)
                    ),
                )],
                temperature=0,
            )
            response = await final_llm_client.generate(request)
            if not response.success or not response.has_text:
                raise RuntimeError("Task plan review returned no result")
            review = response.text.strip()
            if review.startswith("```"):
                review = re.sub(r"^```(?:json)?\s*|\s*```$", "", review, flags=re.IGNORECASE)
            completed_ids = json.loads(review)
            if not isinstance(completed_ids, list) or not all(isinstance(item, str) for item in completed_ids):
                raise ValueError("Invalid task plan review")
            changed = False
            for item in _todo_list:
                if item.get("status") in {"pending", "in_progress"} and item.get("id") in completed_ids:
                    item["status"] = "completed"
                    changed = True
            if changed:
                if not any(item.get("status") == "in_progress" for item in _todo_list):
                    next_item = next(
                        (item for item in _todo_list if item.get("status") == "pending"),
                        None,
                    )
                    if next_item:
                        next_item["status"] = "in_progress"
                todo_plan_state["sequence"] = int(todo_plan_state.get("sequence") or 0) + 1
                yield _sse_event({
                    "type": "plan.update",
                    "tasks": list(_todo_list),
                    "plan_id": todo_plan_state.get("plan_id"),
                    "revision": todo_plan_state.get("revision", 0),
                    "sequence": todo_plan_state["sequence"],
                })
        except Exception:
            logger.warning("Failed to reconcile task plan from execution evidence", exc_info=True)

    last_execution_step = _last_execution_step(history_steps)
    for placeholder_round in list(round_placeholder_only):
        round_placeholder_only.discard(placeholder_round)
        placeholder_id = round_step_map.pop(placeholder_round, None)
        if placeholder_id:
            yield step_done(placeholder_id)

    if (
        outcome["status"] == REACT_STATUS_COMPLETED
        and react_state.get("brief_dashboard_delivery")
        and final_content.strip()
        and last_execution_step is not None
        and last_execution_step.get("action") == "html_interpreter"
        and last_execution_step.get("status") == "done"
    ):
        # The verified HTML is the deliverable. Stream the agent's handoff as written.
        yield _sse_event({"type": "final.chunk", "content": final_content})
    elif _should_stream_react_result_directly(
        completed=outcome.get("status") == REACT_STATUS_COMPLETED,
        terminated=bool(reply.action_report and reply.action_report.terminate),
        result_parsed=terminate_result_parsed,
        final_content=final_content,
        ask_data_evidence=ask_data_evidence,
    ):
        # No AskData evidence to merge this turn: the terminate result is final.
        logger.info(
            "ReAct final answer streamed directly without finalization pass run_id=%s chars=%d",
            run_id,
            len(final_content),
        )
        yield _sse_event({"type": "final.chunk", "content": final_content})
    elif (
        outcome.get("status") == REACT_STATUS_COMPLETED
        and reply.action_report
        and reply.action_report.terminate
    ):
        has_raw_react_wrapper = (
            not terminate_result_parsed
            and bool(re.search(r"(?:^|\n)\s*Action\s*:\s*terminate\b", final_content or ""))
        )
        answer_draft = (
            None
            if (direct_ask_data_reply or (ask_data_evidence and has_raw_react_wrapper))
            else final_content
        )
        for placeholder_round in list(round_placeholder_only):
            round_placeholder_only.discard(placeholder_round)
            placeholder_id = round_step_map.pop(placeholder_round, None)
            if placeholder_id:
                yield step_done(placeholder_id)
        final_step_id, final_step_event = build_step(
            "最终回复",
            "正在结合数据与口径整理回答",
            phase="生成最终回复",
            action="final_response",
        )
        final_step_started = monotonic()
        if ask_data_evidence and ask_data_finished_at is not None:
            logger.info(
                "AskData final response started run_id=%s direct=%s query_to_final_ms=%d",
                run_id,
                direct_ask_data_reply,
                int((final_step_started - ask_data_finished_at) * 1000),
            )
        yield final_step_event

        final_thought_parts: List[str] = []
        final_answer_parts: List[str] = []
        previous_thought = ""
        previous_text = ""
        final_step_status = "done"
        try:
            if final_llm_client is None:
                final_llm_client = DefaultLLMClient(
                    CFG.SYSTEM_APP.get_component(
                        ComponentType.WORKER_MANAGER_FACTORY, WorkerManagerFactory
                    ).create(),
                    auto_convert_message=True,
                )
            model_name = await _resolve_llm_model_name(
                final_llm_client, dialogue.model_name
            )
            if not model_name:
                raise RuntimeError("No models available for final answer generation")
            has_code_analysis = any(
                history_step.get("action") in {"code_interpreter", "execute_analysis"}
                and history_step.get("status") in {"done", "completed"}
                for history_step in history_steps
            )
            fallback_computed_stats = (
                compute_deterministic_ask_data_summary(ask_data_evidence)
                if ask_data_evidence
                and not has_code_analysis
                and any(
                    evidence_needs_code_analysis(item)
                    for item in ask_data_evidence
                )
                else None
            )
            if fallback_computed_stats:
                logger.info(
                    "AskData anti-laziness fallback stats computed run_id=%s scenes=%d",
                    run_id,
                    len(fallback_computed_stats),
                )

            final_answer = ""
            last_finish_reason = None
            last_usage = None
            used_effort = "medium"
            for attempt_effort in ("medium", "low"):
                used_effort = attempt_effort
                if attempt_effort != "medium":
                    logger.warning(
                        "ReAct final answer returned no text at reasoning_effort=medium "
                        "finish_reason=%s usage=%s; retrying with reasoning_effort=%s model=%s run_id=%s",
                        last_finish_reason,
                        last_usage,
                        attempt_effort,
                        model_name,
                        run_id,
                    )
                    previous_thought = ""
                    previous_text = ""
                    last_finish_reason = None
                    last_usage = None
                    if final_thought_parts:
                        sep = "\n\n---\n\n"
                        final_thought_parts.append(sep)
                        yield _sse_event(
                            {
                                "type": "step.thought",
                                "id": final_step_id,
                                "content": sep,
                            }
                        )
                final_request = build_react_final_answer_request(
                    model=model_name,
                    user_request=user_input,
                    answer_draft=answer_draft,
                    history_steps=history_steps,
                    ask_data_evidence=ask_data_evidence,
                    fallback_computed_stats=fallback_computed_stats,
                    temperature=dialogue.temperature or 0.2,
                    reasoning_effort=attempt_effort,
                )
                async for output in final_llm_client.generate_stream(final_request):
                    if not output.success:
                        raise RuntimeError(output.error_message)
                    if getattr(output, "finish_reason", None):
                        last_finish_reason = output.finish_reason
                    if getattr(output, "usage", None):
                        last_usage = output.usage
                    if output.has_thinking:
                        current_thought = output.thinking_text or ""
                        thought_delta = (
                            current_thought[len(previous_thought) :]
                            if current_thought.startswith(previous_thought)
                            else current_thought
                        )
                        previous_thought = current_thought
                        if thought_delta:
                            final_thought_parts.append(thought_delta)
                            yield _sse_event(
                                {
                                    "type": "step.thought",
                                    "id": final_step_id,
                                    "content": thought_delta,
                                }
                            )
                    if output.has_text:
                        current_text = output.text or ""
                        text_delta = (
                            current_text[len(previous_text) :]
                            if current_text.startswith(previous_text)
                            else current_text
                        )
                        previous_text = current_text
                        if text_delta:
                            if ask_data_evidence and not final_answer_parts:
                                logger.info(
                                    "AskData final response first text run_id=%s effort=%s final_to_text_ms=%d",
                                    run_id,
                                    attempt_effort,
                                    int((monotonic() - final_step_started) * 1000),
                                )
                            final_answer_parts.append(text_delta)
                            yield _sse_event(
                                {"type": "final.chunk", "content": text_delta}
                            )
                final_answer = "".join(final_answer_parts).strip()
                if final_answer:
                    break
            if not final_answer:
                raise RuntimeError(
                    f"Final answer model returned no text (finish_reason={last_finish_reason}, usage={last_usage})"
                )
            logger.info(
                "ReAct final answer completed model=%s run_id=%s effort=%s finish_reason=%s elapsed_ms=%d usage=%s",
                model_name,
                run_id,
                used_effort,
                last_finish_reason,
                int((monotonic() - final_step_started) * 1000),
                last_usage,
            )
            final_content = final_answer
        except Exception as exc:
            final_step_status = "failed"
            logger.warning(
                "ReAct final answer generation failed model=%s error_type=%s",
                dialogue.model_name,
                type(exc).__name__,
                exc_info=True,
            )
            final_content = (
                render_ask_data_fallback(ask_data_evidence)
                if (direct_ask_data_reply or not (answer_draft or "").strip())
                and ask_data_evidence
                else answer_draft
            )

        final_duration_ms = max(0, int((monotonic() - final_step_started) * 1000))
        yield step_done(final_step_id, final_step_status, duration_ms=final_duration_ms)
        history_steps.append(
            {
                "id": final_step_id,
                "title": "最终回复",
                "detail": "已生成最终回答" if final_step_status == "done" else "最终回复失败",
                "kind": "final_response",
                "thought": "".join(final_thought_parts) or None,
                "action": "final_response",
                "action_input": None,
                "duration_ms": final_duration_ms,
                "outputs": [
                    {"output_type": "text", "content": final_content}
                ],
                "status": final_step_status,
            }
        )

    persist_task_checkpoint(
        outcome["status"], final_content, outcome.get("error_message")
    )

    try:
        update_react_session_after_turn(
            session_state,
            react_state,
            history_steps,
            final_content,
            skills_dir=skills_dir,
            status=outcome["status"],
            termination_reason=outcome["termination_reason"],
            error_message=outcome.get("error_message"),
            run_summary=outcome,
        )
        save_react_session_state(session_state)
    except Exception:
        logger.debug("Failed to save completed ReAct session state", exc_info=True)

    if react_state.get("ask_data_pending_query_id"):
        REACT_ASK_DATA_PENDING[conv_id] = {
            "query_id": str(react_state["ask_data_pending_query_id"]),
            "user_id": dialogue.user_name or "anonymous",
        }
    elif (
        pending_ask_data
        and is_continuation
        and isinstance(session_state.get("active_task"), dict)
    ):
        REACT_ASK_DATA_PENDING[conv_id] = pending_ask_data
    else:
        REACT_ASK_DATA_PENDING.pop(conv_id, None)

    # Persist AI reply with structured history payload
    history_payload = json.dumps(
        {
            "version": 2,
            "type": "react-agent",
            **outcome,
            "turn_id": react_state.get("turn_id"),
            "task_id": react_state.get("task_id"),
            "round_index": storage_conv.chat_order,
            "plan_id": todo_plan_state.get("plan_id"),
            "plan_revision": todo_plan_state.get("revision", 0),
            "plan_sequence": todo_plan_state.get("sequence", 0),
            "final_content": final_content,
            "steps": history_steps,
            "task_plan": list(_todo_list),
            "generated_images": react_state.get("generated_images", []),
            "session_state": session_state,
        },
        ensure_ascii=False,
    )
    storage_conv.add_view_message(history_payload)
    storage_conv.end_current_round()
    storage_conv.save_to_storage()
    yield _sse_event({"type": f"run.{outcome['status']}", "run_id": run_id, **outcome})
    yield _sse_event({"type": "final", "content": final_content, **outcome})
    yield _sse_event({"type": "done"})


# ---------------------------------------------------------------------------
# Share link APIs
# ---------------------------------------------------------------------------


class ShareCreateRequest(_BaseModel):
    """Request body for creating a share link."""

    conv_uid: str


class ShareCreateResponse(_BaseModel):
    """Response body for share link creation."""

    token: str
    conv_uid: str
    share_url: str


class ShareConvResponse(_BaseModel):
    """Public payload returned when viewing a shared conversation."""

    conv_uid: str
    token: str
    messages: list  # list[{role, context, order}]


def _get_share_dao():
    """Lazily instantiate the ShareLinkDao (avoids import-time side-effects)."""
    from dbgpt_app.share.models import ShareLinkDao

    return ShareLinkDao()


def _get_conversation_service():
    """Return the ConversationServe Service component."""
    from dbgpt_serve.conversation.config import SERVE_SERVICE_COMPONENT_NAME
    from dbgpt_serve.conversation.service.service import Service

    return CFG.SYSTEM_APP.get_component(SERVE_SERVICE_COMPONENT_NAME, Service)


@router.post("/v1/chat/share", response_model=Result)
async def create_share_link(
    body: ShareCreateRequest = Body(),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Create (or return existing) share link for a conversation.

    The returned ``share_url`` is a relative path that the client should
    prepend with the current host to form an absolute URL.
    """
    dao = _get_share_dao()
    created_by = user_token.user_id if user_token else None
    entity = dao.create_share(conv_uid=body.conv_uid, created_by=created_by)
    if entity is None:
        return Result.failed(msg="Failed to create share link")
    return Result.succ(
        ShareCreateResponse(
            token=entity.token,
            conv_uid=entity.conv_uid,
            share_url=f"/share/{entity.token}",
        )
    )


@router.get("/v1/chat/share/{token}", response_model=Result)
async def get_share_conversation(token: str):
    """Public endpoint — no authentication required.

    Returns the full conversation history for the given share token so that the
    replay page can reconstruct and animate the session.
    """
    dao = _get_share_dao()
    link = dao.get_by_token(token)
    if link is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Share link not found")

    service = _get_conversation_service()
    from dbgpt_serve.conversation.api.schemas import ServeRequest

    history = service.get_history_messages(ServeRequest(conv_uid=link.conv_uid))

    messages = [
        {"role": m.role, "context": m.context, "order": m.order}
        for m in (history or [])
    ]
    return Result.succ(
        ShareConvResponse(
            conv_uid=link.conv_uid,
            token=token,
            messages=messages,
        )
    )


@router.delete("/v1/chat/share/{token}", response_model=Result)
async def delete_share_link(
    token: str,
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Revoke a share link.  Only the owner (or any authenticated user) may delete."""
    dao = _get_share_dao()
    deleted = dao.delete_by_token(token)
    if not deleted:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Share link not found")
    return Result.succ({"deleted": True, "token": token})


@router.get("/v1/agent/files/download")
async def download_agent_file(
    file_path: str = Query(..., description="Absolute path to the file to download"),
):
    """Download a file created by agent tools (shell_interpreter, code_interpreter).

    Only files under allowed directories (/tmp, PILOT_PATH/tmp/) can be downloaded.
    This prevents arbitrary file access on the server.
    """
    from fastapi import HTTPException
    from fastapi.responses import FileResponse

    from dbgpt.configs.model_config import PILOT_PATH, ROOT_PATH

    # If path is not absolute, resolve relative to ROOT_PATH (sandbox working dir)
    if not os.path.isabs(file_path):
        file_path = os.path.join(ROOT_PATH, file_path)

    # Resolve to absolute path and prevent path traversal
    try:
        resolved = os.path.realpath(file_path)
    except (ValueError, OSError):
        raise HTTPException(status_code=400, detail="Invalid file path")

    # Allowed base directories for agent-created files
    allowed_dirs = [
        os.path.realpath("/tmp"),
        os.path.realpath(os.path.join(PILOT_PATH, "tmp")),
        os.path.realpath(ROOT_PATH),
    ]

    if not any(resolved.startswith(d + os.sep) or resolved == d for d in allowed_dirs):
        raise HTTPException(
            status_code=403,
            detail="Access denied: file is not in an allowed directory",
        )

    if not os.path.isfile(resolved):
        raise HTTPException(status_code=404, detail="File not found")

    filename = os.path.basename(resolved)
    return FileResponse(
        path=resolved,
        filename=filename,
        media_type="application/octet-stream",
    )


def _read_csv_preview_page(
    resolved_path: str, *, page: int = 1, page_size: int = 50
) -> Dict[str, Any]:
    """Stream-read a single page of a CSV file with constant memory overhead."""
    page = max(1, int(page))
    page_size = max(1, min(200, int(page_size)))
    offset = (page - 1) * page_size
    size_bytes = os.path.getsize(resolved_path)

    last_err: Optional[Exception] = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            columns: List[str] = []
            rows: List[Dict[str, str]] = []
            total_rows = 0
            with open(resolved_path, "r", encoding=encoding, newline="") as handle:
                reader = csv.reader(handle)
                header = next(reader, None)
                if header is None:
                    return {
                        "file_name": os.path.basename(resolved_path),
                        "columns": [],
                        "rows": [],
                        "page": page,
                        "page_size": page_size,
                        "total_rows": 0,
                        "size_bytes": size_bytes,
                    }
                columns = [str(col) for col in header]
                for row_idx, values in enumerate(reader):
                    total_rows += 1
                    if offset <= row_idx < offset + page_size:
                        rows.append(
                            {
                                col: (values[i] if i < len(values) else "")
                                for i, col in enumerate(columns)
                            }
                        )
            return {
                "file_name": os.path.basename(resolved_path),
                "columns": columns,
                "rows": rows,
                "page": page,
                "page_size": page_size,
                "total_rows": total_rows,
                "size_bytes": size_bytes,
            }
        except UnicodeDecodeError as exc:
            last_err = exc
            continue
    raise ValueError(f"Unsupported CSV encoding: {last_err}")


@router.get("/v1/agent/files/preview")
async def preview_agent_csv_file(
    request: Request,
    file_path: str = Query(..., description="Path to the CSV file to preview"),
    page: int = Query(1, ge=1, description="1-based page number"),
    page_size: int = Query(50, ge=1, le=200, description="Rows per page"),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Return a paginated slice of a session CSV dataset without loading the whole file into the browser."""
    from fastapi import HTTPException

    from dbgpt.configs.model_config import PILOT_PATH, ROOT_PATH
    from dbgpt_app.scene.ask_data.security import principal_from_user

    authenticated_user = getattr(request.state, "user", None)
    if authenticated_user is None and (
        getattr(request.app.state, "auth_required", False)
        or getattr(request.app.state, "ask_data_principal_resolver", None) is not None
    ):
        raise HTTPException(status_code=401, detail="Authentication required")

    raw_path = str(file_path or "").strip()
    if not raw_path:
        raise HTTPException(status_code=400, detail="file_path is required")
    if not os.path.isabs(raw_path):
        raw_path = os.path.join(ROOT_PATH, raw_path)

    try:
        resolved = os.path.realpath(raw_path)
    except (ValueError, OSError):
        raise HTTPException(status_code=400, detail="Invalid file path")

    tmp_root = os.path.realpath(os.path.join(PILOT_PATH, "tmp"))
    if not resolved.startswith(tmp_root + os.sep):
        raise HTTPException(
            status_code=403,
            detail="Access denied: preview is restricted to session dataset files",
        )
    if not resolved.lower().endswith(".csv"):
        raise HTTPException(
            status_code=400,
            detail="Only CSV files are supported for table preview",
        )
    if not os.path.isfile(resolved):
        raise HTTPException(status_code=404, detail="File not found")

    if authenticated_user is not None:
        principal = principal_from_user(authenticated_user)
        if not principal.is_platform_admin:
            rel_parts = Path(resolved).relative_to(Path(tmp_root)).parts
            if len(rel_parts) >= 2:
                conv_uid = rel_parts[0]
                try:
                    conv_serve = ConversationServe.get_instance(CFG.SYSTEM_APP)
                    conv_obj = conv_serve.conv_storage.get_one({"conv_uid": conv_uid})
                    conv_owner = (
                        getattr(conv_obj, "user_name", None)
                        if conv_obj is not None
                        else None
                    )
                    if conv_owner and str(conv_owner) != str(principal.user_id):
                        raise HTTPException(status_code=403, detail="Access denied")
                except HTTPException:
                    raise
                except Exception:
                    pass

    try:
        return _read_csv_preview_page(resolved, page=page, page_size=page_size)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to preview CSV: {exc}")


@router.get("/v1/agent/skills/download")
async def download_skill_package(
    skill_name: str = Query(..., description="Skill folder name"),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Download a skill folder as a .zip archive."""
    from fastapi import HTTPException

    if not skill_name:
        raise HTTPException(status_code=400, detail="skill_name is required")

    skills_dir = Path(DEFAULT_SKILLS_DIR).expanduser().resolve()
    skill_path = (skills_dir / skill_name).resolve()

    # Security: ensure path is under skills_dir
    try:
        skill_path.relative_to(skills_dir)
    except ValueError:
        raise HTTPException(status_code=403, detail="Access denied")

    if not skill_path.is_dir():
        raise HTTPException(status_code=404, detail="Skill not found")

    # Build zip in memory
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(skill_path):
            for fname in files:
                abs_file = os.path.join(root, fname)
                arc_name = os.path.relpath(abs_file, skill_path)
                zf.write(abs_file, arcname=os.path.join(skill_name, arc_name))
    buf.seek(0)

    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{skill_name}.zip"',
        },
    )


@router.post("/v1/chat/react-agent")
async def chat_react_agent(
    request: Request,
    dialogue: ConversationVo = Body(),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    logger.info(
        "chat_react_agent:%s,%s,%s",
        dialogue.chat_mode,
        dialogue.select_param,
        dialogue.model_name,
    )
    if dialogue.ext_info and isinstance(dialogue.ext_info, dict):
        file_paths = dialogue.ext_info.get("file_paths")
        if isinstance(file_paths, list) and len(file_paths) > MAX_CHAT_UPLOAD_FILES:
            return Result.failed(msg="You can attach at most 5 files per message")
    from dbgpt_app.scene.ask_data.security import principal_from_user

    authenticated_user = getattr(request.state, "user", None)
    if authenticated_user is None and (
        getattr(request.app.state, "auth_required", False)
        or getattr(request.app.state, "ask_data_principal_resolver", None) is not None
    ):
        raise HTTPException(status_code=401, detail="Authentication required")
    ask_data_principal = (
        principal_from_user(authenticated_user) if authenticated_user else None
    )
    if ask_data_principal is not None:
        dialogue.user_name = ask_data_principal.user_id
    elif user_token:
        dialogue.user_name = user_token.user_id
    user_id = str(
        ask_data_principal.user_id
        if ask_data_principal is not None
        else getattr(user_token, "user_id", None) or dialogue.user_name or "default"
    )
    conv_uid = str(dialogue.conv_uid or uuid.uuid4().hex)
    dialogue.conv_uid = conv_uid
    ext_info = dialogue.ext_info if isinstance(dialogue.ext_info, dict) else {}
    requested_scene_ids = _parse_scene_ids(ext_info)
    if requested_scene_ids:
        from dbgpt_app.scene.ask_data.security import AskDataPrincipal

        effective_principal = ask_data_principal
        if effective_principal is None:
            role = getattr(user_token, "role", None)
            effective_principal = AskDataPrincipal(
                user_id=user_id,
                roles=frozenset({str(role)}) if role else frozenset(),
            )
        requested_scene_ids = _validate_requested_scene_ids(
            requested_scene_ids, effective_principal
        )
    run_id = str(ext_info.get("client_run_id") or ext_info.get("run_id") or uuid.uuid4().hex)
    dialogue.ext_info = {
        **ext_info,
        "client_run_id": run_id,
        **({"scene_ids": requested_scene_ids} if requested_scene_ids else {}),
    }
    conflict_run_id = _claim_react_run(run_id, user_id, conv_uid)
    if conflict_run_id:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "REACT_RUN_CONFLICT",
                "message": "该会话已有任务正在运行，请等待其完成或停止后再试。",
                "conv_uid": conv_uid,
                "run_id": conflict_run_id,
            },
        )
    headers = {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache, no-transform",
        "Connection": "keep-alive",
        "Transfer-Encoding": "chunked",
        "X-Accel-Buffering": "no",
    }
    try:
        return StreamingResponse(
            _react_agent_stream(dialogue, user_token, ask_data_principal),
            headers=headers,
            media_type="text/event-stream",
        )
    except Exception as e:
        _release_react_run(run_id)
        logger.exception("React Agent Exception!%s", dialogue, exc_info=e)

        async def error_text(err_msg):
            yield f"data:{err_msg}\n\n"

        return StreamingResponse(
            error_text(str(e)),
            headers=headers,
            media_type="text/plain",
        )


# ── Human-in-the-Loop Question API ──────────────────────────────────────────


def _question_owner_id(request: Request, user_token: UserRequest) -> str:
    """Resolve the same owner identity used when the ReAct question is created."""
    authenticated_user = getattr(request.state, "user", None)
    if authenticated_user is not None:
        from dbgpt_app.scene.ask_data.security import principal_from_user

        return principal_from_user(authenticated_user).user_id
    if getattr(request.app.state, "auth_required", False) or getattr(
        request.app.state, "ask_data_principal_resolver", None
    ) is not None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return str(getattr(user_token, "user_id", None) or "default")


class _ReactAgentCancelBody(_BaseModel):
    conv_uid: Optional[str] = None
    run_id: Optional[str] = None


@router.post("/v1/chat/react-agent/cancel", response_model=Result)
async def chat_react_agent_cancel(
    request: Request,
    body: _ReactAgentCancelBody = Body(),
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """Cancel an active ReAct run and release pending HITL questions.

    The endpoint is intentionally idempotent: the frontend may call it after the
    stream has already closed or after a previous cancel request.
    """
    user_id = _question_owner_id(request, user_token)
    cancelled_run = False
    if body.run_id:
        run_state = REACT_AGENT_RUNS.get(body.run_id)
        if run_state and run_state.get("user_id") == user_id:
            cancel_event = run_state.get("cancel_event")
            if cancel_event is not None:
                cancel_event.set()
                cancelled_run = True
            attachment_service = run_state.get("attachment_service")
            if attachment_service is not None:
                attachment_service.cancel_active_parsers()
    elif body.conv_uid:
        for active_run_id, run_state in list(REACT_AGENT_RUNS.items()):
            if (
                run_state.get("conv_uid") != body.conv_uid
                or run_state.get("user_id") != user_id
            ):
                continue
            cancel_event = run_state.get("cancel_event")
            if cancel_event is not None:
                cancel_event.set()
                cancelled_run = True
            attachment_service = run_state.get("attachment_service")
            if attachment_service is not None:
                attachment_service.cancel_active_parsers()

    rejected_questions = 0
    if body.run_id:
        from dbgpt_app.openapi.api_v1.tools.question_manager import question_manager

        rejected_questions = question_manager.reject_by_run(
            body.run_id, user_id=user_id
        )
    elif body.conv_uid:
        from dbgpt_app.openapi.api_v1.tools.question_manager import question_manager

        rejected_questions = question_manager.reject_by_conv(
            body.conv_uid, user_id=user_id
        )

    return Result.succ(
        {
            "success": True,
            "run_id": body.run_id,
            "conv_uid": body.conv_uid,
            "cancelled_run": cancelled_run,
            "rejected_questions": rejected_questions,
        }
    )


class _QuestionReplyBody(_BaseModel):
    answers: List[List[str]]


@router.post("/v1/chat/question/{request_id}/reply", response_model=Result)
async def question_reply(
    request_id: str,
    body: _QuestionReplyBody,
    request: Request,
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """User submits answers to a pending question, unblocking the agent tool."""
    from dbgpt_app.openapi.api_v1.tools.question_manager import question_manager

    try:
        question_manager.reply(
            request_id,
            body.answers,
            user_id=_question_owner_id(request, user_token),
        )
        return Result.succ({"success": True, "request_id": request_id})
    except KeyError as e:
        logger.warning("Question reply rejected: request_id=%s", request_id)
        raise HTTPException(
            status_code=409,
            detail="该确认已过期或无法继续，请重新发起任务。",
        ) from e


@router.post("/v1/chat/question/{request_id}/reject", response_model=Result)
async def question_reject(
    request_id: str,
    request: Request,
    user_token: UserRequest = Depends(get_user_from_headers),
):
    """User dismisses a pending question, unblocking the agent tool with rejection."""
    from dbgpt_app.openapi.api_v1.tools.question_manager import question_manager

    try:
        question_manager.reject(
            request_id,
            user_id=_question_owner_id(request, user_token),
        )
        return Result.succ({"success": True, "request_id": request_id})
    except KeyError as e:
        logger.warning("Question rejection failed: request_id=%s", request_id)
        raise HTTPException(
            status_code=409,
            detail="该确认已过期或无法继续，请重新发起任务。",
        ) from e
