"""Model gateway backed by OpenRouter's HTTP API.

Configuration (see ``env.example``):

- ``OPENROUTER_API_KEY``: required. Never logged, stored or sent anywhere but
  OpenRouter.
- ``OPENROUTER_BASE_URL``: defaults to ``https://openrouter.ai/api/v1``.
- ``OPENROUTER_APP_TITLE``, ``OPENROUTER_APP_URL``: optional; sent as the
  ``X-Title`` and ``HTTP-Referer`` headers that name the app on OpenRouter.

``complete`` posts one streamed chat completion with OpenRouter's usage
accounting turned on, never retried, and gives up after
``COMPLETION_TIMEOUT_SECONDS`` or when cancelled, closing the connection so
that OpenRouter stops generating. The stream is only read to the end here;
nothing is shown to users while it comes. The machinery for that is shared
with the other streamed-chat providers' gateways, in ``ports.streamed_chat``;
OpenRouter's request body, headers and model list are particular to it and
stay here.
``tests/test_openrouter_model_gateway.py`` checks it against a stand-in for
OpenRouter's HTTP API; nothing in the test suite calls OpenRouter itself.
"""

import base64
import logging
import os
import threading
import time
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, TypeVar

import requests

from ports.model_gateway import (
    COMPLETION_TIMEOUT_SECONDS,
    OPENROUTER,
    Citation,
    Completion,
    GatewayModel,
    GenerationSettings,
    ModelGatewayError,
    ModelGatewayNoVisibleAnswer,
    ModelGatewayCancelled,
    ModelGatewayNotConfigured,
    ModelGatewayTimeout,
    SpeechModel,
    Tool,
    ToolCall,
    Turn,
    Usage,
)
from ports.streamed_chat import (
    InFlightRequest,
    answer_output,
    call_with_deadline,
    error_message,
    post_streamed_chat,
    price,
    token_count,
)

KEY_VARIABLE = "OPENROUTER_API_KEY"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_APP_TITLE = "BuddhistAI Arena"
LIST_MODELS_TIMEOUT_SECONDS = 30

WEB_SEARCH_TOOL: Dict[str, Any] = {
    "type": "openrouter:web_search",
    # Exa for every model, never a provider's own search, so both sides of
    # a Battle search alike; results capped so one answer's searches stay cheap.
    "parameters": {"engine": "exa", "max_results": 5, "max_total_results": 10},
}
"""OpenRouter's beta web search server tool, sent where ``settings.web_search``
is on. OpenRouter runs the searches; the model decides whether to search."""

Answer = TypeVar("Answer", Completion, Turn)

logger = logging.getLogger(__name__)

SPEECH_MODELS_SECONDS = 3600
_speech_models: Dict[str, Tuple[float, List[SpeechModel]]] = {}
"""The speech models by base URL and when they were read: their prices take
one request each, so they are kept for an hour."""
_speech_lock = threading.Lock()

HIGHEST_SECOND_PRICE = Decimal("0.005")
"""OpenRouter's price of a speech model has no unit. A model with no price for
its output is priced by the second (whisper-1: 0.0001, which is OpenAI's
$0.006 a minute), but a few give the price of an hour in the same field. Those
are far above this ($18 an hour) and are left out, not guessed."""


