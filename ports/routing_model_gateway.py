"""The model gateway production uses: OpenRouter plus the inference providers
configured besides it in ``ARENA_MODEL_PROVIDERS`` (ADR 0005).

- ``list_models`` is OpenRouter's live list plus every configured model of
  every provider that has a key.
- ``complete`` sends a call to the provider whose config lists the id, and
  any other id to OpenRouter, so the Arena stores only the id.

``RoutingModelGateway.from_env`` builds it from the environment: OpenRouter
from ``OPENROUTER_*`` (see ``ports.openrouter_model_gateway``), and one
``StreamedChatModelGateway`` per configured provider. A provider whose key
variable is not set, OpenRouter included, is a ``KeylessProvider``: its
models are left out (the log warns once) and a call to one fails like any
gateway error. With no key at all it raises ``ModelGatewayNotConfigured``.
A configured Arena id with a prefix OpenRouter uses is a config error at
startup; if OpenRouter starts using the prefix later, that model is left
out of the model list (the log says so) and the rest still lists.
``tests/test_routing_model_gateway.py`` checks it against a stand-in HTTP
session.
"""

import logging
import os
import threading
from typing import Any, List, Mapping, Optional, Sequence, Set, Union

from ports.model_gateway import (
    COMPLETION_TIMEOUT_SECONDS,
    Completion,
    GatewayModel,
    NOT_CONFIGURED,
    OPENROUTER,
    GenerationSettings,
    ModelGateway,
    ModelGatewayError,
    ModelGatewayNotConfigured,
    SpeechModel,
    Tool,
    Turn,
)
from ports.openrouter_model_gateway import KEY_VARIABLE as OPENROUTER_KEY_VARIABLE
from ports.openrouter_model_gateway import OpenRouterModelGateway
from ports.provider_config import (
    VARIABLE,
    ProviderConfig,
    ProviderConfigError,
    check_against_openrouter,
    openrouter_collisions,
    parse_provider_config,
)
from ports.streamed_chat_model_gateway import StreamedChatModelGateway

logger = logging.getLogger(__name__)


def _completion_timeout(environ: Mapping[str, str]) -> int:
    """An operator deadline below the existing AI/human stale-job thresholds."""
    try:
        seconds = int(environ.get("ARENA_COMPLETION_TIMEOUT_SECONDS", str(COMPLETION_TIMEOUT_SECONDS)))
        if not 30 <= seconds <= 300:
            raise ValueError()
        return seconds
    except (ValueError, TypeError):
        raise ProviderConfigError("ARENA_COMPLETION_TIMEOUT_SECONDS must be an integer between 30 and 300.") from None


class KeylessProvider:
    """Stands in for an inference provider whose key variable is not set: it
    lists no models, and a call to one of its models (any model, for
    OpenRouter) fails like any other gateway error."""

    def __init__(self, name: str, key_variable: str, model_ids: Sequence[str] = ()) -> None:
        self.name = name
        self.key_variable = key_variable
        self._model_ids = frozenset(model_ids)

    def __repr__(self) -> str:
        return f"KeylessProvider(name={self.name!r}, key_variable={self.key_variable!r})"

    def offers(self, model_id: str) -> bool:
        return model_id in self._model_ids

    def list_models(self) -> List[GatewayModel]:
        return []

    def complete(
        self,
        model_id: str,
        system: str,
        user: str,
        settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        raise ModelGatewayError(f"{self.name} cannot be called for {model_id}: {self.key_variable} is not set")

    def complete_turn(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, Any]],
        settings: GenerationSettings,
        tools: Sequence[Tool],
        may_call_tools: bool = True,
        cancel: Optional[threading.Event] = None,
    ) -> Turn:
        raise ModelGatewayError(f"{self.name} cannot be called for {model_id}: {self.key_variable} is not set")

    def list_speech_models(self) -> List[SpeechModel]:
        return []

    def transcribe(self, model_id: str, *args: Any, **options: Any) -> Completion:
        raise ModelGatewayError(f"{self.name} cannot be called for {model_id}: {self.key_variable} is not set")

    read_image = transcribe


