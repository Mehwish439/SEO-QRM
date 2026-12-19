"""verified competitors and structured recommendations (AI Keyword Research)

Only adds columns. Every new column is nullable or has a server default, so existing competitors and
recommendations are kept unchanged (existing recommendations become source='audit').

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-09 12:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('competitors') as batch:
        batch.add_column(sa.Column('source', sa.String(length=30), nullable=False, server_default='manual'))
        batch.add_column(sa.Column('kind', sa.String(length=10), nullable=True))
        batch.add_column(sa.Column('location', sa.String(length=255), nullable=True))
        batch.add_column(sa.Column('services', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('details', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('verified_at', sa.DateTime(), nullable=True))
    with op.batch_alter_table('recommendations') as batch:
        batch.add_column(sa.Column('source', sa.String(length=20), nullable=False, server_default='audit'))
        batch.add_column(sa.Column('current_situation', sa.Text(), nullable=True))
        batch.add_column(sa.Column('supporting_data', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('steps', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('expected_benefit', sa.Text(), nullable=True))
        batch.add_column(sa.Column('related_keywords', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('related_pages', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('confidence', sa.String(length=10), nullable=True))
        batch.add_column(sa.Column('evidence_source', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('recommendations') as batch:
        for col in ('evidence_source', 'confidence', 'related_pages', 'related_keywords', 'expected_benefit', 'steps', 'supporting_data',
                    'current_situation', 'source'):
            batch.drop_column(col)
    with op.batch_alter_table('competitors') as batch:
        for col in ('verified_at', 'details', 'services', 'location', 'kind', 'source'):
            batch.drop_column(col)
