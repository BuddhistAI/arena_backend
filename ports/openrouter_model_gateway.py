"""Model gateway backed by OpenRouter's HTTP API.

Configuration (see ``env.example``):

- ``OPENROUTER_API_KEY``: required. Never logged, stored or sent anywhere but
  OpenRouter.
- ``OPENROUTER_BASE_URL``: defaults to ``https://openrouter.ai/api/v1``.
- ``OPENROUTER_APP_TITLE``, ``OPENROUTER_APP_URL``: optional; sent as the
  ``X-Title`` and ``HTTP-Referer`` headers that name the app on OpenRouter.

``complete`` posts one chat completion with OpenRouter's usage accounting
turned on, never retried, and gives up after ``COMPLETION_TIMEOUT_SECONDS``.
``tests/test_openrouter_model_gateway.py`` checks it against a stand-in for
OpenRouter's HTTP API; nothing in the test suite calls OpenRouter itself.
"""

import os
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional

import requests

from ports.model_gateway import (
    COMPLETION_TIMEOUT_SECONDS,
    Completion,
    GatewayModel,
    GenerationSettings,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayNotConfigured,
    ModelGatewayTimeout,
    Usage,
)

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_APP_TITLE = "BuddhistAI Arena"
LIST_MODELS_TIMEOUT_SECONDS = 30
CANCEL_POLL_SECONDS = 0.05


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
    def from_env(cls) -> "OpenRouterModelGateway":
        api_key = os.getenv("OPENROUTER_API_KEY")
        if not api_key:
            raise ModelGatewayNotConfigured("OPENROUTER_API_KEY is not set")
        return cls(
            api_key=api_key,
            base_url=os.getenv("OPENROUTER_BASE_URL") or DEFAULT_BASE_URL,
            app_title=os.getenv("OPENROUTER_APP_TITLE") or DEFAULT_APP_TITLE,
            app_url=os.getenv("OPENROUTER_APP_URL") or None,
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
        """See ``ModelGateway.complete``. The request runs on its own thread
        so that this call can give up at the deadline or on ``cancel`` while
        it is in flight; an abandoned request ends by itself when OpenRouter
        answers or ``requests``' own timeout fires, and its answer is dropped."""
        if cancel is not None and cancel.is_set():
            raise ModelGatewayCancelled(f"{model_id}: cancelled before the call")
        payload = _chat_completion_request(model_id, system, user, settings)
        outcome: Dict[str, Any] = {}
        done = threading.Event()

        def call() -> None:
            try:
                outcome["completion"] = _completion(
                    model_id, self._post("/chat/completions", payload, self.completion_timeout)
                )
            except ModelGatewayError as exc:
                outcome["error"] = exc
            except Exception as exc:  # never leave the caller without an answer
                outcome["error"] = ModelGatewayError(f"OpenRouter call failed ({type(exc).__name__})")
            finally:
                done.set()

        threading.Thread(target=call, name=f"openrouter-complete-{model_id}", daemon=True).start()
        deadline = time.monotonic() + self.completion_timeout
        while not done.wait(min(CANCEL_POLL_SECONDS, max(0.0, deadline - time.monotonic()))):
            if cancel is not None and cancel.is_set():
                raise ModelGatewayCancelled(f"{model_id}: cancelled while waiting for the model")
            if time.monotonic() >= deadline:
                raise ModelGatewayTimeout(
                    f"{model_id} did not answer within {self.completion_timeout:g} seconds"
                )
        if "error" in outcome:
            raise outcome["error"]
        return outcome["completion"]

    def _post(self, path: str, payload: Dict[str, Any], timeout: float) -> Any:
        """One POST, never retried. A slow answer is ``ModelGatewayTimeout``;
        any other failure, including an error in a 200 body, is
        ``ModelGatewayError`` with OpenRouter's reason."""
        try:
            response = self.session.post(
                f"{self.base_url}{path}", headers=self._headers(), json=payload, timeout=timeout
            )
        except requests.Timeout:
            raise ModelGatewayTimeout(f"OpenRouter did not answer within {timeout:g} seconds") from None
        except requests.RequestException as exc:
            raise ModelGatewayError(f"OpenRouter could not be reached ({type(exc).__name__})") from None
        try:
            body = response.json()
        except ValueError:
            body = None
        reason = _error_message(body)
        if response.status_code != 200:
            raise ModelGatewayError(f"OpenRouter answered {response.status_code}" + (f": {reason}" if reason else ""))
        if body is None:
            raise ModelGatewayError(f"OpenRouter answered POST {path} with invalid JSON")
        if reason:
            raise ModelGatewayError(f"OpenRouter failed: {reason}")
        return body


def _chat_completion_request(model_id: str, system: str, user: str, settings: GenerationSettings) -> Dict[str, Any]:
    """The body of ``POST /chat/completions``. ``provider.require_parameters``
    is left out, so OpenRouter drops a setting the model does not support."""
    reasoning: Dict[str, Any] = {"exclude": settings.exclude_reasoning}
    if settings.reasoning_effort is not None:
        reasoning["effort"] = settings.reasoning_effort
    return {
        "model": model_id,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": settings.temperature,
        "max_tokens": settings.max_tokens,
        "reasoning": reasoning,
        "usage": {"include": True},  # OpenRouter's usage accounting: tokens and cost
    }


def _error_message(body: Any) -> Optional[str]:
    """OpenRouter's reason in ``{"error": {"message": ...}}``, if any."""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "unknown error")
    if error:
        return str(error)
    return None


def _completion(model_id: str, body: Dict[str, Any]) -> Completion:
    """The output and usage of a ``POST /chat/completions`` answer. A choice
    that carries an error (a provider failing mid-answer) or no text, e.g.
    when reasoning used up every token, is a failure."""
    choices = body.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    reason = _error_message(choice)
    if reason:
        raise ModelGatewayError(f"OpenRouter failed: {reason}")
    output = (choice.get("message") or {}).get("content")
    if not isinstance(output, str) or not output:
        finish = choice.get("finish_reason")
        raise ModelGatewayError(f"{model_id} gave no output" + (f" (finish reason: {finish})" if finish else ""))
    usage = body.get("usage") or {}
    return Completion(
        output=output,
        usage=Usage(
            prompt_tokens=_int(usage.get("prompt_tokens")),
            completion_tokens=_int(usage.get("completion_tokens")),
            cost_usd=_price(usage, "cost"),
            served_model=str(body.get("model") or model_id),
            provider=str(body.get("provider") or ""),
        ),
    )


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _price(pricing: Mapping[str, Any], key: str) -> Decimal:
    try:
        return Decimal(str(pricing.get(key, "0")))
    except InvalidOperation:
        return Decimal(0)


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
        id=entry["id"],
        name=str(entry.get("name") or entry["id"]),
        input_modalities=tuple(architecture.get("input_modalities") or ()),
        output_modalities=tuple(architecture.get("output_modalities") or ()),
        prompt_price=_price(pricing, "prompt"),
        completion_price=_price(pricing, "completion"),
        released_at=released_at.replace(tzinfo=None),
    )
