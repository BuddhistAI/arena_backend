"""Machinery shared by the model gateways that call an inference provider's
streamed chat completions endpoint (OpenRouter's and the configured
providers' alike).

A gateway's ``complete`` hands ``call_with_deadline`` a function that makes
one ``post_streamed_chat`` and reads the ``Completion`` out of its answer.
``call_with_deadline`` runs that function on its own thread, gives up at the
completion deadline or on the cancel event, and closes the connection when
it does, so that the provider stops generating.

Every helper takes the provider's name, which its error messages lead with
(``"OpenRouter answered 404: ..."``). What is particular to a provider (its
request body and headers, how it reads an error body, and how it turns
usage into a cost) stays in its gateway. The stream reader is shared, so it
accepts every way a provider may report usage in a stream: a ``usage``
field on a chunk, or a top-level ``{"type": "usage", ...}`` event.
"""

import json
import socket
import threading
import time
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

import requests

from ports.model_gateway import (
    Completion,
    ModelGatewayCancelled,
    ModelGatewayError,
    ModelGatewayTimeout,
)

CANCEL_POLL_SECONDS = 0.05


class InFlightRequest:
    """The answer to one POST, shared between the thread that reads it and
    the caller that may give up on it. ``abort`` closes the connection: at
    once if the answer's headers are in (a provider sends them as soon as a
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
        close_connection(response)
        return False

    def abort(self) -> None:
        with self._lock:
            self._aborted = True
            response = self._response
        if response is not None:
            close_connection(response)


def close_connection(response: requests.Response) -> None:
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


def call_with_deadline(
    provider: str,
    model_id: str,
    timeout: float,
    cancel: Optional[threading.Event],
    call: Callable[[InFlightRequest], Completion],
) -> Completion:
    """``call`` run on its own thread, so that this can give up after
    ``timeout`` seconds (``ModelGatewayTimeout``) or as soon as ``cancel``
    is set (``ModelGatewayCancelled``) while the request is in flight.
    Giving up aborts the ``InFlightRequest`` handed to ``call``. Nothing is
    sent if ``cancel`` is already set. Any failure of ``call`` other than a
    ``ModelGatewayError`` becomes one, naming only the exception's type."""
    if cancel is not None and cancel.is_set():
        raise ModelGatewayCancelled(f"{model_id}: cancelled before the call")
    request = InFlightRequest()
    outcome: Dict[str, Any] = {}
    done = threading.Event()

    def run() -> None:
        try:
            outcome["completion"] = call(request)
        except ModelGatewayError as exc:
            outcome["error"] = exc
        except Exception as exc:  # never leave the caller without an answer
            outcome["error"] = ModelGatewayError(f"{provider} call failed ({type(exc).__name__})")
        finally:
            done.set()

    threading.Thread(target=run, name=f"{provider.lower()}-complete-{model_id}", daemon=True).start()
    deadline = time.monotonic() + timeout
    while not done.wait(min(CANCEL_POLL_SECONDS, max(0.0, deadline - time.monotonic()))):
        if cancel is not None and cancel.is_set():
            request.abort()
            raise ModelGatewayCancelled(f"{model_id}: cancelled while waiting for the model")
        if time.monotonic() >= deadline:
            request.abort()
            raise ModelGatewayTimeout(f"{model_id} did not answer within {timeout:g} seconds")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["completion"]


def post_streamed_chat(
    provider: str,
    session: requests.Session,
    url: str,
    path: str,
    headers: Mapping[str, str],
    payload: Dict[str, Any],
    timeout: float,
    request: InFlightRequest,
    reason: Optional[Callable[[Any], Optional[str]]] = None,
) -> Dict[str, Any]:
    """One streamed POST of ``payload`` to ``url``, never retried, its events
    assembled into the shape of an unstreamed answer (``streamed_answer``).
    ``path`` names the endpoint in error messages. A slow answer is
    ``ModelGatewayTimeout``; any other failure, including an error in the
    stream, is ``ModelGatewayError`` with the provider's reason, which
    ``reason`` reads from an error body (``error_message`` by default)."""
    reason = reason or error_message
    try:
        response = session.post(url, headers=dict(headers), json=payload, timeout=timeout, stream=True)
        if not request.started(response):
            raise ModelGatewayCancelled("cancelled while waiting for the model")
        if response.status_code != 200:
            try:
                why = reason(response.json())
            except ValueError:
                why = None
            raise ModelGatewayError(f"{provider} answered {response.status_code}" + (f": {why}" if why else ""))
        body = streamed_answer(provider, response.iter_lines(), path)
    except requests.Timeout:
        raise ModelGatewayTimeout(f"{provider} did not answer within {timeout:g} seconds") from None
    except requests.RequestException as exc:
        raise ModelGatewayError(f"{provider} could not be reached ({type(exc).__name__})") from None
    why = reason(body)
    if why:
        raise ModelGatewayError(f"{provider} failed: {why}")
    return body


