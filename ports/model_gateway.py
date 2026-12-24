"""Model gateway port: the Arena's one way to reach language models, through
OpenRouter (ADR 0004) and the inference providers configured besides it
(ADR 0005).

Operations:

- ``list_models()``: every model OpenRouter offers right now, plus the
  configured providers' models, each with its input and output types,
  prices, release date and provider. Filtering (text models only, no
  ``:free`` variants) is the Arena Model Pool's rule, not the gateway's.

- ``complete(model_id, system, user, settings, cancel=None)``: one system
  message (the Arena Prompt), one user message (the text) and the generation
  settings (``GENERATION_SETTINGS`` for human battles, immutable per-run
  settings and price ceilings for AI voting); the output text and its ``Usage``
  come back. One attempt, ``COMPLETION_TIMEOUT_SECONDS`` at most.
  Failure, timeout and cancellation are distinct ``ModelGatewayError``s.

- ``list_speech_models()``, ``transcribe(...)`` and ``read_image(...)``: the
  speech models, and one call that writes out a recording or a page image.
  Only OpenRouter answers these.

- ``complete_turn(model_id, messages, settings, tools, ...)``: the same for a
  conversation in which the model may call ``tools``. It makes one model
  call and gives back a ``Turn``: the model's text, or the tool calls the
  caller must answer before asking again (``service.script_tool``). Only
  models with ``supports_tools`` take it.

In production ``get_model_gateway`` returns ``RoutingModelGateway``,
configured from the environment: it sends each call to the configured
provider that lists the id, and any other id to OpenRouter. A provider
without a key (OpenRouter included) is left out; with no key at all it
raises ``ModelGatewayNotConfigured``, which ``main.py`` answers with 503,
so the backend starts and everything else keeps working. A malformed
``ARENA_MODEL_PROVIDERS`` raises ``ProviderConfigError`` at startup instead,
which stops the backend. Tests override the dependency with
``InMemoryModelGateway``.
"""

import threading
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple, Union

FREE_VARIANT_SUFFIX = ":free"

# The provider name of the models OpenRouter serves.
OPENROUTER = "OpenRouter"


@dataclass(frozen=True)
class GatewayModel:
    """A model as its inference provider lists it: OpenRouter, or a provider
    configured besides it (ADR 0005).

    Attributes:
        id: The model's Arena id: OpenRouter's model id, e.g.
            ``anthropic/claude-sonnet-4.5``, or a configured one, e.g.
            ``monlam/melong-2.8``.
        name: Its display name, e.g. ``Anthropic: Claude Sonnet 4.5``.
        input_modalities: What the model takes, e.g. ``("text", "image")``.
        output_modalities: What the model returns, e.g. ``("text",)``.
        prompt_price: USD per prompt token.
        completion_price: USD per completion token.
        released_at: When OpenRouter added the model, or its configured
            release date (naive UTC).
        provider: The inference provider that serves it: ``OpenRouter``, or
            a configured provider's name, e.g. ``Monlam``.
        supports_tools: Whether the model can call tools (``complete_turn``).
        specialist_languages: Language codes a configured provider's model
            is built for, e.g. ``("bo",)`` for Monlam Melong; model
            suggestions offer it as a specialist for them.
    """

    id: str
    name: str
    input_modalities: Tuple[str, ...]
    output_modalities: Tuple[str, ...]
    prompt_price: Decimal
    completion_price: Decimal
    released_at: datetime
    provider: str = OPENROUTER
    supports_tools: bool = False
    context_length: Optional[int] = None
    specialist_languages: Tuple[str, ...] = ()

    @property
    def is_free_variant(self) -> bool:
        """Whether this is a rate-limited ``:free`` variant of a model."""
        return self.id.endswith(FREE_VARIANT_SUFFIX)

    @property
    def is_text_model(self) -> bool:
        """Whether the model takes text and returns text only."""
        return "text" in self.input_modalities and tuple(self.output_modalities) == ("text",)


@dataclass(frozen=True)
class GenerationSettings:
    """How a model generates. ``reasoning_effort`` None leaves it at the
    model's default. Optional price ceilings are USD per token and require an
    adapter that can enforce them before inference. Both ceilings must be set
    together; fixed per-request charges are disallowed for capped requests.
    Legacy human battles leave these fields unset.
    """

    temperature: float
    max_tokens: int
    exclude_reasoning: bool
    reasoning_effort: Optional[str] = None
    reasoning_enabled: Optional[bool] = None
    max_prompt_price: Optional[Decimal] = None
    max_completion_price: Optional[Decimal] = None
    # Let the model search the web first (OpenRouter's beta
    # ``openrouter:web_search`` server tool). Other providers ignore it.
    web_search: bool = False


