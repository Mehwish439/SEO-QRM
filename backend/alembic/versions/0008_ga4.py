"""Google Analytics 4: the property chosen per site (with sync state) and imported daily data

Only creates new tables; existing data is untouched.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-11 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'ga4_links',
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('property_id', sa.String(32), nullable=False),
        sa.Column('property_name', sa.String(300), nullable=False),
        sa.Column('account_name', sa.String(300), nullable=False),
        sa.Column('selected_by', sa.Integer(), nullable=True),
        sa.Column('selected_at', sa.DateTime(), nullable=False),
        sa.Column('last_tested_at', sa.DateTime(), nullable=True),
        sa.Column('last_sync_at', sa.DateTime(), nullable=True),
        sa.Column('last_sync_status', sa.String(20), nullable=False),
        sa.Column('last_error', sa.Text(), nullable=False),
        sa.Column('synced_start', sa.Date(), nullable=True),
        sa.Column('synced_end', sa.Date(), nullable=True),
        sa.Column('meta', sa.JSON(), nullable=False),
    )
    op.create_table(
        'ga4_rows',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('report', sa.String(16), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('dim', sa.String(1024), nullable=False),
        sa.Column('channel', sa.String(64), nullable=False),
        sa.Column('total_users', sa.Float(), nullable=True),
        sa.Column('active_users', sa.Float(), nullable=True),
        sa.Column('new_users', sa.Float(), nullable=True),
        sa.Column('sessions', sa.Float(), nullable=True),
        sa.Column('engaged_sessions', sa.Float(), nullable=True),
        sa.Column('engagement_seconds', sa.Float(), nullable=True),
        sa.Column('views', sa.Float(), nullable=True),
        sa.Column('key_events', sa.Float(), nullable=True),
    )
    op.create_index('ux_ga4_rows_key', 'ga4_rows', ['site_id', 'report', 'day', 'dim', 'channel'], unique=True)
    op.create_index('ix_ga4_rows_site_report_day', 'ga4_rows', ['site_id', 'report', 'day'])


def downgrade() -> None:
    op.drop_index('ix_ga4_rows_site_report_day', table_name='ga4_rows')
    op.drop_index('ux_ga4_rows_key', table_name='ga4_rows')
    op.drop_table('ga4_rows')
    op.drop_table('ga4_links')
