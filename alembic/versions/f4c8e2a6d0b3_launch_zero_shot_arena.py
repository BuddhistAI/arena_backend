"""Launch the Zero-shot Arena: drop the template Arena, rename arena_challenge_next

The template Arena is deleted, not migrated (ADR 0003). This drops its tables
(its Arena Challenges, templates, battle results, the three Elo rating tables
and text categories) and four tables nothing used (model versions,
translation jobs, translation outputs, votes), then gives the Zero-shot
Arena's Arena Challenge table its final name, ``arena_challenge``. Its
constraints and index were named for that final name from the start; the
foreign keys from ``battle`` and ``arena_rating`` follow the rename.

**Back the dropped tables up first**: see "Launching the Zero-shot Arena" in
the README. The downgrade only recreates them empty.

A database built by ``create_all`` with this release's models already has the
final tables and none of the template Arena's; then there is nothing to do.

Revision ID: f4c8e2a6d0b3
Revises: e2a7c5f9b3d1
Create Date: 2026-12-08 22:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'f4c8e2a6d0b3'
down_revision: Union[str, Sequence[str], None] = 'e2a7c5f9b3d1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Dependents before what they reference. ``arena_challenge`` is the template
# Arena's until the rename below.
TEMPLATE_ARENA_TABLES = [
    'vote',
    'translation_output',
    'translation_job',
    'model_version',
    'battle_result',
    'elo_rating_by_model_and_template',
    'elo_rating_by_template',
    'elo_rating_by_model',
    'template_v2',
    'arena_challenge',
    'text_category',
]


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table('arena_challenge_next'):
        return
    for table in TEMPLATE_ARENA_TABLES:
        op.execute(f'DROP TABLE IF EXISTS "{table}"')
    op.rename_table('arena_challenge_next', 'arena_challenge')


def downgrade() -> None:
    """Give the Arena Challenge table its temporary name back and recreate
    the template Arena's tables, empty, as its models made them."""
    op.rename_table('arena_challenge', 'arena_challenge_next')

    op.create_table(
        'text_category',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('created_at', sa.String(), nullable=False),
        sa.Column('updated_at', sa.String(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'arena_challenge',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('text_category_id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('challenge_name', sa.String(), nullable=False),
        sa.Column('from_language', sa.String(), nullable=False),
        sa.Column('to_language', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['text_category_id'], ['text_category.id']),
        sa.ForeignKeyConstraint(['user_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'template_v2',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('template_name', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('template', sa.String(), nullable=True),
        sa.Column('hidden', sa.Boolean(), nullable=True),
        sa.Column('challenge_id', sa.String(), nullable=False),
        sa.Column('is_zero_shot', sa.Boolean(), nullable=True, server_default='false'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['challenge_id'], ['arena_challenge.id']),
        sa.ForeignKeyConstraint(['user_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'elo_rating_by_model',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('model_name', sa.String(), nullable=False),
        sa.Column('challenge_id', sa.String(), nullable=False),
        sa.Column('elo_rating', sa.Float(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['challenge_id'], ['arena_challenge.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('model_name', 'challenge_id', name='_model_challenge_uc'),
    )
    op.create_table(
        'elo_rating_by_template',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('template_id', sa.String(), nullable=False),
        sa.Column('challenge_id', sa.String(), nullable=False),
        sa.Column('elo_rating', sa.Float(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['challenge_id'], ['arena_challenge.id']),
        sa.ForeignKeyConstraint(['template_id'], ['template_v2.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('template_id', 'challenge_id', name='_template_challenge_uc'),
    )
    op.create_table(
        'elo_rating_by_model_and_template',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('model_name', sa.String(), nullable=False),
        sa.Column('template_id', sa.String(), nullable=False),
        sa.Column('challenge_id', sa.String(), nullable=False),
        sa.Column('elo_rating', sa.Float(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['challenge_id'], ['arena_challenge.id']),
        sa.ForeignKeyConstraint(['template_id'], ['template_v2.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'model_name', 'template_id', 'challenge_id', name='_model_template_challenge_uc'
        ),
    )
    op.create_table(
        'battle_result',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('template_A_id', sa.String(), nullable=False),
        sa.Column('template_B_id', sa.String(), nullable=False),
        sa.Column('input_text', sa.String(), nullable=True),
        sa.Column('output_text_A', sa.String(), nullable=True),
        sa.Column('output_text_B', sa.String(), nullable=True),
        sa.Column('model_A', sa.String(), nullable=False),
        sa.Column('model_B', sa.String(), nullable=False),
        sa.Column('voter_user_id', sa.String(), nullable=True),
        sa.Column('challenge_id', sa.String(), nullable=False),
        sa.Column('winner_status', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['challenge_id'], ['arena_challenge.id']),
        sa.ForeignKeyConstraint(['template_A_id'], ['template_v2.id']),
        sa.ForeignKeyConstraint(['template_B_id'], ['template_v2.id']),
        sa.ForeignKeyConstraint(['voter_user_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'model_version',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('version', sa.String(), nullable=False),
        sa.Column('provider', sa.String(), nullable=False),
        sa.Column('vote_count', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('version'),
    )
    op.create_table(
        'translation_job',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('source_text', sa.Text(), nullable=False),
        sa.Column('prompt', sa.Text(), nullable=True),
        sa.Column('template', sa.Text(), nullable=True),
        sa.Column('target_language', sa.String(), nullable=True),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['user.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'translation_output',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('job_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('model_version_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('streamed_text', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['job_id'], ['translation_job.id']),
        sa.ForeignKeyConstraint(['model_version_id'], ['model_version.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'vote',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('translation_job_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('translation_output_a_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('translation_output_b_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('winner_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('is_tie', sa.Integer(), nullable=False),
        sa.Column('response_time_ms', sa.Integer(), nullable=True),
        sa.Column('comment', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['translation_job_id'], ['translation_job.id']),
        sa.ForeignKeyConstraint(['translation_output_a_id'], ['translation_output.id']),
        sa.ForeignKeyConstraint(['translation_output_b_id'], ['translation_output.id']),
        sa.ForeignKeyConstraint(['user_id'], ['user.id']),
        sa.ForeignKeyConstraint(['winner_id'], ['translation_output.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'user_id', 'translation_output_a_id', 'translation_output_b_id',
            name='unique_user_normalized_comparison',
        ),
        sa.CheckConstraint(
            'translation_output_a_id != translation_output_b_id', name='different_translation_outputs'
        ),
        sa.CheckConstraint('translation_output_a_id < translation_output_b_id', name='normalized_uuid_order'),
        sa.CheckConstraint(
            'winner_id IS NULL OR winner_id = translation_output_a_id OR winner_id = translation_output_b_id',
            name='valid_winner',
        ),
    )
