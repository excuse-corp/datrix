import logging
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, AsyncIterator, Dict, List, Optional, Type, Union

from dbgpt.core import (
    DEFAULT_REASONING_EFFORT,
    MessageConverter,
    ModelMetadata,
    ModelOutput,
    ModelRequest,
    resolve_reasoning_effort,
)
from dbgpt.core.awel.flow import (
    TAGS_ORDER_HIGH,
    Parameter,
    ResourceCategory,
    auto_register_resource,
    register_resource,
)
from dbgpt.core.interface.parameter import LLMDeployModelParameters
from dbgpt.model.proxy.base import (
    AsyncGenerateStreamFunction,
    GenerateStreamFunction,
    ProxyLLMClient,
    register_proxy_model_adapter,
)
from dbgpt.model.proxy.llms.proxy_model import ProxyModel, parse_model_request
from dbgpt.model.utils.chatgpt_utils import OpenAIParameters
from dbgpt.util.i18n_utils import _

if TYPE_CHECKING:
    from httpx._types import ProxiesTypes, ProxyTypes
    from openai import AsyncAzureOpenAI, AsyncOpenAI

    ClientType = Union[AsyncAzureOpenAI, AsyncOpenAI]

logger = logging.getLogger(__name__)


_QWEN38_DISABLE_THINKING_EFFORTS = {"none", "off", "false", "disable", "disabled"}
_QWEN38_REASONING_EFFORTS = {"none", "low", "medium", "xhigh"}
_QWEN38_REASONING_EFFORT_ALIASES = {
    "none": "none",
    "off": "none",
    "disable": "none",
    "disabled": "none",
    "low": "low",
    "medium": "medium",
    "xhigh": "xhigh",
    "x-high": "xhigh",
    "x_high": "xhigh",
    "high": "xhigh",
    "max": "xhigh",
    "maximum": "xhigh",
    "deep": "xhigh",
}


def _is_qwen38_model(model: Optional[str]) -> bool:
    if not model:
        return False
    return "qwen3.8" in model.lower()


def _normalize_qwen38_reasoning_effort(value: Any) -> str:
    if value is None:
        return DEFAULT_REASONING_EFFORT

    if str(value).strip() == "":
        raise ValueError("Qwen3.8 reasoning_effort must not be empty")

    raw_effort = str(value).strip().lower()
    effort = _QWEN38_REASONING_EFFORT_ALIASES.get(raw_effort)
    if effort:
        return effort
    if raw_effort in _QWEN38_REASONING_EFFORTS:
        return raw_effort

    raise ValueError(
        f"Unsupported Qwen3.8 reasoning_effort {value!r}; "
        "supported values are none, low, medium, and xhigh"
    )


def _normalize_optional_bool(value: Any) -> Optional[bool]:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    return bool(value)


def _message_extra_value(obj: Any, key: str) -> Any:
    value = getattr(obj, key, None)
    if value:
        return value
    extra = getattr(obj, "model_extra", None)
    if isinstance(extra, dict):
        return extra.get(key)
    if isinstance(obj, dict):
        return obj.get(key)
    return None


def _message_reasoning_text(obj: Any) -> str:
    return str(
        _message_extra_value(obj, "reasoning_content")
        or _message_extra_value(obj, "reasoning")
        or ""
    )


@auto_register_resource(
    label=_("OpenAI Compatible Proxy LLM"),
    category=ResourceCategory.LLM_CLIENT,
    tags={"order": TAGS_ORDER_HIGH},
    description=_("OpenAI Compatible Proxy LLM"),
    documentation_url="https://platform.openai.com/docs/api-reference/chat",
    show_in_ui=False,
)
@dataclass
class OpenAICompatibleDeployModelParameters(LLMDeployModelParameters):
    """OpenAI compatible deploy model parameters."""

    provider: str = "proxy/openai"

    api_base: Optional[str] = field(
        default="${env:OPENAI_API_BASE:-https://api.openai.com/v1}",
        metadata={
            "help": _("The base url of the OpenAI API."),
        },
    )

    api_key: Optional[str] = field(
        default="${env:OPENAI_API_KEY}",
        metadata={
            "help": _("The API key of the OpenAI API."),
            "tags": "privacy",
        },
    )
    api_type: Optional[str] = field(
        default=None,
        metadata={
            "help": _("The type of the OpenAI API, if you use Azure, it can be: azure")
        },
    )
    api_version: Optional[str] = field(
        default=None,
        metadata={
            "help": _("The version of the OpenAI API."),
        },
    )
    context_length: Optional[int] = field(
        default=None,
        metadata={
            "help": _(
                "The context length of the OpenAI API. If None, it is determined by the"
                " model."
            )
        },
    )

    http_proxy: Optional[str] = field(
        default=None,
        metadata={"help": _("The http or https proxy to use openai")},
    )

    concurrency: Optional[int] = field(
        default=100, metadata={"help": _("Model concurrency limit")}
    )

    thinking_enabled: Optional[bool] = field(
        default=None,
        metadata={
            "help": _(
                "Whether to enable thinking mode for OpenAI-compatible models that "
                "support it. For Qwen3.8, this is sent as enable_thinking."
            ),
        },
    )
    reasoning_effort: Optional[str] = field(
        default=None,
        metadata={
            "help": _(
                "Reasoning effort for OpenAI-compatible models that support it. "
                "Qwen3.8 supports low, medium, and xhigh, defaulting to xhigh."
            ),
        },
    )
    thinking_budget: Optional[int] = field(
        default=None,
        metadata={
            "help": _(
                "Thinking token budget for compatible providers. Do not set this "
                "together with reasoning_effort for Qwen3.8 models."
            ),
        },
    )


