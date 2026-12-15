"""Model gateway for one inference provider configured besides OpenRouter
(ADR 0005), e.g. Monlam: any provider with a streamed, OpenAI-style chat
endpoint, described by a ``ProviderConfig``.

``complete`` posts the Arena Prompt as the system message and the Arena's
temperature and max tokens, under the provider's own model name, plus the
configured extra fields, which never replace those. OpenRouter-only fields
(``reasoning``, ``usage``) are not sent. Like OpenRouter's, the call is made
once, never retried, and given up after ``COMPLETION_TIMEOUT_SECONDS`` or
when cancelled, closing the connection (``ports.streamed_chat``).

The cost is what the provider reports in its stream's usage event, or else
(none reported, or not a valid amount) the token counts at the configured
prices, which is zero without token counts.
"""

import threading
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Sequence

import requests

from ports.model_gateway import (
    COMPLETION_TIMEOUT_SECONDS,
    Completion,
    GatewayModel,
    GenerationSettings,
    ModelGatewayError,
    Tool,
    Turn,
    Usage,
)
from ports.provider_config import ConfiguredModel, ProviderConfig
from ports.streamed_chat import (
    InFlightRequest,
    answer_output,
    call_with_deadline,
    error_message,
    post_streamed_chat,
    token_count,
)


class StreamedChatModelGateway:
    def __init__(
        self,
        provider: ProviderConfig,
        *,
        api_key: str,
        session: Optional[requests.Session] = None,
        completion_timeout: float = COMPLETION_TIMEOUT_SECONDS,
    ) -> None:
        self.provider = provider
        self._api_key = api_key
        self.session = session or requests.Session()
        self.completion_timeout = completion_timeout
        self._models: Dict[str, ConfiguredModel] = {model.id: model for model in provider.models}

    def __repr__(self) -> str:
        # Keeps the key out of logs and tracebacks that print the gateway.
        return f"StreamedChatModelGateway(provider={self.provider.name!r}, base_url={self.provider.base_url!r})"

    def offers(self, model_id: str) -> bool:
        return model_id in self._models

    def list_models(self) -> List[GatewayModel]:
        return self.provider.gateway_models()

    def complete_turn(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, Any]],
        settings: GenerationSettings,
        tools: Sequence[Tool],
        may_call_tools: bool = True,
        cancel: Optional[threading.Event] = None,
    ) -> Turn:
        """Not supported: these endpoints take no tools, so their models are
        listed without ``supports_tools``."""
        raise ModelGatewayError(f"{self.provider.name} does not support tool calling.")

    def complete(
        self,
        model_id: str,
        system: str,
        user: str,
        settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        """See ``ModelGateway.complete``."""
        provider = self.provider
        if settings.max_prompt_price is not None or settings.max_completion_price is not None:
            # Configured prices are descriptive, not a provider-enforced cap.
            # Never silently ignore a bounded AI request's billing constraint.
            raise ModelGatewayError(f"{provider.name} does not support enforceable price ceilings.")
        model = self._models.get(model_id)
        if model is None:
            raise ModelGatewayError(f"{provider.name} does not offer {model_id}")
        payload = {
            **provider.extra_body,  # first, so the Arena's own fields win
            provider.model_field: model.model_name,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": settings.temperature,
            "max_tokens": settings.max_tokens,
        }
        headers = {provider.key_header: f"{provider.key_prefix}{self._api_key}"}

        def call(request: InFlightRequest) -> Completion:
            body = post_streamed_chat(
                provider.name,
                self.session,
                f"{provider.base_url}{provider.chat_path}",
                provider.chat_path,
                headers,
                payload,
                self.completion_timeout,
                request,
                reason=_reason,
            )
            return self._completion(model, body)

        return call_with_deadline(provider.name, model_id, self.completion_timeout, cancel, call)

    def _completion(self, model: ConfiguredModel, body: Dict[str, Any]) -> Completion:
        output = answer_output(self.provider.name, model.id, body)
        usage = body.get("usage") or {}
        prompt_tokens = token_count(usage.get("prompt_tokens"))
        completion_tokens = token_count(usage.get("completion_tokens"))
        cost = _reported_cost(usage)
        if cost is None:
            cost = prompt_tokens * model.prompt_price + completion_tokens * model.completion_price
        return Completion(
            output=output,
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_usd=Decimal(cost),
                served_model=str(body.get("model") or model.model_name),
                provider=self.provider.name,
            ),
        )


def _reported_cost(usage: Dict[str, Any]) -> Optional[Decimal]:
    """The USD cost the provider reports, or None if it reports none or one
    that is not a finite, non-negative amount."""
    value = usage.get("cost")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        cost = Decimal(str(value))
    except InvalidOperation:
        return None
    return cost if cost.is_finite() and cost >= 0 else None


def _reason(body: Any) -> Optional[str]:
    """A provider's reason for failing: FastAPI's ``detail`` (a message, or
    a list of validation errors), or else ``error.message``."""
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, list) and detail:
        return "; ".join(str(item.get("msg") if isinstance(item, dict) else item) for item in detail)
    return error_message(body)
