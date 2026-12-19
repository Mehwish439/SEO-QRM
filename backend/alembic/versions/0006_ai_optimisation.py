"""AI optimisation: opportunities, proposed changes, variations, page versions, approval log and measurements

Only creates new tables; existing data is untouched.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10 12:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'opt_opportunities',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('type', sa.String(40), nullable=False),
        sa.Column('fingerprint', sa.String(64), nullable=False),
        sa.Column('url', sa.String(2048), nullable=True),
        sa.Column('query', sa.String(700), nullable=True),
        sa.Column('title', sa.String(300), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('data_sources', sa.JSON(), nullable=False),
        sa.Column('priority', sa.Integer(), nullable=False),
        sa.Column('difficulty', sa.String(10), nullable=False),
        sa.Column('impact', sa.String(10), nullable=False),
        sa.Column('impact_basis', sa.Text(), nullable=False),
        sa.Column('confidence', sa.String(10), nullable=False),
        sa.Column('confidence_reason', sa.Text(), nullable=False),
        sa.Column('high_impact_change', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(12), nullable=False),
        sa.Column('ai_explanation', sa.Text(), nullable=True),
        sa.Column('ai_provider', sa.String(80), nullable=True),
        sa.Column('crawl_id', sa.Integer(), nullable=True),
        sa.Column('first_seen_at', sa.DateTime(), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(), nullable=False),
        sa.Column('resolved_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_opt_opportunities_site_id', 'opt_opportunities', ['site_id'])
    op.create_index('ix_opt_opportunities_site_fp', 'opt_opportunities', ['site_id', 'fingerprint'], unique=True)
    op.create_index('ix_opt_opportunities_site_status', 'opt_opportunities', ['site_id', 'status'])

    op.create_table(
        'opt_changes',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('opportunity_id', sa.Integer(), sa.ForeignKey('opt_opportunities.id', ondelete='SET NULL'), nullable=True),
        sa.Column('url', sa.String(2048), nullable=False),
        sa.Column('element', sa.String(30), nullable=False),
        sa.Column('original_value', sa.Text(), nullable=True),
        sa.Column('proposed_value', sa.Text(), nullable=False),
        sa.Column('rationale', sa.Text(), nullable=False),
        sa.Column('details', sa.JSON(), nullable=False),
        sa.Column('target_query', sa.String(700), nullable=True),
        sa.Column('high_impact', sa.Boolean(), nullable=False),
        sa.Column('status', sa.String(15), nullable=False),
        sa.Column('source', sa.String(10), nullable=False),
        sa.Column('ai_provider', sa.String(80), nullable=True),
        sa.Column('applied_via', sa.String(20), nullable=True),
        sa.Column('applied_at', sa.DateTime(), nullable=True),
        sa.Column('baseline', sa.JSON(), nullable=False),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_opt_changes_site_id', 'opt_changes', ['site_id'])
    op.create_index('ix_opt_changes_opportunity_id', 'opt_changes', ['opportunity_id'])
    op.create_index('ix_opt_changes_site_status', 'opt_changes', ['site_id', 'status'])

    op.create_table(
        'opt_variations',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('change_id', sa.Integer(), sa.ForeignKey('opt_changes.id', ondelete='CASCADE'), nullable=False),
        sa.Column('label', sa.String(10), nullable=False),
        sa.Column('value', sa.Text(), nullable=False),
        sa.Column('rationale', sa.Text(), nullable=False),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('selected', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_opt_variations_change_id', 'opt_variations', ['change_id'])

    op.create_table(
        'opt_page_versions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('change_id', sa.Integer(), sa.ForeignKey('opt_changes.id', ondelete='SET NULL'), nullable=True),
        sa.Column('url', sa.String(2048), nullable=False),
        sa.Column('element', sa.String(30), nullable=False),
        sa.Column('value', sa.Text(), nullable=True),
        sa.Column('kind', sa.String(12), nullable=False),
        sa.Column('note', sa.String(500), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_opt_page_versions_site_id', 'opt_page_versions', ['site_id'])
    op.create_index('ix_opt_page_versions_change_id', 'opt_page_versions', ['change_id'])

    op.create_table(
        'opt_audit_log',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('entity', sa.String(20), nullable=False),
        sa.Column('entity_id', sa.Integer(), nullable=False),
        sa.Column('action', sa.String(30), nullable=False),
        sa.Column('from_status', sa.String(15), nullable=True),
        sa.Column('to_status', sa.String(15), nullable=True),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_opt_audit_log_site_id', 'opt_audit_log', ['site_id'])
    op.create_index('ix_opt_audit_log_entity', 'opt_audit_log', ['entity', 'entity_id'])

    op.create_table(
        'opt_measurements',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('change_id', sa.Integer(), sa.ForeignKey('opt_changes.id', ondelete='CASCADE'), nullable=False),
        sa.Column('window_days', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(15), nullable=False),
        sa.Column('before', sa.JSON(), nullable=False),
        sa.Column('after', sa.JSON(), nullable=False),
        sa.Column('site_before', sa.JSON(), nullable=False),
        sa.Column('site_after', sa.JSON(), nullable=False),
        sa.Column('confounders', sa.JSON(), nullable=False),
        sa.Column('verdict', sa.String(20), nullable=False),
        sa.Column('measured_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_opt_measurements_change_id', 'opt_measurements', ['change_id'])
    op.create_index('ix_opt_measurements_change_window', 'opt_measurements', ['change_id', 'window_days'], unique=True)


def downgrade() -> None:
    for t in ('opt_measurements', 'opt_audit_log', 'opt_page_versions', 'opt_variations', 'opt_changes', 'opt_opportunities'):
        op.drop_table(t)
