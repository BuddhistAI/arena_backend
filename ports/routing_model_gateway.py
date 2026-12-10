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
A configured Arena id that OpenRouter also lists is a config error.
``tests/test_routing_model_gateway.py`` checks it against a stand-in HTTP
session.
"""

import logging
import os
import threading
from typing import Any, List, Mapping, Optional, Sequence, Union

from ports.model_gateway import (
    Completion,
    GatewayModel,
    NOT_CONFIGURED,
    GenerationSettings,
    ModelGateway,
    ModelGatewayError,
    ModelGatewayNotConfigured,
)
from ports.openrouter_model_gateway import KEY_VARIABLE as OPENROUTER_KEY_VARIABLE
from ports.openrouter_model_gateway import OpenRouterModelGateway
from ports.provider_config import (
    ArenaIdCollision,
    ProviderConfig,
    check_against_openrouter,
    parse_provider_config,
)
from ports.streamed_chat_model_gateway import StreamedChatModelGateway

PROVIDERS_VARIABLE = "ARENA_MODEL_PROVIDERS"

logger = logging.getLogger(__name__)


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
            ProviderConfigError: ``ARENA_MODEL_PROVIDERS`` is malformed.
        """
        environ = os.environ if environ is None else environ
        providers = parse_provider_config(environ.get(PROVIDERS_VARIABLE) or "")
        try:
            openrouter: Union[ModelGateway, KeylessProvider] = OpenRouterModelGateway.from_env(environ, **options)
        except ModelGatewayNotConfigured:
            logger.warning("OpenRouter's models are left out: %s is not set", OPENROUTER_KEY_VARIABLE)
            openrouter = KeylessProvider("OpenRouter", OPENROUTER_KEY_VARIABLE)
        configured = [_gateway(provider, environ, options) for provider in providers]
        if all(isinstance(gateway, KeylessProvider) for gateway in [openrouter, *configured]):
            raise ModelGatewayNotConfigured(NOT_CONFIGURED)
        routing = cls(openrouter, configured, providers)
        routing._check_against_openrouter()
        return routing

    def _check_against_openrouter(self) -> None:
        """Refuse a configured Arena id that OpenRouter also lists. If
        OpenRouter cannot be asked now, the check waits for the first
        listing (the log says so)."""
        if not self.config or isinstance(self.openrouter, KeylessProvider):
            return
        try:
            self.list_models()
        except ArenaIdCollision:
            raise
        except ModelGatewayError as exc:
            logger.warning(
                "%s not yet checked against OpenRouter's model list (%s); every listing checks it",
                PROVIDERS_VARIABLE,
                exc,
            )

    def list_models(self) -> List[GatewayModel]:
        """OpenRouter's live list, then every configured model of every
        provider with a key. Raises ``ModelGatewayError`` if OpenRouter
        cannot be asked, and ``ArenaIdCollision`` (a ``ModelGatewayError``)
        if it lists a configured Arena id."""
        models = self.openrouter.list_models()
        check_against_openrouter(self.config, (model.id for model in models))
        for provider in self.providers:
            models += provider.list_models()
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
        gateway = next((provider for provider in self.providers if provider.offers(model_id)), self.openrouter)
        return gateway.complete(model_id, system, user, settings, cancel)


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
