"""Add contributor evaluations, scoped discovery, reviewed cases and AI voting.

Only platform_* tables are added. Existing battle, benchmark, submission and
rating records are unchanged. The table guards support environments that used
Base.metadata.create_all before adopting this migration, as earlier migrations do.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "a7f1b3c5d9e2"
down_revision = "e3c7a9f1b5d2"
branch_labels = None
depends_on = None


def upgrade():
    existing = set() if op.get_context().as_sql else set(sa.inspect(op.get_bind()).get_table_names())
    if 'platform_funding_pledge' not in existing:
        op.create_table('platform_funding_pledge',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('amount_usd', sa.Numeric(precision=16, scale=2), nullable=False),
        sa.Column('frequency', sa.String(length=16), nullable=False),
        sa.Column('focus', sa.String(length=180), nullable=True),
        sa.Column('contact', sa.String(length=320), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('amount_usd > 0', name='ck_platform_pledge_amount'),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
    if 'platform_funding_snapshot' not in existing:
        op.create_table('platform_funding_snapshot',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('remaining_usd', sa.Numeric(precision=16, scale=2), nullable=False),
        sa.Column('spent_usd', sa.Numeric(precision=16, scale=2), nullable=True),
        sa.Column('reset_at', sa.DateTime(), nullable=True),
        sa.Column('source', sa.Text(), nullable=False),
        sa.Column('updated_by', sa.String(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['updated_by'], ['user.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
    if 'platform_resource_suggestion' not in existing:
        op.create_table('platform_resource_suggestion',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('name', sa.String(length=180), nullable=False),
        sa.Column('url', sa.Text(), nullable=True),
        sa.Column('category', sa.String(length=32), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('languages', sa.JSON(), nullable=False),
        sa.Column('tags', sa.JSON(), nullable=False),
        sa.Column('contact', sa.String(length=320), nullable=True),
        sa.Column('license', sa.String(length=200), nullable=True),
        sa.Column('workflow', sa.JSON(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('review_note', sa.Text(), nullable=True),
        sa.Column('reviewed_by', sa.String(), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('pending','accepted','rejected')", name='ck_platform_resource_status'),
        sa.ForeignKeyConstraint(['reviewed_by'], ['user.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
    if 'platform_evaluation' not in existing:
        op.create_table('platform_evaluation',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('owner_id', sa.String(), nullable=False),
        sa.Column('parent_id', sa.UUID(), nullable=True),
        sa.Column('source_dataset_version', sa.Integer(), nullable=True),
        sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
        sa.Column('name', sa.String(length=180), nullable=False),
        sa.Column('description', sa.Text(), nullable=False),
        sa.Column('task', sa.String(length=80), nullable=False),
        sa.Column('input_language', sa.String(length=40), nullable=False),
        sa.Column('output_language', sa.String(length=40), nullable=False),
        sa.Column('tags', sa.JSON(), nullable=False),
        sa.Column('methods', sa.JSON(), nullable=False),
        sa.Column('participant_access', sa.String(length=16), nullable=False),
        sa.Column('result_visibility', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('prompt', sa.Text(), nullable=True),
        sa.Column('skill_url', sa.Text(), nullable=True),
        sa.Column('model_ids', sa.JSON(), nullable=False),
        sa.Column('judge_model_ids', sa.JSON(), nullable=False),
        sa.Column('rubric', sa.Text(), nullable=True),
        sa.Column('reference_mode', sa.String(length=16), server_default='blind', nullable=False),
        sa.Column('arena_id', sa.UUID(), nullable=True),
        sa.Column('benchmark_id', sa.UUID(), nullable=True),
        sa.Column('dataset_version', sa.Integer(), server_default='0', nullable=False),
        sa.Column('benchmark_dataset_version', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("participant_access IN ('public','team')", name='ck_platform_participants'),
        sa.CheckConstraint("reference_mode IN ('blind','reference')", name='ck_platform_reference_mode'),
        sa.CheckConstraint("result_visibility IN ('public','team')", name='ck_platform_visibility'),
        sa.CheckConstraint("status IN ('draft','published','archived')", name='ck_platform_status'),
        sa.ForeignKeyConstraint(['arena_id'], ['arena_challenge.id'], ),
        sa.ForeignKeyConstraint(['benchmark_id'], ['challenge.id'], ),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ),
        sa.ForeignKeyConstraint(['parent_id'], ['platform_evaluation.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('arena_id'),
        sa.UniqueConstraint('benchmark_id'),
        sa.UniqueConstraint('parent_id', 'source_dataset_version', name='uq_platform_evaluation_revision')
        )
    if 'platform_evaluation' not in existing:
        op.create_index(op.f('ix_platform_evaluation_owner_id'), 'platform_evaluation', ['owner_id'], unique=False)
    if 'platform_ai_run' not in existing:
        op.create_table('platform_ai_run',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('evaluation_id', sa.UUID(), nullable=False),
        sa.Column('created_by', sa.String(), nullable=False),
        sa.Column('request_id', sa.String(length=100), nullable=True),
        sa.Column('source_run_id', sa.UUID(), nullable=True),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('model_ids', sa.JSON(), nullable=False),
        sa.Column('judge_model_ids', sa.JSON(), nullable=False),
        sa.Column('rubric', sa.Text(), nullable=False),
        sa.Column('rubric_version', sa.String(length=64), nullable=False),
        sa.Column('judging_protocol', sa.String(length=80), nullable=False),
        sa.Column('judge_instructions', sa.Text(), nullable=False),
        sa.Column('generation_settings', sa.JSON(), nullable=False),
        sa.Column('reference_mode', sa.String(length=16), nullable=False),
        sa.Column('reference_set_hash', sa.String(length=64), nullable=True),
        sa.Column('answer_set_hash', sa.String(length=64), nullable=False),
        sa.Column('answer_content_hash', sa.String(length=64), nullable=True),
        sa.Column('pairing_protocol', sa.String(length=80), nullable=False),
        sa.Column('pairings', sa.JSON(), nullable=False),
        sa.Column('generate_all_answers', sa.Boolean(), nullable=False),
        sa.Column('expected_answers', sa.Integer(), nullable=False),
        sa.Column('answer_count', sa.Integer(), nullable=False),
        sa.Column('prompt', sa.Text(), nullable=False),
        sa.Column('dataset_version', sa.Integer(), nullable=False),
        sa.Column('inputs', sa.JSON(), nullable=False),
        sa.Column('prices', sa.JSON(), nullable=False),
        sa.Column('max_pairs', sa.Integer(), nullable=False),
        sa.Column('total_pairs', sa.Integer(), nullable=False),
        sa.Column('completed_pairs', sa.Integer(), nullable=False),
        sa.Column('failed_pairs', sa.Integer(), nullable=False),
        sa.Column('budget_usd', sa.Numeric(precision=16, scale=8), nullable=False),
        sa.Column('spent_usd', sa.Numeric(precision=16, scale=8), nullable=False),
        sa.Column('candidate_spent_usd', sa.Numeric(precision=16, scale=8), nullable=False),
        sa.Column('judge_spent_usd', sa.Numeric(precision=16, scale=8), nullable=False),
        sa.Column('cost_complete', sa.Boolean(), nullable=False),
        sa.Column('cancel_requested', sa.Boolean(), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('heartbeat_at', sa.DateTime(), nullable=True),
        sa.Column('completed_at', sa.DateTime(), nullable=True),
        sa.CheckConstraint("reference_mode IN ('blind','reference')", name='ck_platform_run_reference_mode'),
        sa.CheckConstraint("status IN ('queued','running','completed','failed','cancelled','budget_exhausted')", name='ck_platform_ai_status'),
        sa.CheckConstraint('budget_usd > 0 AND spent_usd >= 0', name='ck_platform_ai_budget'),
        sa.ForeignKeyConstraint(['created_by'], ['user.id'], ),
        sa.ForeignKeyConstraint(['evaluation_id'], ['platform_evaluation.id'], ),
        sa.ForeignKeyConstraint(['source_run_id'], ['platform_ai_run.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('created_by', 'request_id', name='uq_platform_ai_request')
        )
    if 'platform_ai_run' not in existing:
        op.create_index(op.f('ix_platform_ai_run_evaluation_id'), 'platform_ai_run', ['evaluation_id'], unique=False)
        op.create_index('uq_platform_active_ai_run', 'platform_ai_run', ['evaluation_id'], unique=True, postgresql_where=sa.text("status IN ('queued','running')"), sqlite_where=sa.text("status IN ('queued','running')"))
    if 'platform_case_contribution' not in existing:
        op.create_table('platform_case_contribution',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('evaluation_id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('filename', sa.String(length=180), nullable=True),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('cases', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('review_note', sa.Text(), nullable=True),
        sa.Column('reviewed_by', sa.String(), nullable=True),
        sa.Column('reviewed_at', sa.DateTime(), nullable=True),
        sa.Column('dataset_version', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('pending','accepted','rejected')", name='ck_platform_case_status'),
        sa.ForeignKeyConstraint(['evaluation_id'], ['platform_evaluation.id'], ),
        sa.ForeignKeyConstraint(['reviewed_by'], ['user.id'], ),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
    if 'platform_case_contribution' not in existing:
        op.create_index(op.f('ix_platform_case_contribution_evaluation_id'), 'platform_case_contribution', ['evaluation_id'], unique=False)
    if 'platform_dataset_version' not in existing:
        op.create_table('platform_dataset_version',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('evaluation_id', sa.UUID(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('cases', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['created_by'], ['user.id'], ),
        sa.ForeignKeyConstraint(['evaluation_id'], ['platform_evaluation.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('evaluation_id', 'version', name='uq_platform_dataset_version')
        )
    if 'platform_dataset_version' not in existing:
        op.create_index(op.f('ix_platform_dataset_version_evaluation_id'), 'platform_dataset_version', ['evaluation_id'], unique=False)
    if 'platform_evaluation_member' not in existing:
        op.create_table('platform_evaluation_member',
        sa.Column('evaluation_id', sa.UUID(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('added_by', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['added_by'], ['user.id'], ),
        sa.ForeignKeyConstraint(['evaluation_id'], ['platform_evaluation.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
        sa.PrimaryKeyConstraint('evaluation_id', 'user_id')
        )
    if 'platform_ai_answer' not in existing:
        op.create_table('platform_ai_answer',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('run_id', sa.UUID(), nullable=False),
        sa.Column('input_id', sa.String(length=100), nullable=False),
        sa.Column('model_id', sa.String(), nullable=False),
        sa.Column('output', sa.Text(), nullable=False),
        sa.Column('output_sha256', sa.String(length=64), nullable=False),
        sa.Column('usage', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['run_id'], ['platform_ai_run.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'input_id', 'model_id', name='uq_platform_ai_answer')
        )
    if 'platform_ai_answer' not in existing:
        op.create_index(op.f('ix_platform_ai_answer_run_id'), 'platform_ai_answer', ['run_id'], unique=False)
    if 'platform_ai_comparison' not in existing:
        op.create_table('platform_ai_comparison',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('run_id', sa.UUID(), nullable=False),
        sa.Column('sequence', sa.Integer(), nullable=False),
        sa.Column('input_text', sa.Text(), nullable=False),
        sa.Column('input_id', sa.String(length=100), nullable=False),
        sa.Column('model_a', sa.String(), nullable=False),
        sa.Column('model_b', sa.String(), nullable=False),
        sa.Column('output_a', sa.Text(), nullable=True),
        sa.Column('output_b', sa.Text(), nullable=True),
        sa.Column('usage_a', sa.JSON(), nullable=True),
        sa.Column('usage_b', sa.JSON(), nullable=True),
        sa.Column('judgements', sa.JSON(), nullable=False),
        sa.Column('result', sa.String(length=16), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('completed_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['run_id'], ['platform_ai_run.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_id', 'sequence', name='uq_platform_ai_sequence')
        )
    if 'platform_ai_comparison' not in existing:
        op.create_index(op.f('ix_platform_ai_comparison_run_id'), 'platform_ai_comparison', ['run_id'], unique=False)


def downgrade():
    existing = set() if op.get_context().as_sql else set(sa.inspect(op.get_bind()).get_table_names())
    if op.get_context().as_sql or 'platform_ai_comparison' in existing:
        op.drop_index(op.f('ix_platform_ai_comparison_run_id'), table_name='platform_ai_comparison')
    if op.get_context().as_sql or 'platform_ai_comparison' in existing:
        op.drop_table('platform_ai_comparison')
    if op.get_context().as_sql or 'platform_ai_answer' in existing:
        op.drop_index(op.f('ix_platform_ai_answer_run_id'), table_name='platform_ai_answer')
    if op.get_context().as_sql or 'platform_ai_answer' in existing:
        op.drop_table('platform_ai_answer')
    if op.get_context().as_sql or 'platform_evaluation_member' in existing:
        op.drop_table('platform_evaluation_member')
    if op.get_context().as_sql or 'platform_dataset_version' in existing:
        op.drop_index(op.f('ix_platform_dataset_version_evaluation_id'), table_name='platform_dataset_version')
    if op.get_context().as_sql or 'platform_dataset_version' in existing:
        op.drop_table('platform_dataset_version')
    if op.get_context().as_sql or 'platform_case_contribution' in existing:
        op.drop_index(op.f('ix_platform_case_contribution_evaluation_id'), table_name='platform_case_contribution')
    if op.get_context().as_sql or 'platform_case_contribution' in existing:
        op.drop_table('platform_case_contribution')
    if op.get_context().as_sql or 'platform_ai_run' in existing:
        op.drop_index('uq_platform_active_ai_run', table_name='platform_ai_run', postgresql_where=sa.text("status IN ('queued','running')"), sqlite_where=sa.text("status IN ('queued','running')"))
        op.drop_index(op.f('ix_platform_ai_run_evaluation_id'), table_name='platform_ai_run')
    if op.get_context().as_sql or 'platform_ai_run' in existing:
        op.drop_table('platform_ai_run')
    if op.get_context().as_sql or 'platform_evaluation' in existing:
        op.drop_index(op.f('ix_platform_evaluation_owner_id'), table_name='platform_evaluation')
    if op.get_context().as_sql or 'platform_evaluation' in existing:
        op.drop_table('platform_evaluation')
    if op.get_context().as_sql or 'platform_resource_suggestion' in existing:
        op.drop_table('platform_resource_suggestion')
    if op.get_context().as_sql or 'platform_funding_snapshot' in existing:
        op.drop_table('platform_funding_snapshot')
    if op.get_context().as_sql or 'platform_funding_pledge' in existing:
        op.drop_table('platform_funding_pledge')
