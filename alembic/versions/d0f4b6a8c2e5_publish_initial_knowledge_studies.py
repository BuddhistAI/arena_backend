"""Publish the seven initial knowledge evaluations at their owner's request.

The owner explicitly requested public evaluation listings/results and open
participation for these initial challenges. This one-time release changes only
those seven known evaluations and the linked human arenas. It does not change
any model answer, judgement, score, budget, owner, or other evaluation.
"""
import uuid

from alembic import op
import sqlalchemy as sa

revision = "d0f4b6a8c2e5"
down_revision = "c9e3a5f7b1d4"
branch_labels = None
depends_on = None

STUDIES = {
    "35946b3d-da46-5503-998d-c11941dcdb75": "ai",
    "1f2fecb8-8447-5352-9017-0c720d05b706": "ai",
    "17373e96-ddf6-54d5-a449-7ca23662cd7c": "human",
    "9e66e576-364c-598b-ad6e-7738e9731cbd": "human",
    "fe437f1d-fa52-5469-b98d-8afcef352d52": "human",
    "234df8d7-f2d4-5035-8ecf-e4d32964b084": "human",
    "731be021-1f3e-5f76-93a1-f0b16c59d32b": "human",
}


def upgrade():
    if op.get_context().as_sql:
        raise RuntimeError("Initial study publication requires an online owner and scope check.")
    connection = op.get_bind()
    evaluations = sa.table("platform_evaluation",
        sa.column("id", sa.Uuid(as_uuid=True)), sa.column("owner_id", sa.String()),
        sa.column("arena_id", sa.Uuid(as_uuid=True)), sa.column("methods", sa.JSON()),
        sa.column("status", sa.String()), sa.column("participant_access", sa.String()),
        sa.column("result_visibility", sa.String()))
    users = sa.table("user", sa.column("id", sa.String()), sa.column("username", sa.String()))
    arenas = sa.table("arena_challenge", sa.column("id", sa.Uuid(as_uuid=True)), sa.column("access", sa.String()))
    identifiers = [uuid.UUID(value) for value in STUDIES]
    rows = connection.execute(
        sa.select(evaluations.c.id, evaluations.c.arena_id, evaluations.c.methods,
                  evaluations.c.status, users.c.username)
        .join(users, evaluations.c.owner_id == users.c.id)
        .where(evaluations.c.id.in_(identifiers))
    ).mappings().all()
    if not rows:
        # Fresh installations do not contain this owner's imported study.
        return
    if len(rows) != len(STUDIES) or any(
        row["username"] != "ngawangtrinley"
        or row["status"] != "published"
        or row["methods"] != [STUDIES[str(row["id"])]]
        for row in rows
    ):
        raise RuntimeError("Initial study publication refused: the expected owner, methods, or seven published evaluations do not match.")
    connection.execute(
        evaluations.update().where(evaluations.c.id.in_(identifiers))
        .values(participant_access="public", result_visibility="public")
    )
    human_arena_ids = [row["arena_id"] for row in rows if row["methods"] == ["human"] and row["arena_id"]]
    if human_arena_ids:
        connection.execute(arenas.update().where(arenas.c.id.in_(human_arena_ids)).values(access="open"))


def downgrade():
    # A schema rollback must not silently undo the owner's sharing decision.
    # Participation and publication can still be changed by the owner in Studio.
    pass
