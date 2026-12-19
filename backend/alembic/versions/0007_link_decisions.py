"""Link decisions: a user's recorded verdict on a link destination (e.g. false positive), with its evidence and history

Only creates a new table; existing data is untouched.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10 18:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'link_decisions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('url', sa.String(2048), nullable=False),
        sa.Column('decision', sa.String(20), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('crawl_id', sa.Integer(), nullable=True),
        sa.Column('decided_by', sa.Integer(), nullable=True),
        sa.Column('decided_at', sa.DateTime(), nullable=False),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.Column('revoked_by', sa.Integer(), nullable=True),
        sa.Column('revoke_note', sa.Text(), nullable=False),
    )
    op.create_index('ix_link_decisions_site_id', 'link_decisions', ['site_id'])


def downgrade() -> None:
    op.drop_index('ix_link_decisions_site_id', table_name='link_decisions')
    op.drop_table('link_decisions')
