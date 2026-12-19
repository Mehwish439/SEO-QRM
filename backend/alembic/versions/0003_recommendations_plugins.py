"""recommendations (AI SEO Agent / Action Center) and plugin connections

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-24 09:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('recommendations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('site_id', sa.Integer(), nullable=False),
    sa.Column('rule_id', sa.String(length=60), nullable=False),
    sa.Column('url', sa.String(length=2048), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('severity', sa.String(length=10), nullable=False),
    sa.Column('category', sa.String(length=30), nullable=False),
    sa.Column('priority', sa.Integer(), nullable=False),
    sa.Column('impact', sa.String(length=10), nullable=False),
    sa.Column('difficulty', sa.String(length=10), nullable=False),
    sa.Column('status', sa.String(length=15), nullable=False),
    sa.Column('problem', sa.Text(), nullable=False),
    sa.Column('why', sa.Text(), nullable=False),
    sa.Column('fix', sa.Text(), nullable=False),
    sa.Column('details', sa.JSON(), nullable=False),
    sa.Column('ai_suggestion', sa.Text(), nullable=True),
    sa.Column('ai_provider', sa.String(length=40), nullable=True),
    sa.Column('notes', sa.Text(), nullable=False),
    sa.Column('first_seen_crawl_id', sa.Integer(), nullable=True),
    sa.Column('last_seen_crawl_id', sa.Integer(), nullable=True),
    sa.Column('detected_fixed', sa.Boolean(), nullable=False),
    sa.Column('verification', sa.String(length=25), nullable=False),
    sa.Column('applied_at', sa.DateTime(), nullable=True),
    sa.Column('verified_crawl_id', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['site_id'], ['sites.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_recommendations_site_id'), 'recommendations', ['site_id'], unique=False)
    op.create_index('ix_recommendations_site_rule_url', 'recommendations', ['site_id', 'rule_id', 'url'], unique=True)
    op.create_index('ix_recommendations_site_status', 'recommendations', ['site_id', 'status'], unique=False)
    op.create_table('plugin_connections',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('plugin', sa.String(length=40), nullable=False),
    sa.Column('status', sa.String(length=15), nullable=False),
    sa.Column('encrypted_credentials', sa.Text(), nullable=False),
    sa.Column('config', sa.JSON(), nullable=False),
    sa.Column('last_tested_at', sa.DateTime(), nullable=True),
    sa.Column('last_error', sa.String(length=500), nullable=True),
    sa.Column('last_import', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_plugin_connections_owner_id'), 'plugin_connections', ['owner_id'], unique=False)
    op.create_index('ix_plugin_connections_owner_plugin', 'plugin_connections', ['owner_id', 'plugin'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_plugin_connections_owner_plugin', table_name='plugin_connections')
    op.drop_index(op.f('ix_plugin_connections_owner_id'), table_name='plugin_connections')
    op.drop_table('plugin_connections')
    op.drop_index('ix_recommendations_site_status', table_name='recommendations')
    op.drop_index('ix_recommendations_site_rule_url', table_name='recommendations')
    op.drop_index(op.f('ix_recommendations_site_id'), table_name='recommendations')
    op.drop_table('recommendations')
