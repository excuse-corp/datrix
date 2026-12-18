from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from dbgpt.model.cluster.registry import ModelInstance
from dbgpt_app.openapi.api_v1.agentic_data_api import _resolve_llm_model_name
from dbgpt_app.openapi.api_v1.api_v1 import model_types


@pytest.mark.asyncio
async def test_model_types_returns_deterministic_order_with_default_first(
    monkeypatch, tmp_path
):
    from dbgpt_serve.model.api import endpoints

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(endpoints, "_configured_default_llm", lambda: None)

    controller = MagicMock()
    controller.get_all_instances = AsyncMock(
        return_value=[
            ModelInstance(model_name="Qwen3.8-flash-next-fp8@llm", host="127.0.0.1", port=7771, healthy=True),
            ModelInstance(model_name="Qwen3.8-27B-FP8@llm", host="127.0.0.1", port=7771, healthy=True),
            ModelInstance(model_name="bge-m3@text2vec", host="127.0.0.1", port=7771, healthy=True),
            ModelInstance(model_name="text2sql_proxyllm@llm", host="127.0.0.1", port=7771, healthy=True),
        ]
    )

    resp = await model_types(controller)
    assert resp.success is True
    assert resp.data == ["Qwen3.8-27B-FP8", "Qwen3.8-flash-next-fp8"]

    (tmp_path / "pilot" / "meta_data").mkdir(parents=True)
    (tmp_path / "pilot" / "meta_data" / "default_model.json").write_text(
        '{"model_name": "Qwen3.8-flash-next-fp8"}', encoding="utf-8"
    )

    resp_with_default = await model_types(controller)
    assert resp_with_default.success is True
    assert resp_with_default.data == ["Qwen3.8-flash-next-fp8", "Qwen3.8-27B-FP8"]


@pytest.mark.asyncio
async def test_resolve_llm_model_name_prefers_default_when_unspecified(
    monkeypatch, tmp_path
):
    from dbgpt_serve.model.api import endpoints

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(endpoints, "_configured_default_llm", lambda: None)
    (tmp_path / "pilot" / "meta_data").mkdir(parents=True)
    (tmp_path / "pilot" / "meta_data" / "default_model.json").write_text(
        '{"model_name": "Qwen3.8-flash-next-fp8"}', encoding="utf-8"
    )

    llm_client = MagicMock()
    llm_client.models = AsyncMock(
        return_value=[
            SimpleNamespace(model="Qwen3.8-27B-FP8"),
            SimpleNamespace(model="Qwen3.8-flash-next-fp8"),
        ]
    )

    assert await _resolve_llm_model_name(llm_client, None) == "Qwen3.8-flash-next-fp8"
    assert await _resolve_llm_model_name(llm_client, "Qwen3.8-27B-FP8") == "Qwen3.8-27B-FP8"
