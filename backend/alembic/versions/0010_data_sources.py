"""Administrator-managed search and trends data sources and their normalized results

Only creates new tables; existing data is untouched.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-12 14:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'data_sources',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('key', sa.String(80), nullable=False, unique=True),
        sa.Column('provider', sa.String(40), nullable=False),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('encrypted_credentials', sa.Text(), nullable=False, server_default=''),
        sa.Column('status', sa.String(20), nullable=False, server_default='not_tested'),
        sa.Column('last_error', sa.String(500), nullable=True),
        sa.Column('last_tested_at', sa.DateTime(), nullable=True),
        sa.Column('last_sync_at', sa.DateTime(), nullable=True),
        sa.Column('last_success_at', sa.DateTime(), nullable=True),
        sa.Column('last_sync', sa.JSON(), nullable=False),
        sa.Column('next_sync_at', sa.DateTime(), nullable=True),
        sa.Column('updated_by', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'data_source_items',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('source_key', sa.String(80), nullable=False),
        sa.Column('provider', sa.String(40), nullable=False),
        sa.Column('metric', sa.String(40), nullable=False),
        sa.Column('term', sa.String(500), nullable=False),
        sa.Column('value', sa.Float(), nullable=True),
        sa.Column('value_label', sa.String(60), nullable=True),
        sa.Column('unit', sa.String(40), nullable=True),
        sa.Column('geo', sa.String(10), nullable=True),
        sa.Column('language', sa.String(10), nullable=True),
        sa.Column('observed_at', sa.DateTime(), nullable=True),
        sa.Column('fetched_at', sa.DateTime(), nullable=False),
        sa.Column('url', sa.String(2048), nullable=True),
        sa.Column('raw', sa.JSON(), nullable=False),
    )
    op.create_index('ix_data_source_items_source', 'data_source_items', ['source_key', 'fetched_at'])
    op.create_index('ix_data_source_items_term', 'data_source_items', ['term'])


def downgrade() -> None:
    op.drop_index('ix_data_source_items_term', table_name='data_source_items')
    op.drop_index('ix_data_source_items_source', table_name='data_source_items')
    op.drop_table('data_source_items')
    op.drop_table('data_sources')
