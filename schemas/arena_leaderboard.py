"""Response body of the Arena Leaderboard."""

from pydantic import BaseModel, ConfigDict, Field


class ArenaLeaderboardEntry(BaseModel):
    """One Arena Model's standing in an Arena Challenge."""

    model_config = ConfigDict(from_attributes=True)

    arena_model_id: str = Field(..., description="The Arena Model's id, e.g. openai/gpt-5 or monlam/melong-2.8")
    display_name: str
    configuration: dict | None = None
    rating: float = Field(..., description="Elo Rating in this Arena Challenge; starts at 1000 and can fall below it")
    vote_count: int = Field(..., description="How many Votes moved this Rating")
