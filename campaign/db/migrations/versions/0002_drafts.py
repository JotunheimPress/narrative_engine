"""Drafts: a turn the GM hasn't decided on (#34, MYTHWARDEN_GM_PLAN.md D-4). One per campaign, gone with it."""
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("""
        create table drafts (
          project_id text not null, campaign_id text not null, id text not null, doc json not null,
          primary key (project_id, campaign_id),
          foreign key (project_id, campaign_id) references campaigns (project_id, id) on delete cascade)""")


def downgrade():
    op.execute("drop table drafts")