GENERATION_SETTINGS = GenerationSettings(temperature=0, max_tokens=4096, exclude_reasoning=True)
"""The one set of generation settings of the Arena: every model, both sides
of every Battle, and Try prompt. ``require_parameters`` is never sent, so
OpenRouter drops a setting a model does not support."""


COMPLETION_TIMEOUT_SECONDS = 120
"""How long one ``complete`` call may take before ``ModelGatewayTimeout``.
There are no retries."""


@dataclass(frozen=True)
class Usage:
    """What one completion used, as its inference provider accounted it.

    Attributes:
        prompt_tokens: Tokens read.
        completion_tokens: Tokens written (reasoning tokens included).
        cost_usd: What the call cost, in USD: as OpenRouter or a configured
            provider reported it, or else at the configured prices.
        served_model: The model that actually answered, e.g. a dated snapshot.
        provider: The provider OpenRouter routed the call to, e.g.
            ``OpenAI``, or the configured provider's name, e.g. ``Monlam``.
    """

    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    served_model: str
    provider: str
    finish_reason: Optional[str] = None
    reasoning_tokens: Optional[int] = None
    generation_id: Optional[str] = None


@dataclass(frozen=True)
class Citation:
    """A web page a model's answer cites, from its web search."""

    url: str
    title: str = ""


@dataclass(frozen=True)
class Completion:
    """A model's answer: the output text, its usage, and the web pages it
    cites where it searched the web."""

    output: str
    usage: Usage
    citations: Tuple[Citation, ...] = ()


