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
    """A model OpenRouter lists that an admin can add to the Arena Model Pool."""

    id: str = Field(..., description="OpenRouter's model id, e.g. anthropic/claude-sonnet-4.5")
    name: str = Field(..., description="OpenRouter's name for the model")
    released_at: datetime.datetime = Field(..., description="When OpenRouter added the model (UTC)")
    prompt_price_per_million: Optional[str] = Field(
        ..., description="USD per million prompt tokens, as a decimal; null when the price varies per request"
    )
    completion_price_per_million: Optional[str] = Field(
        ..., description="USD per million completion tokens, as a decimal; null when the price varies per request"
    )
    in_pool: bool = Field(..., description="Whether the model is already in the Arena Model Pool")


class ArenaModelCreate(BaseModel):
    id: str = Field(..., description="OpenRouter's model id, as the OpenRouter list gives it")


class ArenaModelUpdate(BaseModel):
    """What an admin can change about an Arena Model. Fields left out stay
    as they are."""

    model_config = ConfigDict(extra="forbid")

    display_name: Optional[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]] = Field(
        None, description="Name shown on the Arena Leaderboard"
    )
    enabled: Optional[bool] = Field(None, description="Whether new Battles can draw the model")


class ArenaModelRead(BaseModel):
    """An Arena Model in the Arena Model Pool."""

    id: str = Field(..., description="OpenRouter's model id")
    display_name: str = Field(..., description="Name shown on the Arena Leaderboard")
    enabled: bool = Field(..., description="Whether new Battles can draw the model")
    added_by: str = Field(..., description="Id of the admin who added the model")
    created_at: datetime.datetime
    updated_at: datetime.datetime

    class Config:
        from_attributes = True


class OpenRouterListRead(BaseModel):
    """OpenRouter's text models that are not ``:free`` variants, newest
    first, and, from the same fetch, the pool entries OpenRouter no longer
    lists."""

    models: List[OpenRouterModelRead]
    removed_by_openrouter: List[ArenaModelRead] = Field(
        ..., description="Arena Models OpenRouter no longer lists, by display name; an admin decides what to do"
    )
