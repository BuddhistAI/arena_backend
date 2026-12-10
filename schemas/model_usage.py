"""What one model call used, as the API shows it: in Try prompt answers and
in each side of an admin's view of a Battle."""

from pydantic import BaseModel, Field

from ports.model_gateway import Usage


class UsageRead(BaseModel):
    """What one model call used, as its inference provider accounted it."""

    prompt_tokens: int
    completion_tokens: int
    cost_usd: str = Field(
        ...,
        description="What the inference provider charged (or else the tokens at its configured prices), in USD, "
        "as a decimal",
    )
    served_model: str = Field(..., description="The model that actually answered")
    provider: str = Field(
        ...,
        description="The provider OpenRouter routed the call to, e.g. OpenAI, or the configured inference provider, "
        "e.g. Monlam",
    )

    @classmethod
    def from_usage(cls, usage: Usage) -> "UsageRead":
        return cls(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cost_usd=format(usage.cost_usd.normalize(), "f"),
            served_model=usage.served_model,
            provider=usage.provider,
        )