@dataclass(frozen=True)
class Tool:
    """A tool a model may call. ``parameters`` is the JSON Schema of its
    arguments."""

    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class ToolCall:
    """A model's request to run a tool. ``arguments`` is the JSON text the
    model wrote, unchecked: it may be malformed."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Turn:
    """One model call in a conversation with tools.

    Attributes:
        output: The model's text. With ``tool_calls`` it is a remark on the
            way, not the answer.
        tool_calls: The tools to run before asking the model again; empty
            when ``output`` is the answer.
        usage: What this one call used.
        message: The model's message as the provider must get it back in
            the next turn, before the tools' results.
        citations: The web pages this call's web search found and cited.
    """

    output: str
    tool_calls: Tuple[ToolCall, ...]
    usage: Usage
    message: Mapping[str, Any] = field(repr=False)
    citations: Tuple["Citation", ...] = ()


def tool_result(call: ToolCall, content: str) -> Dict[str, Any]:
    """The message that answers ``call`` in the next turn."""
    return {"role": "tool", "tool_call_id": call.id, "content": content}


@dataclass(frozen=True)
class CompletionCall:
    """One ``complete`` call, as the fake records it."""

    model_id: str
    system: str
    user: str
    settings: GenerationSettings


@dataclass(frozen=True)
class TurnCall:
    """One ``complete_turn`` call, as the fake records it."""

    model_id: str
    messages: Tuple[Mapping[str, Any], ...]
    settings: GenerationSettings
    tools: Tuple[Tool, ...]
    may_call_tools: bool


@dataclass(frozen=True)
class SpeechModel:
    """A model that writes out recordings. It is priced by the second or by
    the token; the prices of the other way are zero."""

    id: str
    name: str
    second_price: Decimal = Decimal(0)
    prompt_price: Decimal = Decimal(0)
    completion_price: Decimal = Decimal(0)


class ModelGatewayError(Exception):
    """The gateway could not answer (an inference provider's outage, a bad
    response, a provider without a key, ...)."""


class ModelGatewayNoVisibleAnswer(ModelGatewayError):
    """A completed, billed response with no visible text, not a transport error.

    Callers still receive a typed exception. Human battle generation and AI
    evaluations with an explicit candidate-outcome policy retain the actual
    empty completion as a votable outcome. Other callers may treat it as a
    failure. No fallback text or unreported billing is supplied here.
    """
    def __init__(self, completion: Completion):
        self.completion = completion
        super().__init__(f"{completion.usage.served_model} gave no output")


class ModelGatewayTimeout(ModelGatewayError):
    """The model did not answer within ``COMPLETION_TIMEOUT_SECONDS``."""


class ModelGatewayCancelled(ModelGatewayError):
    """The caller cancelled the call before the model answered."""


NOT_CONFIGURED = (
    "no inference provider configured (neither OPENROUTER_API_KEY nor any key variable named in "
    "ARENA_MODEL_PROVIDERS is set)"
)


class ModelGatewayNotConfigured(RuntimeError):
    """No inference provider has a key (neither ``OPENROUTER_API_KEY`` nor a
    configured provider's), so the Arena cannot reach models."""


class ModelGateway(Protocol):
    def list_models(self) -> List[GatewayModel]:
        """Every model OpenRouter lists now, plus the configured providers'.
        Raises ``ModelGatewayError``."""

    def complete(
        self,
        model_id: str,
        system: str,
        user: str,
        settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        """``model_id``'s answer to ``user`` under the ``system`` message.

        Safe to call from several threads at once. Makes one attempt (no
        retries) and gives up after ``COMPLETION_TIMEOUT_SECONDS``.

        Args:
            cancel: Set it from another thread to stop waiting for the
                model, e.g. when the other side of a Battle has failed.

        Raises:
            ModelGatewayTimeout: No answer within ``COMPLETION_TIMEOUT_SECONDS``.
            ModelGatewayCancelled: ``cancel`` was set before the answer came.
            ModelGatewayError: Any other failure.
        """

    def complete_turn(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, Any]],
        settings: GenerationSettings,
        tools: Sequence[Tool],
        may_call_tools: bool = True,
        cancel: Optional[threading.Event] = None,
    ) -> Turn:
        """``model_id``'s next turn in a conversation with ``tools``: one
        call, under the same rules and errors as ``complete``.

        Args:
            messages: The conversation so far: the system and the user
                message, then each earlier turn's ``message`` followed by a
                ``tool_result`` for every one of its tool calls.
            may_call_tools: False tells the model to answer now. ``tools``
                are still sent, since the conversation refers to them.
        """


    def list_speech_models(self) -> List[SpeechModel]:
        """The models that write out recordings and whose price is known.
        Raises ``ModelGatewayError``."""

    def transcribe(
        self, model_id: str, audio: bytes, audio_format: str, language: Optional[str] = None,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        """The words of one recording. ``audio_format`` is e.g. ``mp3``;
        ``language`` is an ISO 639-1 code that the model may not know. One
        attempt, with the errors of ``complete``."""

    def read_image(
        self, model_id: str, prompt: str, image: bytes, content_type: str, settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        """``model_id``'s answer to ``prompt`` about one image; otherwise as
        ``complete``."""


_HANG = "hang"


class InMemoryModelGateway:
    """Fake for tests.

    ``models`` is what ``list_models`` returns; ``fail_next(n)`` makes the
    next n ``list_models`` calls raise ``ModelGatewayError``.

    ``complete`` answers as ``script`` says per model id, and records every
    call in ``calls`` and every cancelled call's model id in ``cancelled``.
    Safe to call from several threads at once.
    """

    HANG_LIMIT_SECONDS = 5.0
    """How long a hanging model waits for ``cancel`` before it times out, so
    a test that forgets to cancel fails instead of hanging."""

    def __init__(self, models: Sequence[GatewayModel] = ()) -> None:
        self.models: List[GatewayModel] = list(models)
        self.speech_models: List[SpeechModel] = []
        self.media_calls: List[Dict[str, Any]] = []
        self.calls: List[CompletionCall] = []
        self.turn_calls: List[TurnCall] = []
        self.cancelled: List[str] = []
        self._scripts: Dict[str, Union[Completion, ModelGatewayError, str]] = {}
        self._turns: Dict[str, List[Union[Turn, ModelGatewayError]]] = {}
        self._lock = threading.Lock()
        self._failures_left = 0
        self._failure_message = ""

    def fail_next(self, n: int, message: str = "simulated OpenRouter failure") -> None:
        self._failures_left = n
        self._failure_message = message

    def _maybe_fail(self) -> None:
        if self._failures_left > 0:
            self._failures_left -= 1
            raise ModelGatewayError(self._failure_message)

    def list_models(self) -> List[GatewayModel]:
        self._maybe_fail()
        return list(self.models)

    def script(
        self,
        model_id: str,
        *,
        output: Optional[str] = None,
        usage: Optional[Usage] = None,
        citations: Tuple[Citation, ...] = (),
        fail: Optional[str] = None,
        timeout: bool = False,
        hang: bool = False,
    ) -> None:
        """Say how ``model_id`` answers ``complete`` from now on; exactly one of:

        Args:
            output: Answer with this text, and ``usage`` (or a default usage)
                and ``citations``.
            fail: Raise ``ModelGatewayError(fail)``.
            timeout: Raise ``ModelGatewayTimeout`` at once.
            hang: Answer nothing until the call's ``cancel`` is set, then raise
                ``ModelGatewayCancelled``.

        A model with no script answers ``"<model_id> translation of: <user>"``.
        """
        if sum((output is not None, fail is not None, timeout, hang)) != 1:
            raise ValueError("script exactly one of output, fail, timeout or hang")
        if hang:
            scripted: Union[Completion, ModelGatewayError, str] = _HANG
        elif timeout:
            scripted = ModelGatewayTimeout(f"{model_id} did not answer in time")
        elif fail is not None:
            scripted = ModelGatewayError(fail)
        else:
            scripted = Completion(output=output, usage=usage or _default_completion(model_id, "").usage,
                                  citations=citations)
        with self._lock:
            self._scripts[model_id] = scripted

    def complete(
        self,
        model_id: str,
        system: str,
        user: str,
        settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        with self._lock:
            self.calls.append(CompletionCall(model_id=model_id, system=system, user=user, settings=settings))
            scripted = self._scripts.get(model_id) or _default_completion(model_id, user)
        if scripted is _HANG:
            if cancel is None or not cancel.wait(self.HANG_LIMIT_SECONDS):
                raise ModelGatewayTimeout(f"{model_id} hung and was never cancelled")
        if cancel is not None and cancel.is_set():
            with self._lock:
                self.cancelled.append(model_id)
            raise ModelGatewayCancelled(f"{model_id}: cancelled")
        if isinstance(scripted, ModelGatewayError):
            raise type(scripted)(*scripted.args)
        return scripted

    def list_speech_models(self) -> List[SpeechModel]:
        self._maybe_fail()
        return list(self.speech_models)

    def transcribe(self, model_id, audio, audio_format, language=None, cancel=None) -> Completion:
        """Scripted like ``complete``; ``media_calls`` records the call."""
        with self._lock:
            self.media_calls.append(dict(model_id=model_id, data=audio, format=audio_format, language=language))
        return self.complete(model_id, "", "a recording", GENERATION_SETTINGS, cancel)

    def read_image(self, model_id, prompt, image, content_type, settings, cancel=None) -> Completion:
        with self._lock:
            self.media_calls.append(dict(model_id=model_id, data=image, format=content_type, prompt=prompt))
        return self.complete(model_id, "", "an image", settings, cancel)

    def script_turns(self, model_id: str, *turns: Union[Turn, ModelGatewayError]) -> None:
        """Say how ``model_id`` answers its next ``complete_turn`` calls, one
        after the other. With none left it answers as ``complete`` would."""
        with self._lock:
            self._turns[model_id] = list(turns)

    def complete_turn(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, Any]],
        settings: GenerationSettings,
        tools: Sequence[Tool],
        may_call_tools: bool = True,
        cancel: Optional[threading.Event] = None,
    ) -> Turn:
        with self._lock:
            self.turn_calls.append(TurnCall(model_id, tuple(messages), settings, tuple(tools), may_call_tools))
            scripted = self._turns[model_id].pop(0) if self._turns.get(model_id) else None
        if isinstance(scripted, ModelGatewayError):
            raise scripted
        if scripted is not None:
            return scripted
        completion = self.complete(model_id, messages[0]["content"], messages[1]["content"], settings, cancel)
        return Turn(completion.output, (), completion.usage, {"role": "assistant", "content": completion.output})


def _default_completion(model_id: str, user: str) -> Completion:
    """What a model the fake has no script for answers."""
    return Completion(
        output=f"{model_id} translation of: {user}",
        usage=Usage(
            prompt_tokens=10,
            completion_tokens=10,
            cost_usd=Decimal("0.0001"),
            served_model=model_id,
            provider="Fake",
        ),
    )


@lru_cache()
def _model_gateway_from_env() -> ModelGateway:
    from ports.routing_model_gateway import RoutingModelGateway

    return RoutingModelGateway.from_env()


def get_model_gateway() -> ModelGateway:
    """FastAPI dependency for the model gateway port: OpenRouter plus the
    inference providers configured in ``ARENA_MODEL_PROVIDERS``, read once.
    Raises ``ModelGatewayNotConfigured`` when no inference provider has a
    key, and ``ProviderConfigError`` for a malformed config."""
    return _model_gateway_from_env()


def get_model_gateway_lazily():
    """For workflows which need inference only for voting, not script scoring."""
    return get_model_gateway
