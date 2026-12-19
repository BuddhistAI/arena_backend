import datetime
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, Field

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