class RoutingModelGateway:
    def __init__(
        self,
        openrouter: Union[ModelGateway, KeylessProvider],
        providers: Sequence[Union[StreamedChatModelGateway, KeylessProvider]] = (),
        config: Sequence[ProviderConfig] = (),
    ) -> None:
        self.openrouter = openrouter
        self.providers = list(providers)
        self.config = list(config)
        self._logged_collisions: Set[str] = set()

    def __repr__(self) -> str:
        return f"RoutingModelGateway(openrouter={self.openrouter!r}, providers={self.providers!r})"

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None, **options: Any) -> "RoutingModelGateway":
        """Configured from ``environ`` (the process environment by default);
        ``options`` go to every provider's gateway (``session``,
        ``completion_timeout``). A provider whose key variable is not set,
        OpenRouter included, is left out with a warning in the log.

        Raises:
            ModelGatewayNotConfigured: No inference provider has a key.
            ProviderConfigError: Provider configuration or completion timeout is malformed.
        """
        environ = os.environ if environ is None else environ
        if "completion_timeout" not in options:
            # Explicit constructor options remain available to deterministic
            # tests; the production factory uses this bounded operator setting.
            options["completion_timeout"] = _completion_timeout(environ)
        providers = parse_provider_config(environ.get(VARIABLE) or "")
        try:
            openrouter: Union[ModelGateway, KeylessProvider] = OpenRouterModelGateway.from_env(environ, **options)
        except ModelGatewayNotConfigured:
            logger.warning("%s's models are left out: %s is not set", OPENROUTER, OPENROUTER_KEY_VARIABLE)
            openrouter = KeylessProvider(OPENROUTER, OPENROUTER_KEY_VARIABLE)
        configured = [_gateway(provider, environ, options) for provider in providers]
        if all(isinstance(gateway, KeylessProvider) for gateway in [openrouter, *configured]):
            raise ModelGatewayNotConfigured(NOT_CONFIGURED)
        routing = cls(openrouter, configured, providers)
        routing._check_against_openrouter()
        return routing

    def _check_against_openrouter(self) -> None:
        """Refuse a configured Arena id with a prefix OpenRouter uses. If
        OpenRouter cannot be asked now, the check waits for the first
        listing (the log says so)."""
        if not self.config or isinstance(self.openrouter, KeylessProvider):
            return
        try:
            models = self.openrouter.list_models()
        except ModelGatewayError as exc:
            logger.warning(
                "%s not yet checked against OpenRouter's model list (%s); every listing checks it",
                VARIABLE,
                exc,
            )
            return
        check_against_openrouter(self.config, (model.id for model in models))

    def list_models(self) -> List[GatewayModel]:
        """OpenRouter's live list, then every configured model of every
        provider with a key. Raises ``ModelGatewayError`` if OpenRouter
        cannot be asked. A configured model whose Arena id has a prefix
        OpenRouter now uses is left out, and the log says so (once per
        model), so the rest of the list still answers."""
        models = self.openrouter.list_models()
        clashing = set()
        for collision in openrouter_collisions(self.config, (model.id for model in models)):
            clashing.add(collision.model_id)
            if collision.model_id not in self._logged_collisions:
                self._logged_collisions.add(collision.model_id)
                logger.error("%s; it is left out of the model list", collision)
        for provider in self.providers:
            models += [model for model in provider.list_models() if model.id not in clashing]
        return models

    def complete(
        self,
        model_id: str,
        system: str,
        user: str,
        settings: GenerationSettings,
        cancel: Optional[threading.Event] = None,
    ) -> Completion:
        """See ``ModelGateway.complete``: asked of the provider whose config
        lists ``model_id``, or else of OpenRouter."""
        return self._provider_of(model_id).complete(model_id, system, user, settings, cancel)

    def complete_turn(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, Any]],
        settings: GenerationSettings,
        tools: Sequence[Tool],
        may_call_tools: bool = True,
        cancel: Optional[threading.Event] = None,
    ) -> Turn:
        """See ``ModelGateway.complete_turn``; routed like ``complete``."""
        return self._provider_of(model_id).complete_turn(
            model_id, messages, settings, tools, may_call_tools, cancel
        )

    def list_speech_models(self) -> List[SpeechModel]:
        """Recordings and images go to OpenRouter only."""
        return self.openrouter.list_speech_models()

    def transcribe(self, model_id: str, *args: Any, **options: Any) -> Completion:
        return self.openrouter.transcribe(model_id, *args, **options)

    def read_image(self, model_id: str, *args: Any, **options: Any) -> Completion:
        return self.openrouter.read_image(model_id, *args, **options)

    def _provider_of(self, model_id: str) -> Union[ModelGateway, StreamedChatModelGateway, KeylessProvider]:
        return next((provider for provider in self.providers if provider.offers(model_id)), self.openrouter)


def _gateway(
    provider: ProviderConfig, environ: Mapping[str, str], options: Mapping[str, Any]
) -> Union[StreamedChatModelGateway, KeylessProvider]:
    """The provider's gateway, or a ``KeylessProvider`` (with a warning in
    the log) if its key variable is not set."""
    api_key = environ.get(provider.key_variable)
    if not api_key:
        logger.warning("%s's models are left out: %s is not set", provider.name, provider.key_variable)
        return KeylessProvider(provider.name, provider.key_variable, [model.id for model in provider.models])
    return StreamedChatModelGateway(provider, api_key=api_key, **options)
