"""Report an AI mistake, Get help with an evaluation, and card gifts

Adds three tables that only administrators read: ``platform_mistake_report``,
``platform_help_request`` and ``platform_gift``. No network address is stored.

The app runs ``create_all`` when it starts and the tests build the schema
from the models, so the tables may already exist; each step checks first.

Revision ID: b5e2c8d4a7f1
Revises: a3d9f1c7e5b2
Create Date: 2026-12-21 08:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'b5e2c8d4a7f1'
down_revision: Union[str, Sequence[str], None] = 'a3d9f1c7e5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _uuid():
    return postgresql.UUID(as_uuid=True) if op.get_bind().dialect.name == 'postgresql' else sa.String(36)


def upgrade() -> None:
    if not _has('platform_mistake_report'):
        op.create_table(
            'platform_mistake_report',
            sa.Column('id', _uuid(), primary_key=True),
            sa.Column('reference', sa.String(16), nullable=False, unique=True),
            sa.Column('task', sa.String(20), nullable=False),
            sa.Column('ai_name', sa.String(200), nullable=True),
            sa.Column('language', sa.String(200), nullable=True),
            sa.Column('question', sa.Text(), nullable=False),
            sa.Column('answer', sa.Text(), nullable=False),
            sa.Column('problem', sa.Text(), nullable=False),
            sa.Column('source', sa.Text(), nullable=True),
            sa.Column('conversation_url', sa.String(2000), nullable=True),
            sa.Column('email', sa.String(320), nullable=True),
            sa.Column('ui_language', sa.String(10), nullable=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('status', sa.String(16), nullable=False, server_default='new'),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_by', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.CheckConstraint("status IN ('new','read','kept','not_usable')", name='ck_platform_report_status'),
            sa.CheckConstraint("task IN ('knowledge','translation','transcription','other')", name='ck_platform_report_task'),
        )
        op.create_index('ix_platform_mistake_report_user_id', 'platform_mistake_report', ['user_id'])
        op.create_index('ix_platform_mistake_report_created_at', 'platform_mistake_report', ['created_at'])
    if not _has('platform_help_request'):
        op.create_table(
            'platform_help_request',
            sa.Column('id', _uuid(), primary_key=True),
            sa.Column('reference', sa.String(16), nullable=False, unique=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
            sa.Column('answers', sa.JSON(), nullable=False),
            sa.Column('plan', sa.Text(), nullable=False),
            sa.Column('ui_language', sa.String(10), nullable=True),
            sa.Column('status', sa.String(16), nullable=False, server_default='new'),
            sa.Column('team_note', sa.String(500), nullable=True),
            sa.Column('evaluation_id', sa.String(100), nullable=True),
            sa.Column('withdrawn', sa.Boolean(), nullable=False, server_default=sa.text('false')),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_by', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.CheckConstraint("status IN ('new','in_contact','plan_agreed','closed')", name='ck_platform_help_status'),
        )
        op.create_index('ix_platform_help_request_user_id', 'platform_help_request', ['user_id'])
        op.create_index('ix_platform_help_request_created_at', 'platform_help_request', ['created_at'])
    if not _has('platform_gift'):
        op.create_table(
            'platform_gift',
            sa.Column('id', _uuid(), primary_key=True),
            sa.Column('reference', sa.String(16), nullable=False, unique=True),
            sa.Column('purpose', sa.String(16), nullable=False),
            sa.Column('show_name', sa.Boolean(), nullable=False, server_default=sa.text('false')),
            sa.Column('display_name', sa.String(120), nullable=True),
            sa.Column('name_approved', sa.Boolean(), nullable=False, server_default=sa.text('false')),
            sa.Column('email', sa.String(320), nullable=True),
            sa.Column('ui_language', sa.String(10), nullable=True),
            sa.Column('user_id', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('status', sa.String(16), nullable=False, server_default='started'),
            sa.Column('amount_received', sa.Numeric(16, 2), nullable=True),
            sa.Column('currency', sa.String(3), nullable=False, server_default='CAD'),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_by', sa.String(), sa.ForeignKey('user.id', ondelete='SET NULL'), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.CheckConstraint("status IN ('started','received','not_received')", name='ck_platform_gift_status'),
            sa.CheckConstraint("purpose IN ('general','testing','graders')", name='ck_platform_gift_purpose'),
            sa.CheckConstraint('amount_received IS NULL OR amount_received > 0', name='ck_platform_gift_amount'),
        )
        op.create_index('ix_platform_gift_user_id', 'platform_gift', ['user_id'])
        op.create_index('ix_platform_gift_created_at', 'platform_gift', ['created_at'])


def downgrade() -> None:
    for table in ('platform_gift', 'platform_help_request', 'platform_mistake_report'):
        if _has(table):
            op.drop_table(table)
