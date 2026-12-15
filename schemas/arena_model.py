import datetime
from decimal import Decimal
from typing import Annotated, List, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

TOKENS_PER_MILLION = Decimal(1_000_000)


def price_per_million(price_per_token: Decimal) -> Optional[str]:
    """USD per million tokens, without trailing zeros (``"1.25"``, ``"10"``),
    or None for OpenRouter's -1, the price of a router that picks a model per
    request."""
    if price_per_token < 0:
        return None
    return format((price_per_token * TOKENS_PER_MILLION).normalize(), "f")


class OpenRouterModelRead(BaseModel):
    """A text model OpenRouter or a configured inference provider lists that
    can join an Arena Model Pool."""

    id: str = Field(..., description="The model's Arena id, e.g. anthropic/claude-sonnet-4.5 or monlam/melong-2.8")
    name: str = Field(..., description="The inference provider's name for the model")
    provider: str = Field(..., description="The inference provider that serves it, e.g. OpenRouter or Monlam")
    released_at: datetime.datetime = Field(
        ..., description="When OpenRouter added the model, or its configured release date (UTC)"
    )
    prompt_price_per_million: Optional[str] = Field(
        ..., description="USD per million prompt tokens, as a decimal; null when the price varies per request"
    )
    completion_price_per_million: Optional[str] = Field(
        ..., description="USD per million completion tokens, as a decimal; null when the price varies per request"
    )

    supports_tools: bool = Field(
        ..., description="Whether it can run a skill's scripts (``scripts_enabled`` Arena Challenges need that)"
    )

    @classmethod
    def from_model(cls, model, **extra) -> "OpenRouterModelRead":
        return cls(
            id=model.id,
            name=model.name,
            provider=model.provider,
            released_at=model.released_at,
            prompt_price_per_million=price_per_million(model.prompt_price),
            completion_price_per_million=price_per_million(model.completion_price),
            supports_tools=model.supports_tools,
            **extra,
        )


class OpenRouterListRead(BaseModel):
    """The text models OpenRouter and the configured inference providers
    list that are not ``:free`` variants, newest first."""

    models: List[OpenRouterModelRead]


class OpenRouterPoolModelRead(OpenRouterModelRead):
    """A listed model, read against one Arena Challenge's pool."""

    in_pool: bool = Field(..., description="Whether the model is already in this Arena Challenge's pool")


class ArenaModelAdd(BaseModel):
    id: str = Field(..., description="The model's Arena id, as the model list gives it, e.g. monlam/melong-2.8")


class ArenaModelRename(BaseModel):
    """What an admin can change about an Arena Model: its display name, shared
    by every Arena Model Pool and Arena Leaderboard."""

    model_config = ConfigDict(extra="forbid")

    display_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = Field(
        ..., description="Name shown in the pools and on the Arena Leaderboards"
    )


class ArenaModelRead(BaseModel):
    """An Arena Model."""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(..., description="The Arena Model's id, e.g. openai/gpt-5 or monlam/melong-2.8")
    display_name: str = Field(..., description="Name shown in the pools and on the Arena Leaderboards")
    added_by: str = Field(..., description="Id of the admin who first added the model to a pool")
    created_at: datetime.datetime
    updated_at: datetime.datetime


class PoolMemberRead(BaseModel):
    """An Arena Model in one Arena Challenge's Arena Model Pool."""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(..., description="The Arena Model's id, e.g. openai/gpt-5 or monlam/melong-2.8")
    display_name: str = Field(..., description="Name shown in the pools and on the Arena Leaderboards")
    added_by: str = Field(..., description="Id of the admin who added it to this pool")
    added_at: datetime.datetime = Field(..., description="When it joined this pool (UTC)")


class OpenRouterPoolListRead(BaseModel):
    """The text models OpenRouter and the configured inference providers
    list that are not ``:free`` variants, newest first, each marked in one
    Arena Challenge's pool or not, and, from the same fetch, that pool's
    members no configured inference provider lists any more."""

    models: List[OpenRouterPoolModelRead]
    removed_by_openrouter: List[PoolMemberRead] = Field(
        ...,
        description="Pool members no configured inference provider lists any more (OpenRouter or another), by "
        "display name; an admin decides what to do. The name predates the other inference providers.",
    )
