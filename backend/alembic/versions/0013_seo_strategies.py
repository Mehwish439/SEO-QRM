"""AI SEO strategies and their history

Additive only: two new tables (``seo_strategies``, ``seo_strategy_events``). No existing table, column or row is read, changed or
deleted. ``downgrade`` drops exactly these two tables.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-24 12:00:00
"""
import sqlalchemy as sa

from alembic import op

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'seo_strategies',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('job_id', sa.Integer(), nullable=True),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('category', sa.String(30), nullable=False),
        sa.Column('objective', sa.Text(), nullable=False),
        sa.Column('problem', sa.Text(), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('urls', sa.JSON(), nullable=False),
        sa.Column('keywords', sa.JSON(), nullable=False),
        sa.Column('actions', sa.JSON(), nullable=False),
        sa.Column('dependencies', sa.JSON(), nullable=False),
        sa.Column('success_criteria', sa.JSON(), nullable=False),
        sa.Column('impact_direction', sa.Text(), nullable=False),
        sa.Column('difficulty', sa.String(10), nullable=False),
        sa.Column('priority', sa.String(10), nullable=False),
        sa.Column('priority_score', sa.Integer(), nullable=False),
        sa.Column('priority_detail', sa.JSON(), nullable=False),
        sa.Column('ai_priority', sa.String(10), nullable=True),
        sa.Column('ai_priority_reason', sa.Text(), nullable=True),
        sa.Column('opportunity_ids', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('outcome', sa.String(20), nullable=True),
        sa.Column('notes', sa.Text(), nullable=False),
        sa.Column('edited', sa.Boolean(), nullable=False),
        sa.Column('ai_provider', sa.String(40), nullable=True),
        sa.Column('ai_model', sa.String(120), nullable=True),
        sa.Column('ai_run_uid', sa.String(36), nullable=True),
        sa.Column('prompt_version', sa.String(80), nullable=True),
        sa.Column('baseline', sa.JSON(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('completed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_seo_strategies_site_id', 'seo_strategies', ['site_id'])
    op.create_index('ix_seo_strategies_category', 'seo_strategies', ['category'])
    op.create_index('ix_seo_strategies_priority', 'seo_strategies', ['priority'])
    op.create_index('ix_seo_strategies_status', 'seo_strategies', ['status'])
    op.create_index('ix_seo_strategies_created_at', 'seo_strategies', ['created_at'])

    op.create_table(
        'seo_strategy_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('strategy_id', sa.Integer(), sa.ForeignKey('seo_strategies.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('from_status', sa.String(20), nullable=True),
        sa.Column('to_status', sa.String(20), nullable=True),
        sa.Column('changes', sa.JSON(), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_seo_strategy_events_strategy_id', 'seo_strategy_events', ['strategy_id'])
    op.create_index('ix_seo_strategy_events_site_id', 'seo_strategy_events', ['site_id'])


def downgrade() -> None:
    op.drop_index('ix_seo_strategy_events_site_id', table_name='seo_strategy_events')
    op.drop_index('ix_seo_strategy_events_strategy_id', table_name='seo_strategy_events')
    op.drop_table('seo_strategy_events')
    for ix in ('created_at', 'status', 'priority', 'category', 'site_id'):
        op.drop_index(f'ix_seo_strategies_{ix}', table_name='seo_strategies')
    op.drop_table('seo_strategies')