async def chatgpt_generate_stream(
    model: ProxyModel, tokenizer, params, device, context_len=2048
):
    client: OpenAILLMClient = model.proxy_llm_client
    request = parse_model_request(params, client.default_model, stream=True)
    async for r in client.generate_stream(request):
        yield r


async def chatgpt_generate(
    model: ProxyModel, tokenizer, params, device, context_len=2048
) -> ModelOutput:
    """Generate a complete response without opening a provider stream."""
    client: OpenAILLMClient = model.proxy_llm_client
    request = parse_model_request(params, client.default_model, stream=False)
    return await client.generate(request)


@register_resource(
    label=_("OpenAI LLM Client"),
    name="openai_llm_client",
    category=ResourceCategory.LLM_CLIENT,
    parameters=[
        Parameter.build_from(
            label=_("OpenAI API Key"),
            name="api_key",
            type=str,
            optional=True,
            default=None,
            description=_(
                "OpenAI API Key, not required if you have set OPENAI_API_KEY "
                "environment variable."
            ),
        ),
        Parameter.build_from(
            label=_("OpenAI API Base"),
            name="api_base",
            type=str,
            optional=True,
            default=None,
            description=_(
                "OpenAI API Base, not required if you have set OPENAI_API_BASE "
                "environment variable."
            ),
        ),
    ],
    documentation_url="https://github.com/openai/openai-python",
)
class OpenAILLMClient(ProxyLLMClient):
    def __init__(
        self,
        api_key: Optional[str] = None,
        api_base: Optional[str] = None,
        api_type: Optional[str] = None,
        api_version: Optional[str] = None,
        model: Optional[str] = None,
        proxies: Optional["ProxiesTypes"] = None,
        proxy: Optional["ProxyTypes"] = None,
        timeout: Optional[int] = 240,
        model_alias: Optional[str] = "gpt-4o-mini",
        context_length: Optional[int] = 8192,
        openai_client: Optional["ClientType"] = None,
        openai_kwargs: Optional[Dict[str, Any]] = None,
        thinking_enabled: Optional[bool] = None,
        reasoning_effort: Optional[str] = None,
        thinking_budget: Optional[int] = None,
        **kwargs,
    ):
        try:
            import openai  # noqa: F401
        except ImportError as exc:
            raise ValueError(
                "Could not import python package: openai "
                "Please install openai by command `pip install openai"
            ) from exc

        self._init_params = OpenAIParameters(
            api_type=self._resolve_env_vars(api_type),
            api_base=self._resolve_env_vars(api_base),
            api_key=self._resolve_env_vars(api_key),
            api_version=self._resolve_env_vars(api_version),
            proxies=proxies,
            proxy=proxy,
            full_url=kwargs.get("full_url"),
        )

        self._model = model
        self._proxies = proxies
        self._timeout = timeout
        self._model_alias = model_alias
        self._context_length = context_length
        self._api_type = api_type
        self._client = openai_client
        self._openai_kwargs = openai_kwargs or {}
        self._openai_compatible_thinking_enabled = thinking_enabled
        self._openai_compatible_reasoning_effort = reasoning_effort
        self._openai_compatible_thinking_budget = thinking_budget
        super().__init__(model_names=[model_alias], context_length=context_length)

        # Prepare openai client and cache default headers
        # It will block the main thread in some cases
        _ = self.client.default_headers

    @classmethod
    def param_class(cls) -> Type[OpenAICompatibleDeployModelParameters]:
        """Get model parameters class.

        This method will be called by the factory method to get the model parameters
        class.

        Returns:
            Type[OpenAICompatibleDeployModelParameters]: model parameters class

        """
        return OpenAICompatibleDeployModelParameters

    @classmethod
    def new_client(
        cls,
        model_params: OpenAICompatibleDeployModelParameters,
        default_executor: Optional[Executor] = None,
    ) -> "OpenAILLMClient":
        """Create a new client with the model parameters."""
        return cls(
            api_key=model_params.api_key,
            api_base=model_params.api_base,
            api_type=model_params.api_type,
            api_version=model_params.api_version,
            model=model_params.real_provider_model_name,
            proxy=model_params.http_proxy,
            model_alias=model_params.real_provider_model_name,
            context_length=max(model_params.context_length or 8192, 8192),
            thinking_enabled=getattr(model_params, "thinking_enabled", None),
            reasoning_effort=getattr(model_params, "reasoning_effort", None),
            thinking_budget=getattr(model_params, "thinking_budget", None),
            # full_url=model_params.proxy_server_url,
        )

    @classmethod
    def generate_stream_function(
        cls,
    ) -> Optional[Union[GenerateStreamFunction, AsyncGenerateStreamFunction]]:
        """Get generate stream function.

        Returns:
            Optional[Union[GenerateStreamFunction, AsyncGenerateStreamFunction]]:
                generate stream function
        """
        return chatgpt_generate_stream

    @classmethod
    def generate_function(cls):
        """Use a single completion for requests that do not need streaming."""
        return chatgpt_generate

    @property
    def client(self) -> "ClientType":
        if self._client is None:
            from dbgpt.model.utils.chatgpt_utils import _build_openai_client

            self._api_type, self._client = _build_openai_client(
                init_params=self._init_params
            )
        return self._client

    @property
    def default_model(self) -> str:
        model = self._model
        if not model:
            model = "gpt-35-turbo" if self._api_type == "azure" else "gpt-4o-mini"
        return model

    def _build_request(
        self, request: ModelRequest, stream: Optional[bool] = False
    ) -> Dict[str, Any]:
        payload = {"stream": stream}
        model = request.model or self.default_model
        payload["model"] = model
        # Apply openai kwargs
        for k, v in self._openai_kwargs.items():
            payload[k] = v
        if request.temperature:
            payload["temperature"] = request.temperature
        if request.max_new_tokens:
            payload["max_tokens"] = request.max_new_tokens
        if request.stop:
            payload["stop"] = request.stop
        if request.top_p:
            payload["top_p"] = request.top_p
        if request.reasoning_effort is not None:
            payload["reasoning_effort"] = request.reasoning_effort
        request_extra = request.context.extra if request.context else None
        if isinstance(request_extra, dict):
            for key in ("enable_thinking", "reasoning_effort", "thinking_budget"):
                if key in request_extra and not (
                    key == "reasoning_effort"
                    and request.reasoning_effort is not None
                ):
                    payload[key] = request_extra[key]
        self._apply_qwen38_thinking_config(payload)
        return payload

    def _apply_qwen38_thinking_config(self, payload: Dict[str, Any]) -> None:
        """Normalize Qwen3.8 thinking parameters for OpenAI-compatible APIs."""
        model = payload.get("model") or self.default_model
        if not _is_qwen38_model(model):
            if (
                "reasoning_effort" not in payload
                and self._openai_compatible_reasoning_effort is not None
            ):
                payload["reasoning_effort"] = (
                    self._openai_compatible_reasoning_effort
                )
            return

        raw_extra_body = payload.get("extra_body")
        if raw_extra_body is None:
            extra_body: Dict[str, Any] = {}
        elif isinstance(raw_extra_body, dict):
            extra_body = dict(raw_extra_body)
        else:
            logger.warning("Ignoring non-dict extra_body for Qwen3.8 model %s", model)
            extra_body = {}

        for key in ("enable_thinking", "reasoning_effort", "thinking_budget"):
            if key in payload and (
                key == "reasoning_effort" or key not in extra_body
            ):
                extra_body[key] = payload[key]
            payload.pop(key, None)

        raw_effort_value = extra_body.get("reasoning_effort")
        effort_disables_thinking = (
            raw_effort_value is not None
            and str(raw_effort_value).strip().lower()
            in _QWEN38_DISABLE_THINKING_EFFORTS
        )
        configured_thinking = self._openai_compatible_thinking_enabled
        if "enable_thinking" in extra_body:
            enable_thinking = _normalize_optional_bool(extra_body.get("enable_thinking"))
        elif effort_disables_thinking:
            enable_thinking = False
        else:
            enable_thinking = _normalize_optional_bool(configured_thinking)
        if enable_thinking is False:
            extra_body["enable_thinking"] = False
            raw_ctk = extra_body.get("chat_template_kwargs")
            ctk = dict(raw_ctk) if isinstance(raw_ctk, dict) else {}
            ctk["enable_thinking"] = False
            extra_body["chat_template_kwargs"] = ctk
            extra_body.pop("reasoning_effort", None)
            extra_body.pop("thinking_budget", None)
            payload["extra_body"] = extra_body
            return

        extra_body["enable_thinking"] = True
        configured_effort = self._openai_compatible_reasoning_effort
        configured_budget = self._openai_compatible_thinking_budget

        if "thinking_budget" not in extra_body and configured_budget is not None:
            extra_body["thinking_budget"] = configured_budget
        if "reasoning_effort" not in extra_body and (
            configured_effort is not None or "thinking_budget" not in extra_body
        ):
            extra_body["reasoning_effort"] = resolve_reasoning_effort(
                requested=None,
                configured=configured_effort,
            )

        if "reasoning_effort" in extra_body:
            extra_body["reasoning_effort"] = _normalize_qwen38_reasoning_effort(
                extra_body["reasoning_effort"]
            )
            if "thinking_budget" in extra_body:
                logger.warning(
                    "Qwen3.8 does not support reasoning_effort and thinking_budget "
                    "together; dropping thinking_budget for model %s",
                    model,
                )
                extra_body.pop("thinking_budget", None)
        payload["extra_body"] = extra_body

    async def generate(
        self,
        request: ModelRequest,
        message_converter: Optional[MessageConverter] = None,
    ) -> ModelOutput:
        request = self.local_covert_message(request, message_converter)
        messages = request.to_common_messages()
        payload = self._build_request(request)
        logger.info(
            f"Send request to openai, payload: {payload}\n\n messages:\n{messages}"
        )
        try:
            return await self.generate_v1(messages, payload)
        except Exception as e:
            return ModelOutput(
                text=f"**LLMServer Generate Error, Please CheckErrorInfo.**: {e}",
                error_code=1,
            )

    async def generate_stream(
        self,
        request: ModelRequest,
        message_converter: Optional[MessageConverter] = None,
    ) -> AsyncIterator[ModelOutput]:
        request = self.local_covert_message(request, message_converter)
        messages = request.to_common_messages()
        payload = self._build_request(request, stream=True)
        logger.info(
            f"Send request to openai, payload: {payload}\n\n messages:\n{messages}"
        )
        async for r in self.generate_stream_v1(messages, payload):
            yield r

    async def generate_v1(
        self, messages: List[Dict[str, Any]], payload: Dict[str, Any]
    ) -> ModelOutput:
        chat_completion = await self.client.chat.completions.create(
            messages=messages, **payload
        )
        reasoning_content = ""
        choice = chat_completion.choices[0]
        message_obj = choice.message
        reasoning_content = _message_reasoning_text(message_obj)
        text = message_obj.content or ""
        finish_reason = getattr(choice, "finish_reason", None)
        usage_obj = getattr(chat_completion, "usage", None)
        usage = (
            usage_obj.model_dump()
            if hasattr(usage_obj, "model_dump")
            else usage_obj.dict()
            if usage_obj is not None
            else None
        )
        return ModelOutput.build(
            text, reasoning_content, usage=usage, finish_reason=finish_reason
        )

    async def generate_stream_v1(
        self, messages: List[Dict[str, Any]], payload: Dict[str, Any]
    ) -> AsyncIterator[ModelOutput]:
        request_payload = dict(payload)
        added_stream_options = False
        if "stream_options" not in request_payload:
            request_payload["stream_options"] = {"include_usage": True}
            added_stream_options = True
        try:
            chat_completion = await self.client.chat.completions.create(
                messages=messages, **request_payload
            )
        except Exception as exc:
            if added_stream_options and "stream_options" in str(exc).lower():
                request_payload.pop("stream_options", None)
                chat_completion = await self.client.chat.completions.create(
                    messages=messages, **request_payload
                )
            else:
                raise
        text = ""
        reasoning_content = ""
        usage = None
        finish_reason = None
        async for r in chat_completion:
            usage_updated = False
            if getattr(r, "usage", None) is not None:
                usage = (
                    r.usage.model_dump()
                    if hasattr(r.usage, "model_dump")
                    else r.usage.dict()
                )
                usage_updated = True
            choices = getattr(r, "choices", None) or []
            if len(choices) == 0:
                if usage_updated and (text or reasoning_content or finish_reason):
                    yield ModelOutput.build(
                        text,
                        reasoning_content,
                        usage=usage,
                        finish_reason=finish_reason,
                    )
                continue
            choice0 = choices[0]
            chunk_finish = getattr(choice0, "finish_reason", None)
            finish_updated = False
            if chunk_finish:
                finish_reason = chunk_finish
                finish_updated = True
            delta_obj = getattr(choice0, "delta", None)
            if delta_obj is None:
                if finish_updated or usage_updated:
                    yield ModelOutput.build(
                        text,
                        reasoning_content,
                        usage=usage,
                        finish_reason=finish_reason,
                    )
                continue
            new_reasoning = _message_reasoning_text(delta_obj)
            if new_reasoning:
                reasoning_content += new_reasoning
            new_content = getattr(delta_obj, "content", None) or ""
            if new_content:
                text += new_content
            if new_content or new_reasoning or finish_updated or usage_updated:
                yield ModelOutput.build(
                    text,
                    reasoning_content,
                    usage=usage,
                    finish_reason=finish_reason,
                )

    async def models(self) -> List[ModelMetadata]:
        model_metadata = ModelMetadata(
            model=self._model_alias,
            context_length=await self.get_context_length(),
        )
        return [model_metadata]

    async def get_context_length(self) -> int:
        """Get the context length of the model.

        Returns:
            int: The context length.
        TODO: This is a temporary solution. We should have a better way to get the
        context length.
            eg. get real context length from the openai api.
        """
        return self._context_length


