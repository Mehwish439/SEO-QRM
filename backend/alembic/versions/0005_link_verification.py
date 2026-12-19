"""link verification: category, final destination, redirect chain and check time per link

Only adds nullable columns, so links of existing crawls are kept unchanged (their category stays empty and the
old status/error columns are used for them).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-09 16:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('links') as batch:
        batch.add_column(sa.Column('category', sa.String(length=24), nullable=True))
        batch.add_column(sa.Column('final_url', sa.String(length=2048), nullable=True))
        batch.add_column(sa.Column('redirect_chain', sa.JSON(), nullable=True))
        batch.add_column(sa.Column('checked_at', sa.String(length=32), nullable=True))
        batch.add_column(sa.Column('check_method', sa.String(length=8), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('links') as batch:
        for col in ('check_method', 'checked_at', 'redirect_chain', 'final_url', 'category'):
            batch.drop_column(col)
