"""Saved SERP analyses with the selected target page and the collection time

Only creates a new table; existing data is untouched.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-11 14:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'serp_reports',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=True),
        sa.Column('keyword', sa.String(200), nullable=False),
        sa.Column('country', sa.String(2), nullable=False),
        sa.Column('lang', sa.String(2), nullable=False),
        sa.Column('target_url', sa.String(2048), nullable=True),
        sa.Column('provider', sa.String(20), nullable=False),
        sa.Column('collected_at', sa.DateTime(), nullable=True),
        sa.Column('result', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_serp_reports_owner_id', 'serp_reports', ['owner_id'])
    op.create_index('ix_serp_reports_site_id', 'serp_reports', ['site_id'])


def downgrade() -> None:
    op.drop_index('ix_serp_reports_site_id', table_name='serp_reports')
    op.drop_index('ix_serp_reports_owner_id', table_name='serp_reports')
    op.drop_table('serp_reports')
