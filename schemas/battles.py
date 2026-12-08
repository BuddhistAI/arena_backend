"""Request and response bodies of the Zero-shot Arena's Battles.

``battle_read(battle, viewer)`` is the one way a Battle leaves
the API: its starter sees no model ids or names, usage or error until the
Battle is voted on (ticket 06 reveals them in the Vote's answer too); admins
always see everything (ticket 11).
"""

import datetime
import uuid
from typing import Optional, Union

from pydantic import BaseModel, ConfigDict, Field

from models.arena_model import ArenaModel
from models.battle import Battle, BattleStatus, VoteResult
from models.user import ADMIN_ROLE, User
from schemas.arena_challenges import UsageRead


class BattleStart(BaseModel):
    """A Battle to start. The input text is checked by the Battle module, so
    an empty or too-long text answers 400, not 422."""

    model_config = ConfigDict(extra="forbid")

    arena_challenge_id: uuid.UUID = Field(..., description="The Live Arena Challenge to battle in")
    input_text: str = Field(..., description="The text to translate, 1 to 2,000 characters")


class BattleStarted(BaseModel):
    """The answer to a start: the Battle is queued for generation."""

    id: uuid.UUID
    status: BattleStatus


class BattleVote(BaseModel):
    """A Vote: "a" (A is better), "b" (B is better), "draw" (Tie) or
    "both_worst" (Both bad)."""

    model_config = ConfigDict(extra="forbid")

    result: VoteResult = Field(..., description="a, b, draw or both_worst")


class BattleModelRead(BaseModel):
    """One side's Arena Model, revealed once the Battle is voted on."""

    id: str
    display_name: str


class BattleRead(BaseModel):
    """A Battle as its starter sees it. The models stay hidden (null) until
    the Battle is voted on; outputs are there once it is ready."""

    id: uuid.UUID
    arena_challenge_id: uuid.UUID
    input_text: str
    status: BattleStatus
    output_a: Optional[str] = None
    output_b: Optional[str] = None
    model_a: Optional[BattleModelRead] = None
    model_b: Optional[BattleModelRead] = None
    result: Optional[VoteResult] = None
    created_at: datetime.datetime
    voted_at: Optional[datetime.datetime] = None


class BattleAdminRead(BattleRead):
    """A Battle as an admin sees it: models, usage and error always."""

    user_id: str
    error_message: Optional[str] = None
    usage_a: Optional[UsageRead] = None
    usage_b: Optional[UsageRead] = None


_SHOWS_OUTPUTS = (BattleStatus.READY, BattleStatus.VOTED)


def battle_read(battle: Battle, viewer: User) -> Union[BattleRead, BattleAdminRead]:
    """``battle`` as ``viewer`` (its starter or an admin) may see it."""
    if viewer.role != ADMIN_ROLE:
        return starter_read(battle)
    return BattleAdminRead(
        **_fields(battle, show_models=True, show_outputs=True),
        user_id=battle.user_id,
        error_message=battle.error_message,
        usage_a=_usage(battle, "a"),
        usage_b=_usage(battle, "b"),
    )


def starter_read(battle: Battle) -> BattleRead:
    """``battle`` as its starter sees it, whoever reads it. The Open Battle
    endpoint answers with this for admins too, so the Arena page stays blind
    until the Vote."""
    return BattleRead(
        **_fields(
            battle,
            show_models=battle.status is BattleStatus.VOTED,
            show_outputs=battle.status in _SHOWS_OUTPUTS,
        )
    )


def _fields(battle: Battle, *, show_models: bool, show_outputs: bool) -> dict:
    return dict(
        id=battle.id,
        arena_challenge_id=battle.arena_challenge_id,
        input_text=battle.input_text,
        status=battle.status,
        output_a=battle.output_a if show_outputs else None,
        output_b=battle.output_b if show_outputs else None,
        model_a=_model(battle.arena_model_a) if show_models else None,
        model_b=_model(battle.arena_model_b) if show_models else None,
        result=battle.result,
        created_at=battle.created_at,
        voted_at=battle.voted_at,
    )


def _model(model: ArenaModel) -> BattleModelRead:
    return BattleModelRead(id=model.id, display_name=model.display_name)


def _usage(battle: Battle, side: str) -> Optional[UsageRead]:
    usage = battle.usage(side)
    return None if usage is None else UsageRead.from_usage(usage)
