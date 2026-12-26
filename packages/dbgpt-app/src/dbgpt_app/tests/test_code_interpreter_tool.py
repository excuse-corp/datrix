import asyncio
import json

from dbgpt.agent import ActionOutput
from dbgpt_app.openapi.api_v1.tools.code_interpreter import (
    _truncate_interpreter_output,
    make_code_interpreter,
)


def test_code_interpreter_runtime_error_is_failed_action_output():
    tool = make_code_interpreter(
        {"conv_id": "test-code-interpreter-runtime-error-is-failed"}
    )

    result = asyncio.run(tool("raise RuntimeError('boom')"))

    assert isinstance(result, ActionOutput)
    assert result.is_exe_success is False
    assert result.error_type == "tool_error"
    assert "RuntimeError" in (result.error_message or "")
    assert json.loads(result.content)["chunks"][-1]["output_type"] == "text"


def test_interpreter_output_preserves_tail_summary():
    output = "HEAD\n" + ("x" * 9000) + "\nSUMMARY: total=42"

    truncated = _truncate_interpreter_output(output, max_length=200)

    assert len(truncated) <= 200
    assert truncated.startswith("HEAD")
    assert "SUMMARY: total=42" in truncated
    assert "Showing the beginning and end" in truncated


def test_code_interpreter_exposes_dataset_catalog(tmp_path):
    dataset = tmp_path / "awards.csv"
    dataset.write_text("award_id,amount\n1,10\n", encoding="utf-8")
    state = {
        "conv_id": "catalog-test",
        "ask_data_datasets": [
            {
                "dataset_id": "q1_1",
                "file_path": str(dataset),
                "scene_name": "科研获奖",
                "row_count": 1,
                "columns": [{"key": "award_id", "label": "获奖记录编号"}],
                "truncated": False,
                "is_aggregated": False,
                "data_caliber_summary": "每行代表一条获奖记录",
            }
        ],
    }
    result = asyncio.run(make_code_interpreter(state)("print(ASK_DATA_CATALOG)"))

    assert "科研获奖" in result
    assert "每行代表一条获奖记录" in result
