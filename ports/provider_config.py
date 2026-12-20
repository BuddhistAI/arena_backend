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
                  "released_at": "2026-12-01",
                  "specialist_languages": ["bo"]}]}]

(Melong's ``released_at`` is a placeholder until the release check with a
real Monlam key confirms it.) ``key_prefix`` (default empty) goes before
the key in its header, e.g. ``"Bearer "``; ``extra_body`` (default none) is
merged into every request body, but may not set the fields the Arena sets
itself (``messages``, ``temperature``, ``max_tokens`` and the model field).
An Arena id must start with a prefix (its part before the first ``/``) that
no id in OpenRouter's live list starts with. The key itself is never in
the config, only the name of the environment variable that holds it.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, List, Mapping, Sequence, Tuple

from ports.model_gateway import GatewayModel

VARIABLE = "ARENA_MODEL_PROVIDERS"

TOKENS_PER_MILLION = Decimal(1_000_000)

# The request fields the Arena sets in every call, besides the provider's
# model field; ``extra_body`` may not set them.
ARENA_REQUEST_FIELDS = frozenset({"messages", "temperature", "max_tokens"})


class ProviderConfigError(ValueError):
    """``ARENA_MODEL_PROVIDERS`` is malformed. Raised when the gateway is
    first built, at startup, so the backend does not start."""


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
        specialist_languages: Optional language codes it is built for,
            e.g. ``["bo"]``; model suggestions offer it as a specialist.
    """

    id: str
    model_name: str
    display_name: str
    prompt_price: Decimal
    completion_price: Decimal
    released_at: datetime
    specialist_languages: Tuple[str, ...] = ()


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
                specialist_languages=model.specialist_languages,
            )
            for model in self.models
        ]


def parse_provider_config(raw: str) -> List[ProviderConfig]:
    """The providers in ``ARENA_MODEL_PROVIDERS``'s value; none if it is
    empty.

    Raises:
        ProviderConfigError: The value is not JSON, an entry misses a field
            or has an invalid one, ``extra_body`` sets a field the Arena
            sets itself, or an Arena id is configured twice; the
            message names the entry, e.g. ``provider 1 (Monlam), model 1
            (monlam/melong-2.8) has no "model_name"``.
    """
    if not raw.strip():
        return []
    try:
        entries = json.loads(raw)
    except ValueError as exc:
        raise ProviderConfigError(f"{VARIABLE} is not valid JSON ({exc})") from None
    if not isinstance(entries, list):
        raise ProviderConfigError(f"{VARIABLE} must be a list of providers")
    providers = [_provider(_Entry(f"provider {n}", entry)) for n, entry in enumerate(entries, start=1)]
    seen = set()
    for n, provider in enumerate(providers, start=1):
        for m, model in enumerate(provider.models, start=1):
            if model.id in seen:
                raise ProviderConfigError(
                    f"{VARIABLE}: provider {n} ({provider.name}), model {m}: {model.id} is configured twice"
                )
            seen.add(model.id)
    return providers


class ArenaIdCollision(ProviderConfigError):
    """A configured Arena id starts with a prefix (its part before the first
    ``/``) that an OpenRouter model id in the live list also starts with, so
    the two could clash. Refused at startup; found later, the configured
    model is left out of the model list."""

    def __init__(self, message: str, model_id: str) -> None:
        super().__init__(message)
        self.model_id = model_id


def openrouter_collisions(
    providers: Sequence[ProviderConfig], openrouter_ids: Iterable[str]
) -> List[ArenaIdCollision]:
    """An ``ArenaIdCollision``, naming the entry, for every configured Arena
    id whose prefix an id in OpenRouter's live list also has."""
    openrouter_prefixes = {_prefix(model_id) for model_id in openrouter_ids}
    return [
        ArenaIdCollision(
            f'{VARIABLE}: provider {n} ({provider.name}), model {m}: {model.id} starts with "{_prefix(model.id)}", '
            "a prefix OpenRouter uses; give it one OpenRouter doesn't use",
            model.id,
        )
        for n, provider in enumerate(providers, start=1)
        for m, model in enumerate(provider.models, start=1)
        if _prefix(model.id) in openrouter_prefixes
    ]