class OpenRouterModelGateway:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        app_title: str = DEFAULT_APP_TITLE,
        app_url: Optional[str] = None,
        session: Optional[requests.Session] = None,
        completion_timeout: float = COMPLETION_TIMEOUT_SECONDS,
    ) -> None:
        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.app_title = app_title
        self.app_url = app_url
        self.session = session or requests.Session()
        self.completion_timeout = completion_timeout

    def __repr__(self) -> str:
        # Keeps the key out of logs and tracebacks that print the gateway.
        return f"OpenRouterModelGateway(base_url={self.base_url!r})"

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None, **options: Any) -> "OpenRouterModelGateway":
        """Configured from ``environ`` (the process environment by default);
        ``options`` go to the constructor (``session``, ``completion_timeout``)."""
        environ = os.environ if environ is None else environ
        api_key = environ.get(KEY_VARIABLE)
        if not api_key:
            raise ModelGatewayNotConfigured(f"{KEY_VARIABLE} is not set")
        return cls(
            api_key=api_key,
            base_url=environ.get("OPENROUTER_BASE_URL") or DEFAULT_BASE_URL,
            app_title=environ.get("OPENROUTER_APP_TITLE") or DEFAULT_APP_TITLE,
            app_url=environ.get("OPENROUTER_APP_URL") or None,
            **options,
        )

    def _headers(self) -> Dict[str, str]:
        headers = {"Authorization": f"Bearer {self._api_key}", "X-Title": self.app_title}
        if self.app_url:
            headers["HTTP-Referer"] = self.app_url
        return headers

    def _get(self, path: str, timeout: float) -> Any:
        try:
            response = self.session.get(f"{self.base_url}{path}", headers=self._headers(), timeout=timeout)
        except requests.RequestException as exc:
            raise ModelGatewayError(f"OpenRouter could not be reached ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise ModelGatewayError(f"OpenRouter answered {response.status_code} to GET {path}")
        try:
            return response.json()
        except ValueError:
            raise ModelGatewayError(f"OpenRouter answered GET {path} with invalid JSON") from None

    def list_models(self) -> List[GatewayModel]:
        body = self._get("/models", LIST_MODELS_TIMEOUT_SECONDS)
        entries = body.get("data") if isinstance(body, dict) else None
        if not isinstance(entries, list):
            raise ModelGatewayError("OpenRouter's model list has no data array")
        return [model for model in map(_gateway_model, entries) if model is not None]

    def complete(
        self,
        model_id: str,
        system: str,
        user: str,
        settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        """See ``ModelGateway.complete``. ``call_with_deadline`` gives up at
        the deadline or on ``cancel`` while the request is in flight, closing
        its connection, which is how OpenRouter learns to stop generating."""
        payload = _chat_completion_request(model_id, system, user, settings)
        return self._post(model_id, payload, cancel, _completion)

    def list_speech_models(self) -> List[SpeechModel]:
        """The models of ``/audio/transcriptions/models`` with their highest
        price, since a call cannot choose the cheapest provider."""
        with _speech_lock:
            kept = _speech_models.get(self.base_url)
            if kept and time.monotonic() - kept[0] < SPEECH_MODELS_SECONDS:
                return list(kept[1])
            body = self._get("/audio/transcriptions/models", LIST_MODELS_TIMEOUT_SECONDS)
            entries = body.get("data") if isinstance(body, dict) else None
            if not isinstance(entries, list):
                raise ModelGatewayError("OpenRouter's list of speech models has no data array")
            entries = [entry for entry in entries if isinstance(entry, dict) and isinstance(entry.get("id"), str)]
            with ThreadPoolExecutor(8) as pool:
                models = [model for model in pool.map(self._speech_model, entries) if model]
            if not models:
                raise ModelGatewayError("OpenRouter gave no speech model with a price")
            _speech_models[self.base_url] = (time.monotonic(), models)
            return list(models)

    def _speech_model(self, entry: Mapping[str, Any]) -> Optional[SpeechModel]:
        try:
            found = self._get(f"/models/{entry['id']}/endpoints", LIST_MODELS_TIMEOUT_SECONDS)["data"]["endpoints"]
            prices = [tuple(Decimal(str(endpoint["pricing"][name])) for name in ("prompt", "completion"))
                      for endpoint in found]
            prompt, completion = (max(values) for values in zip(*prices))
        except (ModelGatewayError, InvalidOperation, KeyError, TypeError, ValueError) as exc:
            logger.warning("Speech model %s is left out: its price could not be read (%s)", entry["id"], type(exc).__name__)
            return None
        if not prompt.is_finite() or not completion.is_finite() or prompt <= 0 or completion < 0:
            return None
        name = str(entry.get("name") or entry["id"])
        if completion:
            return SpeechModel(entry["id"], name, prompt_price=prompt, completion_price=completion)
        return SpeechModel(entry["id"], name, second_price=prompt) if prompt <= HIGHEST_SECOND_PRICE else None

    def transcribe(
        self, model_id: str, audio: bytes, audio_format: str, language: Optional[str] = None,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        """See ``ModelGateway.transcribe``. A model may refuse a language it
        was not made for: it is then asked once more to find it itself. A
        refused request (400) was not run, so nothing is paid twice."""
        path = "/audio/transcriptions"
        payload: Dict[str, Any] = {
            "model": model_id,
            "input_audio": {"data": base64.b64encode(audio).decode(), "format": audio_format},
        }
        if language:
            payload["language"] = language

        def call(request: InFlightRequest) -> Completion:
            response = self._send(path, payload, request)
            if response.status_code == 400 and payload.pop("language", None):
                response = self._send(path, payload, request)
            try:
                body = response.json()
            except ValueError:
                body = None
            if response.status_code != 200:
                why = error_message(body) if isinstance(body, dict) else None
                raise ModelGatewayError(f"OpenRouter answered {response.status_code}" + (f": {why}" if why else ""))
            if not isinstance(body, dict) or not isinstance(body.get("text"), str):
                raise ModelGatewayError(f"OpenRouter answered POST {path} with invalid JSON")
            usage = body.get("usage") or {}
            completion = Completion(output=body["text"].strip(), usage=Usage(
                prompt_tokens=token_count(usage.get("input_tokens")), completion_tokens=token_count(usage.get("output_tokens")),
                cost_usd=_billed_cost(usage), served_model=model_id, provider=""))
            if not completion.output:
                raise ModelGatewayNoVisibleAnswer(completion)
            return completion

        return call_with_deadline(OPENROUTER, model_id, self.completion_timeout, cancel, call)

    def _send(self, path: str, payload: Dict[str, Any], request: InFlightRequest) -> requests.Response:
        try:
            response = self.session.post(f"{self.base_url}{path}", headers=self._headers(), json=payload,
                                         timeout=self.completion_timeout, stream=True)
        except requests.Timeout:
            raise ModelGatewayTimeout(f"OpenRouter did not answer within {self.completion_timeout:g} seconds") from None
        except requests.RequestException as exc:
            raise ModelGatewayError(f"OpenRouter could not be reached ({type(exc).__name__})") from None
        if not request.started(response):
            raise ModelGatewayCancelled("cancelled while waiting for the model")
        return response

    def read_image(
        self, model_id: str, prompt: str, image: bytes, content_type: str, settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        payload = _chat_completion_request(model_id, "", "", settings)
        url = f"data:{content_type};base64,{base64.b64encode(image).decode()}"
        payload["messages"] = [{"role": "user", "content": [
            {"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}]}]
        return self._post(model_id, payload, cancel, _completion)

    def complete_turn(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, Any]],
        settings: GenerationSettings,
        tools: Sequence[Tool],
        may_call_tools: bool = True,
        cancel: Optional[threading.Event] = None,
    ) -> Turn:
        """See ``ModelGateway.complete_turn``. OpenRouter routes a request
        with ``tools`` only to providers that support them."""
        payload = _turn_request(model_id, messages, settings, tools, may_call_tools)
        return self._post(model_id, payload, cancel, _turn)

    def _post(
        self,
        model_id: str,
        payload: Dict[str, Any],
        cancel: Optional[threading.Event],
        read: Callable[..., Answer],
    ) -> Answer:
        """One chat completion, its answer read by ``read``."""
        path = "/chat/completions"

        def call(request: InFlightRequest) -> Answer:
            body = post_streamed_chat(
                OPENROUTER,
                self.session,
                f"{self.base_url}{path}",
                path,
                self._headers(),
                payload,
                self.completion_timeout,
                request,
            )
            return read(model_id, body, require_billing="provider" in payload)

        return call_with_deadline(OPENROUTER, model_id, self.completion_timeout, cancel, call)


def _chat_completion_request(model_id: str, system: str, user: str, settings: GenerationSettings) -> Dict[str, Any]:
    """The body of ``POST /chat/completions``. ``provider.require_parameters``
    is left out, so OpenRouter drops a setting the model does not support."""
    reasoning: Dict[str, Any] = {"exclude": settings.exclude_reasoning}
    if settings.reasoning_effort is not None:
        reasoning["effort"] = settings.reasoning_effort
    if settings.reasoning_enabled is not None:
        reasoning["enabled"] = settings.reasoning_enabled
    payload = {
        "model": model_id,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": settings.temperature,
        "max_tokens": settings.max_tokens,
        "reasoning": reasoning,
        "usage": {"include": True},  # OpenRouter's usage accounting: tokens and cost
        "stream": True,  # so that closing the connection stops the generation
    }
    routing = price_capped_routing(settings)
    if routing is not None:
        payload["provider"] = routing
    if settings.web_search:
        payload["tools"] = [WEB_SEARCH_TOOL]
    return payload


def _turn_request(
    model_id: str,
    messages: Sequence[Mapping[str, Any]],
    settings: GenerationSettings,
    tools: Sequence[Tool],
    may_call_tools: bool,
) -> Dict[str, Any]:
    """The body of ``POST /chat/completions`` for a turn with tools: that of
    ``complete``, plus the tools and the conversation. Reasoning is always
    asked for, whatever ``exclude_reasoning`` says: some models refuse the next
    turn unless the reasoning behind their tool calls comes back with it. It
    is kept in the turn's message only, never in its output."""
    payload = _chat_completion_request(model_id, "", "", settings)
    payload["messages"] = [dict(message) for message in messages]
    payload["reasoning"]["exclude"] = False
    payload["tools"] = payload.get("tools", []) + [
        {
            "type": "function",
            "function": {"name": tool.name, "description": tool.description, "parameters": dict(tool.parameters)},
        }
        for tool in tools
    ]
    payload["tool_choice"] = "auto" if may_call_tools else "none"
    return payload


def price_capped_routing(settings: GenerationSettings) -> Optional[Dict[str, Any]]:
    """OpenRouter requires USD per million tokens, unlike our per-token prices.

    A catalogue minimum is not a route guarantee. Explicit caps, zero fixed
    request fees and no fallback prevent a more expensive route being selected.
    Uncapped legacy requests retain their existing provider routing behavior.
    """
    raw = (settings.max_prompt_price, settings.max_completion_price)
    if all(value is None for value in raw):
        return None
    values = []
    for value in raw:
        try:
            if value is None or isinstance(value, bool):
                raise ValueError()
            amount = Decimal(str(value))
            if not amount.is_finite() or amount < 0:
                raise ValueError()
            per_million = float(amount * 1000000)
            if not math.isfinite(per_million) or (amount > 0 and per_million == 0):
                raise ValueError()
            values.append(per_million)
        except (InvalidOperation, ValueError, OverflowError):
            raise ModelGatewayError("Price ceilings require finite, nonnegative prompt and completion prices.") from None
    return {"sort": "price", "allow_fallbacks": False,
            "max_price": {"prompt": values[0], "completion": values[1], "request": 0}}


def _turn(model_id: str, body: Dict[str, Any], *, require_billing: bool = False) -> Turn:
    """A ``POST /chat/completions`` answer that may call tools."""
    choices = body.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") or {}
    calls = _tool_calls(message)
    reason = error_message(choice)
    if not calls or reason:
        completion = _completion(model_id, body, require_billing=require_billing)
        return Turn(completion.output, (), completion.usage, {"role": "assistant", "content": completion.output},
                    completion.citations)
    if not body.get("_stream_complete", True):
        raise ModelGatewayError(f"{model_id}'s answer was cut off")
    sent_back: Dict[str, Any] = {
        "role": "assistant",
        "content": message.get("content") or None,
        "tool_calls": [
            {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
            for call in calls
        ],
    }
    if message.get("reasoning_details"):
        sent_back["reasoning_details"] = message["reasoning_details"]
    cost = _billed_cost(body.get("usage") or {}) if require_billing else price(body.get("usage") or {}, "cost")
    return Turn(message.get("content") or "", calls, _usage(model_id, body, choice, cost), sent_back,
                _citations(message))


def _citations(message: Any) -> Tuple[Citation, ...]:
    """The web pages a message's ``url_citation`` annotations cite, each
    once, in the order first cited."""
    found: Dict[str, Citation] = {}
    annotations = message.get("annotations") if isinstance(message, dict) else None
    for annotation in annotations if isinstance(annotations, list) else ():
        cited = annotation.get("url_citation") if isinstance(annotation, dict) else None
        url = cited.get("url") if isinstance(cited, dict) else None
        if isinstance(url, str) and url and url not in found:
            title = cited.get("title")
            found[url] = Citation(url=url, title=title if isinstance(title, str) else "")
    return tuple(found.values())


def _tool_calls(message: Mapping[str, Any]) -> Tuple[ToolCall, ...]:
    return tuple(
        ToolCall(id=call["id"], name=call["function"]["name"], arguments=call["function"]["arguments"])
        for call in message.get("tool_calls") or ()
    )


def _completion(model_id: str, body: Dict[str, Any], *, require_billing: bool = False) -> Completion:
    """The output and OpenRouter's usage accounting of a ``POST
    /chat/completions`` answer."""
    choices = body.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice.get("message") or {}
    content = message.get("content") if isinstance(message, dict) else None
    # A finished response and explicit valid billing are required. Missing
    # choices, interrupted streams and provider errors remain unknown failures.
    empty_completed = (choice.get("finish_reason") in ("stop", "length", "content_filter")
                       and content in (None, "") and not error_message(choice) and not error_message(body)
                       and body.get("_stream_complete", True))
    output = "" if empty_completed else answer_output(OPENROUTER, model_id, body)
    usage = body.get("usage") or {}
    if require_billing or empty_completed:
        cost = _billed_cost(usage)
    else:
        cost = price(usage, "cost")
    completion = Completion(output=output, usage=_usage(model_id, body, choice, cost), citations=_citations(message))
    if empty_completed:
        raise ModelGatewayNoVisibleAnswer(completion)
    return completion


def _billed_cost(usage: Any) -> Decimal:
    """The cost OpenRouter reports, which must be there and valid."""
    try:
        if not isinstance(usage, dict):
            raise ValueError()
        value = usage.get("cost")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError()
        cost = Decimal(str(value))
        if not cost.is_finite() or cost < 0:
            raise ValueError()
    except (InvalidOperation, ValueError):
        raise ModelGatewayError("OpenRouter returned invalid billing information.") from None
    return cost


def _usage(model_id: str, body: Mapping[str, Any], choice: Mapping[str, Any], cost: Decimal) -> Usage:
    usage = body.get("usage") or {}
    details = usage.get("completion_tokens_details")
    reasoning = details.get("reasoning_tokens") if isinstance(details, dict) else None
    reasoning = reasoning if type(reasoning) is int and reasoning >= 0 else None
    return Usage(
        prompt_tokens=token_count(usage.get("prompt_tokens")),
        completion_tokens=token_count(usage.get("completion_tokens")),
        cost_usd=cost,
        served_model=str(body.get("model") or model_id),
        provider=str(body.get("provider") or ""),
        finish_reason=choice.get("finish_reason") if isinstance(choice.get("finish_reason"), str) else None,
        reasoning_tokens=reasoning,
        generation_id=body.get("id") if isinstance(body.get("id"), str) else None,
    )


def _gateway_model(entry: Any) -> Optional[GatewayModel]:
    """One entry of OpenRouter's ``GET /models``, or None if it is malformed."""
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        return None
    architecture = entry.get("architecture") or {}
    pricing = entry.get("pricing") or {}
    try:
        released_at = datetime.fromtimestamp(int(entry.get("created") or 0), timezone.utc)
    except (TypeError, ValueError, OverflowError):
        released_at = datetime.fromtimestamp(0, timezone.utc)
    return GatewayModel(
        provider=OPENROUTER,
        id=entry["id"],
        name=str(entry.get("name") or entry["id"]),
        input_modalities=tuple(architecture.get("input_modalities") or ()),
        output_modalities=tuple(architecture.get("output_modalities") or ()),
        prompt_price=price(pricing, "prompt"),
        completion_price=price(pricing, "completion"),
        released_at=released_at.replace(tzinfo=None),
        supports_tools="tools" in (entry.get("supported_parameters") or ()),
        context_length=entry.get("context_length"),
    )
