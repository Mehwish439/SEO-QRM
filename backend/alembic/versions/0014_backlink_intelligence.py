"""Backlink intelligence: import history, link prospects with outreach history, backlink provenance columns

Additive only. New tables ``backlink_imports``, ``link_prospects``, ``link_prospect_events``; new nullable columns on
``backlinks`` (provenance, attributes, verification) and ``seo_strategies.details``. No existing row is read, changed or deleted:
rows saved before 0014 keep every value and read the new columns as "not recorded". ``downgrade`` removes exactly these objects.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-24 14:00:00
"""
import sqlalchemy as sa

from alembic import op

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

BACKLINK_COLUMNS = [
    ('import_id', sa.Integer()), ('discovered_at', sa.DateTime()), ('link_type', sa.String(30)), ('rel', sa.String(60)),
    ('reported_status', sa.String(40)), ('confidence', sa.String(10)), ('source_title', sa.String(500)),
    ('verified_live_at', sa.DateTime()), ('reported_links', sa.Integer()),
]


def upgrade() -> None:
    for name, type_ in BACKLINK_COLUMNS:
        op.add_column('backlinks', sa.Column(name, type_, nullable=True))
    op.create_index('ix_backlinks_import_id', 'backlinks', ['import_id'])
    op.add_column('seo_strategies', sa.Column('details', sa.JSON(), nullable=True))

    op.create_table(
        'backlink_imports',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('provider', sa.String(30), nullable=False),
        sa.Column('file_format', sa.String(40), nullable=False),
        sa.Column('filename', sa.String(255), nullable=False),
        sa.Column('mapping', sa.JSON(), nullable=False),
        sa.Column('rows_total', sa.Integer(), nullable=False),
        sa.Column('added', sa.Integer(), nullable=False),
        sa.Column('duplicates', sa.Integer(), nullable=False),
        sa.Column('invalid', sa.Integer(), nullable=False),
        sa.Column('problems', sa.JSON(), nullable=False),
        sa.Column('aggregates', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_backlink_imports_site_id', 'backlink_imports', ['site_id'])
    op.create_index('ix_backlink_imports_created_at', 'backlink_imports', ['created_at'])

    op.create_table(
        'link_prospects',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('site_id', sa.Integer(), sa.ForeignKey('sites.id', ondelete='CASCADE'), nullable=False),
        sa.Column('domain', sa.String(255), nullable=False),
        sa.Column('source_url', sa.String(2048), nullable=False),
        sa.Column('title', sa.String(500), nullable=False),
        sa.Column('category', sa.String(30), nullable=False),
        sa.Column('origin', sa.String(20), nullable=False),
        sa.Column('evidence', sa.JSON(), nullable=False),
        sa.Column('relevance', sa.Text(), nullable=False),
        sa.Column('matched_terms', sa.JSON(), nullable=False),
        sa.Column('target_url', sa.String(2048), nullable=True),
        sa.Column('target_reason', sa.Text(), nullable=False),
        sa.Column('approach', sa.Text(), nullable=False),
        sa.Column('competitor_domains', sa.JSON(), nullable=False),
        sa.Column('links_to_site', sa.Boolean(), nullable=True),
        sa.Column('verification', sa.String(30), nullable=False),
        sa.Column('priority', sa.String(10), nullable=False),
        sa.Column('priority_score', sa.Integer(), nullable=False),
        sa.Column('priority_detail', sa.JSON(), nullable=False),
        sa.Column('confidence', sa.String(10), nullable=False),
        sa.Column('effort', sa.String(10), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('contact_name', sa.String(200), nullable=True),
        sa.Column('contact_email', sa.String(320), nullable=True),
        sa.Column('contact_url', sa.String(2048), nullable=True),
        sa.Column('contacted_at', sa.Date(), nullable=True),
        sa.Column('follow_up_at', sa.Date(), nullable=True),
        sa.Column('response_at', sa.Date(), nullable=True),
        sa.Column('response_summary', sa.Text(), nullable=False),
        sa.Column('notes', sa.Text(), nullable=False),
        sa.Column('backlink_id', sa.Integer(), nullable=True),
        sa.Column('job_id', sa.Integer(), nullable=True),
        sa.Column('created_by', sa.Integer(), nullable=True),
        sa.Column('discovered_at', sa.DateTime(), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_link_prospects_site_id', 'link_prospects', ['site_id'])
    op.create_index('ix_link_prospects_domain', 'link_prospects', ['domain'])
    op.create_index('ix_link_prospects_category', 'link_prospects', ['category'])
    op.create_index('ix_link_prospects_priority', 'link_prospects', ['priority'])
    op.create_index('ix_link_prospects_status', 'link_prospects', ['status'])
    op.create_index('ux_link_prospects_site_domain_category', 'link_prospects', ['site_id', 'domain', 'category'], unique=True)

    op.create_table(
        'link_prospect_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('prospect_id', sa.Integer(), sa.ForeignKey('link_prospects.id', ondelete='CASCADE'), nullable=False),
        sa.Column('site_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('from_status', sa.String(20), nullable=True),
        sa.Column('to_status', sa.String(20), nullable=True),
        sa.Column('changes', sa.JSON(), nullable=False),
        sa.Column('note', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_link_prospect_events_prospect_id', 'link_prospect_events', ['prospect_id'])
    op.create_index('ix_link_prospect_events_site_id', 'link_prospect_events', ['site_id'])


def downgrade() -> None:
    op.drop_index('ix_link_prospect_events_site_id', table_name='link_prospect_events')
    op.drop_index('ix_link_prospect_events_prospect_id', table_name='link_prospect_events')
    op.drop_table('link_prospect_events')
    for ix in ('ux_link_prospects_site_domain_category', 'ix_link_prospects_status', 'ix_link_prospects_priority', 'ix_link_prospects_category',
               'ix_link_prospects_domain', 'ix_link_prospects_site_id'):
        op.drop_index(ix, table_name='link_prospects')
    op.drop_table('link_prospects')
    op.drop_index('ix_backlink_imports_created_at', table_name='backlink_imports')
    op.drop_index('ix_backlink_imports_site_id', table_name='backlink_imports')
    op.drop_table('backlink_imports')
    with op.batch_alter_table('seo_strategies') as batch:
        batch.drop_column('details')
    op.drop_index('ix_backlinks_import_id', table_name='backlinks')
    with op.batch_alter_table('backlinks') as batch:
        for name, _type in reversed(BACKLINK_COLUMNS):
            batch.drop_column(name)
