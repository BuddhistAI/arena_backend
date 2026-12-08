"""Rating of the Zero-shot Arena: the arena_rating table

One row per Arena Model per Arena Challenge, keyed by both: the Arena Model's
Elo Rating there (starting at 1,000) and how many Votes moved it. A Vote
creates the row on that Arena Model's first Vote in the Arena Challenge.
Neither foreign key cascades. Constraint names do not mention
``arena_challenge_next``, so they still read right after the launch
migration renames that table.

The app runs ``create_all`` when it starts, so the table may already exist
when this runs; then there is nothing to do.

Revision ID: d8b2e6f4a1c7
Revises: c3f9a7d1e5b8
Create Date: 2026-12-08 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'd8b2e6f4a1c7'
down_revision: Union[str, Sequence[str], None] = 'c3f9a7d1e5b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table('arena_rating'):
        return
    op.create_table(
        'arena_rating',
        sa.Column('arena_challenge_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('arena_model_id', sa.String(), nullable=False),
        sa.Column('rating', sa.Float(), nullable=False),
        sa.Column('vote_count', sa.Integer(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('arena_challenge_id', 'arena_model_id', name='pk_arena_rating'),
        sa.ForeignKeyConstraint(
            ['arena_challenge_id'], ['arena_challenge_next.id'], name='fk_arena_rating_arena_challenge'
        ),
        sa.ForeignKeyConstraint(['arena_model_id'], ['arena_model.id'], name='fk_arena_rating_arena_model'),
    )


def downgrade() -> None:
    op.drop_table('arena_rating')
