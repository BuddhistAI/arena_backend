"""Battle of the Zero-shot Arena: the battle table

A Battle stores a user's input text, the two Arena Models drawn as Model A and
Model B, their outputs and what each call used, its status and, once voted,
the result. Its foreign key to the Arena Challenge does not cascade, so an
Arena Challenge with Battles cannot be deleted. Constraint names do not
mention ``arena_challenge_next``, so they still read right after the launch
migration renames that table.

The app runs ``create_all`` when it starts, so the table may already exist
when this runs; then there is nothing to do.

Revision ID: c3f9a7d1e5b8
Revises: a1d4c7e2b9f0
Create Date: 2026-12-08 15:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'c3f9a7d1e5b8'
down_revision: Union[str, Sequence[str], None] = 'a1d4c7e2b9f0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _usage_columns(side: str) -> list:
    return [
        sa.Column(f'prompt_tokens_{side}', sa.Integer(), nullable=True),
        sa.Column(f'completion_tokens_{side}', sa.Integer(), nullable=True),
        sa.Column(f'cost_usd_{side}', sa.Numeric(), nullable=True),
        sa.Column(f'served_model_{side}', sa.String(), nullable=True),
        sa.Column(f'provider_{side}', sa.String(), nullable=True),
    ]


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table('battle'):
        return
    op.create_table(
        'battle',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('arena_challenge_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('input_text', sa.String(), nullable=False),
        sa.Column('model_a', sa.String(), nullable=False),
        sa.Column('model_b', sa.String(), nullable=False),
        sa.Column('output_a', sa.String(), nullable=True),
        sa.Column('output_b', sa.String(), nullable=True),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('result', sa.String(), nullable=True),
        sa.Column('error_message', sa.String(), nullable=True),
        *_usage_columns('a'),
        *_usage_columns('b'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('voted_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id', name='pk_battle'),
        sa.CheckConstraint(
            "status IN ('generating', 'ready', 'voted', 'failed')", name='ck_battle_status'
        ),
        sa.CheckConstraint("result IN ('a', 'b', 'draw', 'both_worst')", name='ck_battle_result'),
        sa.CheckConstraint('model_a <> model_b', name='ck_battle_two_models'),
        sa.ForeignKeyConstraint(
            ['arena_challenge_id'], ['arena_challenge_next.id'], name='fk_battle_arena_challenge'
        ),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='fk_battle_user'),
        sa.ForeignKeyConstraint(['model_a'], ['arena_model.id'], name='fk_battle_model_a'),
        sa.ForeignKeyConstraint(['model_b'], ['arena_model.id'], name='fk_battle_model_b'),
    )
    op.create_index('ix_battle_user_created_at', 'battle', ['user_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_battle_user_created_at', table_name='battle')
    op.drop_table('battle')