def check_against_openrouter(providers: Sequence[ProviderConfig], openrouter_ids: Iterable[str]) -> None:
    """Raises the first of ``openrouter_collisions``, if any."""
    collisions = openrouter_collisions(providers, openrouter_ids)
    if collisions:
        raise collisions[0]


def _prefix(model_id: str) -> str:
    return model_id.split("/", 1)[0]


class _Entry:
    """One JSON object of the config, read field by field; a missing or
    invalid field raises ``ProviderConfigError`` naming the entry."""

    def __init__(self, label: str, value: Any) -> None:
        self.label = label
        if not isinstance(value, dict):
            raise ProviderConfigError(f"{VARIABLE}: {label} is not a JSON object")
        self.value = value

    def named(self, key: str) -> "_Entry":
        """This entry, labelled with its ``key`` field too when that is a
        string, e.g. ``provider 1 (Monlam)``."""
        name = self.value.get(key)
        return _Entry(f"{self.label} ({name})", self.value) if isinstance(name, str) and name else self

    def refuse(self, problem: str) -> ProviderConfigError:
        return ProviderConfigError(f"{VARIABLE}: {self.label} {problem}")

    def required(self, key: str) -> Any:
        if key not in self.value:
            raise self.refuse(f'has no "{key}"')
        return self.value[key]

    def text(self, key: str) -> str:
        value = self.required(key)
        if not isinstance(value, str) or not value:
            raise self.invalid(key)
        return value

    def invalid(self, key: str) -> ProviderConfigError:
        return self.refuse(f'has an invalid "{key}"')


def _provider(entry: _Entry) -> ProviderConfig:
    entry = entry.named("name")
    key_prefix = entry.value.get("key_prefix") or ""
    if not isinstance(key_prefix, str):
        raise entry.invalid("key_prefix")
    model_field = entry.text("model_field")
    extra_body = entry.value.get("extra_body") or {}
    if not isinstance(extra_body, dict):
        raise entry.invalid("extra_body")
    reserved = sorted(set(extra_body) & {*ARENA_REQUEST_FIELDS, model_field})
    if reserved:
        raise entry.refuse(f'has "extra_body" fields the Arena sets itself: {", ".join(reserved)}')
    models = entry.required("models")
    if not isinstance(models, list) or not models:
        raise entry.invalid("models")
    return ProviderConfig(
        name=entry.text("name"),
        base_url=entry.text("base_url").rstrip("/"),
        chat_path=entry.text("chat_path"),
        key_variable=entry.text("key_variable"),
        key_header=entry.text("key_header"),
        key_prefix=key_prefix,
        model_field=model_field,
        extra_body=dict(extra_body),
        models=tuple(_model(_Entry(f"{entry.label}, model {m}", model)) for m, model in enumerate(models, start=1)),
    )


def _model(entry: _Entry) -> ConfiguredModel:
    entry = entry.named("id")
    return ConfiguredModel(
        id=entry.text("id"),
        model_name=entry.text("model_name"),
        display_name=entry.text("display_name"),
        prompt_price=_price(entry, "prompt_price_per_million"),
        completion_price=_price(entry, "completion_price_per_million"),
        released_at=_date(entry, "released_at"),
        specialist_languages=_languages(entry, "specialist_languages"),
    )


def _languages(entry: _Entry, key: str) -> Tuple[str, ...]:
    value = entry.value.get(key) or []
    if not isinstance(value, list) or not all(isinstance(code, str) and code for code in value):
        raise entry.invalid(key)
    return tuple(value)


def _price(entry: _Entry, key: str) -> Decimal:
    """USD per token, from the entry's USD per million tokens."""
    value = entry.required(key)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise entry.invalid(key)
    try:
        per_million = Decimal(str(value))
    except InvalidOperation:
        raise entry.invalid(key) from None
    if not per_million.is_finite() or per_million < 0:
        raise entry.invalid(key)
    return per_million / TOKENS_PER_MILLION


def _date(entry: _Entry, key: str) -> datetime:
    """A date or time, as naive UTC like OpenRouter's release dates."""
    value = entry.required(key)
    try:
        released_at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise entry.invalid(key) from None
    if released_at.tzinfo is not None:
        released_at = released_at.astimezone(timezone.utc).replace(tzinfo=None)
    return released_at
