"""WordPress automation: connections, synced pages, sync history, publishing operations, snapshots, comparisons, and
version-bound approval columns on opt_changes

Adds tables and nullable/defaulted columns only; existing rows are untouched. ``downgrade`` removes exactly what this adds.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-16 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'wp_connections',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False, unique=True),
        sa.Column('base_url', sa.String(2048), nullable=False),
        sa.Column('username', sa.String(255), nullable=False),
        sa.Column('encrypted_credentials', sa.Text(), nullable=False, server_default=''),
        sa.Column('status', sa.String(20), nullable=False, server_default='untested'),
        sa.Column('last_error', sa.String(500), nullable=True),
        sa.Column('last_tested_at', sa.DateTime(), nullable=True),
        sa.Column('capabilities', sa.JSON(), nullable=False),
        sa.Column('last_sync_at', sa.DateTime(), nullable=True),
        sa.Column('last_sync_cursor', sa.String(40), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_wp_connections_owner_id', 'wp_connections', ['owner_id'])

    op.create_table(
        'wp_pages',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('connection_id', sa.Integer(), sa.ForeignKey('wp_connections.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('wp_id', sa.Integer(), nullable=False),
        sa.Column('wp_type', sa.String(20), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('title', sa.Text(), nullable=False, server_default=''),
        sa.Column('slug', sa.String(400), nullable=False, server_default=''),
        sa.Column('link', sa.String(2048), nullable=False, server_default=''),
        sa.Column('modified_gmt', sa.String(40), nullable=True),
        sa.Column('content_raw', sa.Text(), nullable=False, server_default=''),
        sa.Column('content_hash', sa.String(64), nullable=False, server_default=''),
        sa.Column('excerpt', sa.Text(), nullable=False, server_default=''),
        sa.Column('seo', sa.JSON(), nullable=False),
        sa.Column('headings', sa.JSON(), nullable=False),
        sa.Column('images', sa.JSON(), nullable=False),
        sa.Column('internal_links', sa.JSON(), nullable=False),
        sa.Column('featured_media', sa.JSON(), nullable=False),
        sa.Column('categories', sa.JSON(), nullable=False),
        sa.Column('tags', sa.JSON(), nullable=False),
        sa.Column('word_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('audit', sa.JSON(), nullable=False),
        sa.Column('analyzed_at', sa.DateTime(), nullable=True),
        sa.Column('synced_at', sa.DateTime(), nullable=False),
        sa.Column('removed_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_wp_pages_connection_id', 'wp_pages', ['connection_id'])
    op.create_index('ix_wp_pages_site_id', 'wp_pages', ['site_id'])
    op.create_index('ix_wp_pages_conn_item', 'wp_pages', ['connection_id', 'wp_type', 'wp_id'], unique=True)

    op.create_table(
        'wp_sync_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('connection_id', sa.Integer(), sa.ForeignKey('wp_connections.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('mode', sa.String(12), nullable=False, server_default='full'),
        sa.Column('status', sa.String(12), nullable=False, server_default='running'),
        sa.Column('counts', sa.JSON(), nullable=False),
        sa.Column('errors', sa.JSON(), nullable=False),
        sa.Column('job_id', sa.Integer(), nullable=True),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_wp_sync_runs_connection_id', 'wp_sync_runs', ['connection_id'])
    op.create_index('ix_wp_sync_runs_site_id', 'wp_sync_runs', ['site_id'])

    op.create_table(
        'wp_operations',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('op_uid', sa.String(36), nullable=False, unique=True),
        sa.Column('idempotency_key', sa.String(120), nullable=False, unique=True),
        sa.Column('kind', sa.String(12), nullable=False),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('connection_id', sa.Integer(), sa.ForeignKey('wp_connections.id', ondelete='CASCADE'), nullable=False),
        sa.Column('wp_page_id', sa.Integer(), sa.ForeignKey('wp_pages.id', ondelete='CASCADE'), nullable=False),
        sa.Column('change_id', sa.Integer(), sa.ForeignKey('opt_changes.id', ondelete='SET NULL'), nullable=True),
        sa.Column('target_operation_id', sa.Integer(), nullable=True),
        sa.Column('approved_version', sa.Integer(), nullable=True),
        sa.Column('status', sa.String(20), nullable=False, server_default='queued'),
        sa.Column('error_kind', sa.String(20), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('fields', sa.JSON(), nullable=False),
        sa.Column('verification', sa.JSON(), nullable=False),
        sa.Column('before_modified', sa.String(40), nullable=True),
        sa.Column('after_modified', sa.String(40), nullable=True),
        sa.Column('backup_snapshot_id', sa.Integer(), nullable=True),
        sa.Column('after_snapshot_id', sa.Integer(), nullable=True),
        sa.Column('job_id', sa.Integer(), nullable=True),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('started_at', sa.DateTime(), nullable=True),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
    )
    op.create_index('ix_wp_operations_site_id', 'wp_operations', ['site_id'])
    op.create_index('ix_wp_operations_connection_id', 'wp_operations', ['connection_id'])
    op.create_index('ix_wp_operations_wp_page_id', 'wp_operations', ['wp_page_id'])
    op.create_index('ix_wp_operations_change_id', 'wp_operations', ['change_id'])
    op.create_index('ix_wp_operations_page_status', 'wp_operations', ['wp_page_id', 'status'])

    op.create_table(
        'wp_snapshots',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('wp_page_id', sa.Integer(), sa.ForeignKey('wp_pages.id', ondelete='CASCADE'), nullable=False),
        sa.Column('operation_id', sa.Integer(), nullable=True),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('url', sa.String(2048), nullable=False),
        sa.Column('wp', sa.JSON(), nullable=False),
        sa.Column('public', sa.JSON(), nullable=False),
        sa.Column('audit', sa.JSON(), nullable=False),
        sa.Column('keywords', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_wp_snapshots_site_id', 'wp_snapshots', ['site_id'])
    op.create_index('ix_wp_snapshots_wp_page_id', 'wp_snapshots', ['wp_page_id'])
    op.create_index('ix_wp_snapshots_operation_id', 'wp_snapshots', ['operation_id'])

    op.create_table(
        'seo_comparisons',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('wp_page_id', sa.Integer(), sa.ForeignKey('wp_pages.id', ondelete='CASCADE'), nullable=False),
        sa.Column('operation_id', sa.Integer(), sa.ForeignKey('wp_operations.id', ondelete='CASCADE'), nullable=False, unique=True),
        sa.Column('before_snapshot_id', sa.Integer(), nullable=False),
        sa.Column('after_snapshot_id', sa.Integer(), nullable=False),
        sa.Column('before_score', sa.Float(), nullable=True),
        sa.Column('after_score', sa.Float(), nullable=True),
        sa.Column('score_delta', sa.Float(), nullable=True),
        sa.Column('resolved', sa.JSON(), nullable=False),
        sa.Column('introduced', sa.JSON(), nullable=False),
        sa.Column('remaining', sa.JSON(), nullable=False),
        sa.Column('changes', sa.JSON(), nullable=False),
        sa.Column('note', sa.Text(), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_seo_comparisons_site_id', 'seo_comparisons', ['site_id'])
    op.create_index('ix_seo_comparisons_wp_page_id', 'seo_comparisons', ['wp_page_id'])

    with op.batch_alter_table('opt_changes') as batch:
        batch.add_column(sa.Column('version', sa.Integer(), nullable=False, server_default='1'))
        batch.add_column(sa.Column('approved_version', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('approved_hash', sa.String(64), nullable=True))
        batch.add_column(sa.Column('approved_by', sa.Integer(), nullable=True))
        batch.add_column(sa.Column('approved_at', sa.DateTime(), nullable=True))
        batch.add_column(sa.Column('rejection_reason', sa.Text(), nullable=True))
        batch.add_column(sa.Column('wp_page_id', sa.Integer(), nullable=True))
        batch.create_foreign_key('fk_opt_changes_wp_page_id', 'wp_pages', ['wp_page_id'], ['id'], ondelete='SET NULL')
        batch.create_index('ix_opt_changes_wp_page_id', ['wp_page_id'])


def downgrade() -> None:
    with op.batch_alter_table('opt_changes') as batch:
        batch.drop_index('ix_opt_changes_wp_page_id')
        batch.drop_constraint('fk_opt_changes_wp_page_id', type_='foreignkey')
        for col in ('wp_page_id', 'rejection_reason', 'approved_at', 'approved_by', 'approved_hash', 'approved_version', 'version'):
            batch.drop_column(col)
    op.drop_table('seo_comparisons')
    op.drop_table('wp_snapshots')
    op.drop_table('wp_operations')
    op.drop_table('wp_sync_runs')
    op.drop_table('wp_pages')
    op.drop_table('wp_connections')
