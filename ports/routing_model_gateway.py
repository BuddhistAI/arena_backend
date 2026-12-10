"""The model gateway production uses: OpenRouter plus the inference providers
configured besides it in ``ARENA_MODEL_PROVIDERS`` (ADR 0005).

- ``list_models`` is OpenRouter's live list plus every configured model of
  every provider that has a key.
- ``complete`` sends a call to the provider whose config lists the id, and
  any other id to OpenRouter, so the Arena stores only the id.

``RoutingModelGateway.from_env`` builds it from the environment: OpenRouter
from ``OPENROUTER_*`` (see ``ports.openrouter_model_gateway``), and one
``StreamedChatModelGateway`` per configured provider whose key variable is
set. ``tests/test_routing_model_gateway.py`` checks it against a stand-in
HTTP session.
"""

import os
import threading
from typing import Any, List, Mapping, Optional, Sequence

from ports.model_gateway import (
    Completion,
    GatewayModel,
    GenerationSettings,
    ModelGateway,
)
from ports.openrouter_model_gateway import OpenRouterModelGateway
from ports.provider_config import ProviderConfig, parse_provider_config
from ports.streamed_chat_model_gateway import StreamedChatModelGateway

PROVIDERS_VARIABLE = "ARENA_MODEL_PROVIDERS"


class RoutingModelGateway:
    def __init__(self, openrouter: ModelGateway, providers: Sequence[StreamedChatModelGateway] = ()) -> None:
        self.openrouter = openrouter
        self.providers = list(providers)

    def __repr__(self) -> str:
        return f"RoutingModelGateway(openrouter={self.openrouter!r}, providers={self.providers!r})"

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None, **options: Any) -> "RoutingModelGateway":
        """Configured from ``environ`` (the process environment by default);
        ``options`` go to every provider's gateway (``session``,
        ``completion_timeout``). Raises ``ModelGatewayNotConfigured`` without
        ``OPENROUTER_API_KEY``, and ``ProviderConfigError`` for an
        unreadable ``ARENA_MODEL_PROVIDERS``."""
        environ = os.environ if environ is None else environ
        openrouter = OpenRouterModelGateway.from_env(environ, **options)
        providers = parse_provider_config(environ.get(PROVIDERS_VARIABLE) or "")
        return cls(openrouter, [gateway for gateway in (_gateway(p, environ, options) for p in providers) if gateway])

    def list_models(self) -> List[GatewayModel]:
        """OpenRouter's live list, then every configured model. Raises
        ``ModelGatewayError`` if OpenRouter cannot be asked."""
        models = self.openrouter.list_models()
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
) -> Optional[StreamedChatModelGateway]:
    """The provider's gateway, or None if its key variable is not set."""
    api_key = environ.get(provider.key_variable)
    if not api_key:
        return None
    return StreamedChatModelGateway(provider, api_key=api_key, **options)
