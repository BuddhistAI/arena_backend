"""An Arena Model Pool per Arena Challenge: the arena_model_pool table

Each Arena Challenge gets its own Arena Model Pool, one row per (Arena
Challenge, Arena Model) with who added it and when, instead of one global
pool with an enabled flag. The foreign key to the Arena Challenge cascades,
so deleting an Arena Challenge without Battles also deletes its pool; the one
to the Arena Model does not (Arena Models are never deleted).

Backfill: every existing Arena Challenge gets every Arena Model that was
enabled, added by whoever added that Arena Model, at the later of the Arena
Model's and the Arena Challenge's creation. Then ``arena_model.enabled`` goes.

The app runs ``create_all`` when it starts, so the table may already exist
(empty) when this runs; each step checks first, and the backfill skips rows
that are there.

Revision ID: b5e9d3a7c1f4
Revises: f4c8e2a6d0b3
Create Date: 2026-12-09 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'b5e9d3a7c1f4'
down_revision: Union[str, Sequence[str], None] = 'f4c8e2a6d0b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_enabled_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns('arena_model')
    return any(column['name'] == 'enabled' for column in columns)


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table('arena_model_pool'):
        op.create_table(
            'arena_model_pool',
            sa.Column('arena_challenge_id', postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column('arena_model_id', sa.String(), nullable=False),
            sa.Column('added_by', sa.String(), nullable=False),
            sa.Column('added_at', sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint('arena_challenge_id', 'arena_model_id', name='pk_arena_model_pool'),
            sa.ForeignKeyConstraint(
                ['arena_challenge_id'],
                ['arena_challenge.id'],
                name='fk_arena_model_pool_arena_challenge',
                ondelete='CASCADE',
            ),
            sa.ForeignKeyConstraint(
                ['arena_model_id'], ['arena_model.id'], name='fk_arena_model_pool_arena_model'
            ),
            sa.ForeignKeyConstraint(['added_by'], ['user.id'], name='fk_arena_model_pool_added_by'),
        )
    if not _has_enabled_column():
        return
    op.execute(
        """
        INSERT INTO arena_model_pool (arena_challenge_id, arena_model_id, added_by, added_at)
        SELECT arena_challenge.id, arena_model.id, arena_model.added_by,
               GREATEST(arena_model.created_at, arena_challenge.created_at)
        FROM arena_challenge CROSS JOIN arena_model
        WHERE arena_model.enabled
        ON CONFLICT DO NOTHING
        """
    )
    op.drop_column('arena_model', 'enabled')


def downgrade() -> None:
    """Bring the global enabled flag back: an Arena Model is enabled if it is
    in any Arena Challenge's pool. Then drop the pools."""
    op.add_column(
        'arena_model', sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.execute(
        "UPDATE arena_model SET enabled = true "
        "WHERE id IN (SELECT arena_model_id FROM arena_model_pool)"
    )
    op.alter_column('arena_model', 'enabled', server_default=None)
    op.drop_table('arena_model_pool')
