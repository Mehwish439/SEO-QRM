"""AI provider credentials and task routing

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-24 08:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('ai_credentials',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('provider', sa.String(length=30), nullable=False),
    sa.Column('encrypted_key', sa.Text(), nullable=False),
    sa.Column('default_model', sa.String(length=120), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_ai_credentials_owner_id'), 'ai_credentials', ['owner_id'], unique=False)
    op.create_index('ix_ai_credentials_owner_provider', 'ai_credentials', ['owner_id', 'provider'], unique=True)
    op.create_table('ai_task_routes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('owner_id', sa.Integer(), nullable=False),
    sa.Column('task', sa.String(length=40), nullable=False),
    sa.Column('provider', sa.String(length=30), nullable=False),
    sa.Column('model', sa.String(length=120), nullable=True),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_ai_task_routes_owner_id'), 'ai_task_routes', ['owner_id'], unique=False)
    op.create_index('ix_ai_task_routes_owner_task', 'ai_task_routes', ['owner_id', 'task'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_ai_task_routes_owner_task', table_name='ai_task_routes')
    op.drop_index(op.f('ix_ai_task_routes_owner_id'), table_name='ai_task_routes')
    op.drop_table('ai_task_routes')
    op.drop_index('ix_ai_credentials_owner_provider', table_name='ai_credentials')
    op.drop_index(op.f('ix_ai_credentials_owner_id'), table_name='ai_credentials')
    op.drop_table('ai_credentials')
