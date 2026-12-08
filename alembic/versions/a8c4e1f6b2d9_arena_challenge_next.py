"""Arena Challenge of the Zero-shot Arena, under the temporary name arena_challenge_next

The Zero-shot Arena (RFC 4) gets its own Arena Challenge table while the
template Arena keeps running on ``arena_challenge``. The launch migration drops
the old table and renames this one to ``arena_challenge``; its constraints and
index are already named for that final name.

The app runs ``create_all`` when it starts, so the table may exist before this
migration runs; the upgrade then leaves it as it is.

Revision ID: a8c4e1f6b2d9
Revises: f7b3d5a9c2e4
Create Date: 2026-12-08 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'a8c4e1f6b2d9'
down_revision: Union[str, Sequence[str], None] = 'f7b3d5a9c2e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table('arena_challenge_next'):
        return
    op.create_table(
        'arena_challenge_next',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('source_language', sa.String(), nullable=False),
        sa.Column('target_language', sa.String(), nullable=False),
        sa.Column('prompt', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('created_by', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('closed_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id', name='pk_arena_challenge'),
        sa.CheckConstraint("status IN ('live', 'closed')", name='ck_arena_challenge_status'),
        sa.ForeignKeyConstraint(['created_by'], ['user.id'], name='fk_arena_challenge_created_by'),
    )
    op.create_index('ix_arena_challenge_created_by', 'arena_challenge_next', ['created_by'])


def downgrade() -> None:
    op.drop_index('ix_arena_challenge_created_by', table_name='arena_challenge_next')
    op.drop_table('arena_challenge_next')
