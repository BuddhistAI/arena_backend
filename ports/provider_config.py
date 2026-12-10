"""The inference providers configured besides OpenRouter (ADR 0005), read
from one JSON value: ``ARENA_MODEL_PROVIDERS`` (see ``env.example``).

The value is a list of providers. Each one names how to reach its streamed,
OpenAI-style chat endpoint and the models it offers::

    [{"name": "Monlam",
      "base_url": "https://api-v1.monlamai.studio",
      "chat_path": "/api/v1/ai/chat/stream",
      "key_variable": "MONLAM_API_KEY",
      "key_header": "X-API-Key",
      "key_prefix": "",
      "model_field": "model_name",
      "extra_body": {},
      "models": [{"id": "monlam/melong-2.8",
                  "model_name": "melong-2.8",
                  "display_name": "Monlam Melong 2.8",
                  "prompt_price_per_million": "0.80",
                  "completion_price_per_million": "2.16",
                  "released_at": "2026-10-01"}]}]

``key_prefix`` (default empty) goes before the key in its header, e.g.
``"Bearer "``; ``extra_body`` (default none) is merged into every request
body. The key itself is never in the config, only the name of the
environment variable that holds it.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Tuple

from ports.model_gateway import GatewayModel

TOKENS_PER_MILLION = Decimal(1_000_000)


class ProviderConfigError(ValueError):
    """``ARENA_MODEL_PROVIDERS`` cannot be read."""


@dataclass(frozen=True)
class ConfiguredModel:
    """A model a configured provider offers.

    Attributes:
        id: The Arena id, e.g. ``monlam/melong-2.8``; what the Arena stores.
        model_name: The provider's own name for it, e.g. ``melong-2.8``.
        display_name: Its name in the model lists, e.g. ``Monlam Melong 2.8``.
        prompt_price: USD per prompt token.
        completion_price: USD per completion token.
        released_at: Its release date, for list order (naive UTC).
    """

    id: str
    model_name: str
    display_name: str
    prompt_price: Decimal
    completion_price: Decimal
    released_at: datetime


@dataclass(frozen=True)
class ProviderConfig:
    """An inference provider with a streamed, OpenAI-style chat endpoint."""

    name: str
    base_url: str
    chat_path: str
    key_variable: str
    key_header: str
    model_field: str
    models: Tuple[ConfiguredModel, ...]
    key_prefix: str = ""
    extra_body: Mapping[str, Any] = field(default_factory=dict)

    def gateway_models(self) -> List[GatewayModel]:
        """Its models as the model lists show them: text in, text out."""
        return [
            GatewayModel(
                id=model.id,
                name=model.display_name,
                input_modalities=("text",),
                output_modalities=("text",),
                prompt_price=model.prompt_price,
                completion_price=model.completion_price,
                released_at=model.released_at,
                provider=self.name,
            )
            for model in self.models
        ]


def parse_provider_config(raw: str) -> List[ProviderConfig]:
    """The providers in ``ARENA_MODEL_PROVIDERS``'s value; none if it is
    empty. Raises ``ProviderConfigError``."""
    if not raw.strip():
        return []
    try:
        entries = json.loads(raw)
    except ValueError:
        raise ProviderConfigError("ARENA_MODEL_PROVIDERS is not valid JSON") from None
    return [_provider(entry) for entry in entries]


def _provider(entry: Dict[str, Any]) -> ProviderConfig:
    return ProviderConfig(
        name=entry["name"],
        base_url=entry["base_url"].rstrip("/"),
        chat_path=entry["chat_path"],
        key_variable=entry["key_variable"],
        key_header=entry["key_header"],
        key_prefix=entry.get("key_prefix") or "",
        model_field=entry["model_field"],
        extra_body=dict(entry.get("extra_body") or {}),
        models=tuple(_model(model) for model in entry["models"]),
    )


def _model(entry: Dict[str, Any]) -> ConfiguredModel:
    return ConfiguredModel(
        id=entry["id"],
        model_name=entry["model_name"],
        display_name=entry["display_name"],
        prompt_price=Decimal(str(entry["prompt_price_per_million"])) / TOKENS_PER_MILLION,
        completion_price=Decimal(str(entry["completion_price_per_million"])) / TOKENS_PER_MILLION,
        released_at=datetime.fromisoformat(entry["released_at"]),
    )