def streamed_answer(provider: str, lines: Iterable[bytes], path: str) -> Dict[str, Any]:
    """The server-sent events of a streamed chat completion, assembled into
    the shape of an unstreamed answer: the deltas' text joined into one
    message, the last finish reason, and the model, provider, usage and any
    error the chunks carry. A top-level ``{"type": "usage", ...}`` event,
    which some providers send last, adds its fields, e.g. ``cost``, to the
    usage. Tool calls and reasoning details, which come in pieces too, are put
    together in the message where there are any. Comment lines (keep-alives)
    and blank lines are skipped."""
    choice: Dict[str, Any] = {"message": {"content": ""}}
    answer: Dict[str, Any] = {"choices": [choice], "_stream_complete": False}
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        data = line[len(b"data:"):].strip()
        if data == b"[DONE]":
            answer["_stream_complete"] = True
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            chunk = None
        if not isinstance(chunk, dict):
            raise ModelGatewayError(f"{provider} answered POST {path} with invalid JSON")
        if chunk.get("type") == "usage":  # a usage event rather than a chunk
            usage = {key: value for key, value in chunk.items() if key not in ("type", "usage")}
            if isinstance(chunk.get("usage"), dict):
                usage.update(chunk["usage"])
            answer["usage"] = {**(answer.get("usage") or {}), **usage}
            continue
        for key in ("id", "model", "provider", "usage", "error"):
            if chunk.get(key):
                answer[key] = chunk[key]
        choices = chunk.get("choices")
        delta_choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        delta = delta_choice.get("delta") or {}
        content = delta.get("content")
        if isinstance(content, str):
            choice["message"]["content"] += content
        if isinstance(delta.get("tool_calls"), list):
            _add_tool_calls(choice["message"].setdefault("tool_calls", []), delta["tool_calls"])
        if isinstance(delta.get("reasoning_details"), list):
            _add_reasoning(choice["message"].setdefault("reasoning_details", []), delta["reasoning_details"])
        if isinstance(delta.get("annotations"), list):  # web search's url_citation sources
            choice["message"].setdefault("annotations", []).extend(delta["annotations"])
        for key in ("finish_reason", "error"):
            if delta_choice.get(key):
                choice[key] = delta_choice[key]
    return answer


def _add_tool_calls(calls: List[Dict[str, Any]], pieces: List[Any]) -> None:
    """Add one chunk's tool call pieces to ``calls``. A call's first piece
    carries its id and name; the next ones, with the same ``index``, carry
    more of its arguments' JSON text."""
    for piece in pieces:
        if not isinstance(piece, dict):
            continue
        index = piece.get("index")
        call = next((call for call in calls if index is not None and call["index"] == index), None)
        if call is None:
            call = {"index": index, "id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            calls.append(call)
        if piece.get("id"):
            call["id"] = str(piece["id"])
        function = piece.get("function")
        if isinstance(function, dict):
            if function.get("name"):
                call["function"]["name"] = str(function["name"])
            if isinstance(function.get("arguments"), str):
                call["function"]["arguments"] += function["arguments"]


def _add_reasoning(details: List[Dict[str, Any]], pieces: List[Any]) -> None:
    """Add one chunk's reasoning details to ``details``, joining the pieces
    of one text or summary; its signature comes with the last of them."""
    joined = {"reasoning.text": "text", "reasoning.summary": "summary"}
    for piece in pieces:
        if not isinstance(piece, dict):
            continue
        last = details[-1] if details else None
        text = joined.get(piece.get("type"))
        if text and last and (last.get("type"), last.get("index")) == (piece.get("type"), piece.get("index")):
            together = (last.get(text) or "") + (piece.get(text) or "")
            last.update({key: value for key, value in piece.items() if value is not None})
            last[text] = together
        else:
            details.append(dict(piece))


def error_message(body: Any) -> Optional[str]:
    """The reason in ``{"error": {"message": ...}}`` (or a bare ``error``),
    if any."""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "unknown error")
    if error:
        return str(error)
    return None


def answer_output(provider: str, model_id: str, body: Dict[str, Any]) -> str:
    """The text of an assembled answer. A choice that carries an error (a
    model failing mid-answer) or no text, e.g. when reasoning used up every
    token, is a failure."""
    choices = body.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    reason = error_message(choice)
    if reason:
        raise ModelGatewayError(f"{provider} failed: {reason}")
    output = (choice.get("message") or {}).get("content")
    if not isinstance(output, str) or not output:
        finish = choice.get("finish_reason")
        raise ModelGatewayError(f"{model_id} gave no output" + (f" (finish reason: {finish})" if finish else ""))
    return output


def token_count(value: Any) -> int:
    """A token count from a provider's usage, or 0 if missing or malformed."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def price(pricing: Mapping[str, Any], key: str) -> Decimal:
    """A USD amount from a provider's pricing or usage, or 0 if missing or
    malformed."""
    try:
        return Decimal(str(pricing.get(key, "0")))
    except InvalidOperation:
        return Decimal(0)
