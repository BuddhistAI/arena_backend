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
nothing is shown to users while it comes.
``tests/test_openrouter_model_gateway.py`` checks it against a stand-in for
OpenRouter's HTTP API; nothing in the test suite calls OpenRouter itself.
"""

import json
import os
import socket
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Mapping, Optional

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
        it is in flight. Giving up closes the request's connection, which is
        how OpenRouter learns to stop generating: see ``_InFlightRequest``."""
        if cancel is not None and cancel.is_set():
            raise ModelGatewayCancelled(f"{model_id}: cancelled before the call")
        payload = _chat_completion_request(model_id, system, user, settings)
        request = _InFlightRequest()
        outcome: Dict[str, Any] = {}
        done = threading.Event()

        def call() -> None:
            try:
                outcome["completion"] = _completion(
                    model_id, self._post("/chat/completions", payload, self.completion_timeout, request)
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
                request.abort()
                raise ModelGatewayCancelled(f"{model_id}: cancelled while waiting for the model")
            if time.monotonic() >= deadline:
                request.abort()
                raise ModelGatewayTimeout(
                    f"{model_id} did not answer within {self.completion_timeout:g} seconds"
                )
        if "error" in outcome:
            raise outcome["error"]
        return outcome["completion"]

    def _post(self, path: str, payload: Dict[str, Any], timeout: float, request: "_InFlightRequest") -> Any:
        """One streamed POST, never retried, its events assembled into the
        shape of an unstreamed answer (``_streamed_answer``). A slow answer
        is ``ModelGatewayTimeout``; any other failure, including an error in
        the stream, is ``ModelGatewayError`` with OpenRouter's reason."""
        try:
            response = self.session.post(
                f"{self.base_url}{path}", headers=self._headers(), json=payload, timeout=timeout, stream=True
            )
            if not request.started(response):
                raise ModelGatewayCancelled("cancelled while waiting for the model")
            if response.status_code != 200:
                try:
                    reason = _error_message(response.json())
                except ValueError:
                    reason = None
                raise ModelGatewayError(
                    f"OpenRouter answered {response.status_code}" + (f": {reason}" if reason else "")
                )
            body = _streamed_answer(response.iter_lines(), path)
        except requests.Timeout:
            raise ModelGatewayTimeout(f"OpenRouter did not answer within {timeout:g} seconds") from None
        except requests.RequestException as exc:
            raise ModelGatewayError(f"OpenRouter could not be reached ({type(exc).__name__})") from None
        reason = _error_message(body)
        if reason:
            raise ModelGatewayError(f"OpenRouter failed: {reason}")
        return body


class _InFlightRequest:
    """The answer to one POST, shared between the thread that reads it and
    the caller that may give up on it. ``abort`` closes the connection: at
    once if the answer's headers are in (OpenRouter sends them as soon as a
    stream starts), or else as soon as they arrive, and the reading thread
    then closes it without reading on. OpenRouter stops a streamed
    generation when the client disconnects, for providers that support it;
    tokens generated before that may still be billed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._response: Optional[requests.Response] = None
        self._aborted = False

    def started(self, response: requests.Response) -> bool:
        """Record the answer; False (and the connection closed) if the call
        was given up on before it came."""
        with self._lock:
            if not self._aborted:
                self._response = response
                return True
        _close_connection(response)
        return False

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            response = self._response
        if response is not None:
            _close_connection(response)


def _close_connection(response: requests.Response) -> None:
    """Close the connection under ``response``, even while another thread
    is blocked reading it: shutting the socket down wakes that reader, which
    a bare close from this thread would not."""
    sock = getattr(getattr(getattr(response, "raw", None), "connection", None), "sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    response.close()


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
        "stream": True,  # so that closing the connection stops the generation
    }


def _streamed_answer(lines: Iterable[bytes], path: str) -> Dict[str, Any]:
    """The server-sent events of a streamed chat completion, assembled into
    the shape of an unstreamed answer: the deltas' text joined into one
    message, the last finish reason, and the model, provider, usage and any
    error the chunks carry. Comment lines (OpenRouter's keep-alives) and
    blank lines are skipped."""
    choice: Dict[str, Any] = {"message": {"content": ""}}
    answer: Dict[str, Any] = {"choices": [choice]}
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[len(b"data:"):].strip()
        if data == b"[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            chunk = None
        if not isinstance(chunk, dict):
            raise ModelGatewayError(f"OpenRouter answered POST {path} with invalid JSON")
        for key in ("model", "provider", "usage", "error"):
            if chunk.get(key):
                answer[key] = chunk[key]
        choices = chunk.get("choices")
        delta_choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        content = (delta_choice.get("delta") or {}).get("content")
        if isinstance(content, str):
            choice["message"]["content"] += content
        for key in ("finish_reason", "error"):
            if delta_choice.get(key):
                choice[key] = delta_choice[key]
    return answer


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
