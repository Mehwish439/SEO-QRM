"""AI run records, optional per-task AI fallback, website knowledge profiles, and AI provenance columns on opt_changes

Additive only: three new tables and three nullable columns. Existing rows are not read, changed or deleted (the new columns
stay empty on them). ``downgrade`` removes exactly what this adds.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-17 12:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'ai_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('run_uid', sa.String(36), nullable=False, unique=True),
        sa.Column('owner_id', sa.Integer(), nullable=True),
        sa.Column('site_id', sa.Integer(), nullable=True),
        sa.Column('job_id', sa.Integer(), nullable=True),
        sa.Column('task', sa.String(60), nullable=False),
        sa.Column('provider', sa.String(40), nullable=False),
        sa.Column('model', sa.String(120), nullable=True),
        sa.Column('prompt_version', sa.String(80), nullable=False),
        sa.Column('system_sha', sa.String(16), nullable=False),
        sa.Column('prompt_sha', sa.String(16), nullable=False),
        sa.Column('prompt_chars', sa.Integer(), nullable=False),
        sa.Column('output_chars', sa.Integer(), nullable=False),
        sa.Column('output', sa.Text(), nullable=True),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('error_kind', sa.String(40), nullable=True),
        sa.Column('error', sa.String(500), nullable=True),
        sa.Column('duration_ms', sa.Integer(), nullable=False),
        sa.Column('fallback_of', sa.String(36), nullable=True),
        sa.Column('validation', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_ai_runs_owner_id', 'ai_runs', ['owner_id'])
    op.create_index('ix_ai_runs_site_id', 'ai_runs', ['site_id'])
    op.create_index('ix_ai_runs_created_at', 'ai_runs', ['created_at'])

    op.create_table(
        'ai_task_fallbacks',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('task', sa.String(40), nullable=False),
        sa.Column('provider', sa.String(30), nullable=False),
        sa.Column('model', sa.String(120), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_ai_task_fallbacks_owner_id', 'ai_task_fallbacks', ['owner_id'])
    op.create_index('ix_ai_task_fallbacks_owner_task', 'ai_task_fallbacks', ['owner_id', 'task'], unique=True)

    op.create_table(
        'site_profiles',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('origin', sa.String(20), nullable=False),
        sa.Column('crawl_id', sa.Integer(), nullable=True),
        sa.Column('profile', sa.JSON(), nullable=False),
        sa.Column('stats', sa.JSON(), nullable=False),
        sa.Column('ai_run_uid', sa.String(36), nullable=True),
        sa.Column('ai_provider', sa.String(40), nullable=True),
        sa.Column('ai_model', sa.String(120), nullable=True),
        sa.Column('prompt_version', sa.String(80), nullable=True),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_site_profiles_site_id', 'site_profiles', ['site_id'])
    op.create_index('ix_site_profiles_site_version', 'site_profiles', ['site_id', 'version'], unique=True)

    with op.batch_alter_table('opt_changes') as batch:
        batch.add_column(sa.Column('ai_model', sa.String(120), nullable=True))
        batch.add_column(sa.Column('prompt_version', sa.String(80), nullable=True))
        batch.add_column(sa.Column('ai_run_uid', sa.String(36), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('opt_changes') as batch:
        batch.drop_column('ai_run_uid')
        batch.drop_column('prompt_version')
        batch.drop_column('ai_model')
    op.drop_index('ix_site_profiles_site_version', table_name='site_profiles')
    op.drop_index('ix_site_profiles_site_id', table_name='site_profiles')
    op.drop_table('site_profiles')
    op.drop_index('ix_ai_task_fallbacks_owner_task', table_name='ai_task_fallbacks')
    op.drop_index('ix_ai_task_fallbacks_owner_id', table_name='ai_task_fallbacks')
    op.drop_table('ai_task_fallbacks')
    op.drop_index('ix_ai_runs_created_at', table_name='ai_runs')
    op.drop_index('ix_ai_runs_site_id', table_name='ai_runs')
    op.drop_index('ix_ai_runs_owner_id', table_name='ai_runs')
    op.drop_table('ai_runs')