register_proxy_model_adapter(
    OpenAILLMClient,
    supported_models=[
        ModelMetadata(
            model=[
                "gpt-4o",
                "gpt-4o-2024-08-06",
                "gpt-4o-2024-11-20",
                "gpt-4o-2024-08-06",
            ],
            context_length=128000,
            max_output_length=16384,
            description="The flagship model across audio, vision, and text by OpenAI",
            link="https://openai.com/index/hello-gpt-4o/",
            function_calling=True,
        ),
        ModelMetadata(
            model=["gpt-4o-mini", "gpt-4o-mini-2024-07-18", "gpt-4o-mini-2024-07-18"],
            context_length=128000,
            max_output_length=16384,
            description="The flagship model across audio, vision, and text by OpenAI",
            link="https://openai.com/index/hello-gpt-4o/",
            function_calling=True,
        ),
        ModelMetadata(
            model=["o1", "o1-2024-12-17"],
            context_length=200000,
            max_output_length=100000,
            description="Reasoning model by OpenAI",
            link="https://platform.openai.com/docs/models#o1",
            function_calling=True,
        ),
        ModelMetadata(
            model=["o1-mini", "o1-mini-2024-09-12"],
            context_length=128000,
            max_output_length=65536,
            description="Reasoning model by OpenAI",
            link="https://platform.openai.com/docs/models#o1",
            function_calling=True,
        ),
        ModelMetadata(
            model=["o1-preview", "o1-preview-2024-09-12"],
            context_length=128000,
            max_output_length=32768,
            description="Reasoning model by OpenAI",
            link="https://platform.openai.com/docs/models#o1",
            function_calling=True,
        ),
        ModelMetadata(
            model=["o3-mini", "o3-mini-2025-01-31"],
            context_length=200000,
            max_output_length=100000,
            description="Reasoning model by OpenAI",
            link="https://platform.openai.com/docs/models#o3-mini",
            function_calling=True,
        ),
        ModelMetadata(
            model=[
                "gpt-4-turbo",
                "gpt-4-turbo-2024-04-09",
                "gpt-4-turbo-preview",
                "gpt-4-0125-preview",
                "gpt-4-1106-preview",
            ],
            context_length=128000,
            max_output_length=4096,
            description="GPT-4-Turbo by OpenAI",
            link="https://platform.openai.com/docs/models#gpt-4-turbo-and-gpt-4",
            function_calling=True,
        ),
        ModelMetadata(
            model=[
                "gpt-4",
                "gpt-4-0613",
                "gpt-4-0314",
            ],
            context_length=8192,
            max_output_length=8192,
            description="GPT-4-Turbo by OpenAI",
            link="https://platform.openai.com/docs/models#gpt-4-turbo-and-gpt-4",
            function_calling=True,
        ),
        ModelMetadata(
            model=[
                "gpt-3.5-turbo-0125",
                "gpt-3.5-turbo",
                "gpt-3.5-turbo-1106",
            ],
            context_length=16385,
            max_output_length=4096,
            description="GPT-3.5 by OpenAI",
            link="https://platform.openai.com/docs/models#gpt-3-5-turbo",
            function_calling=True,
        ),
    ],
)
