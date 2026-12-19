"""Recall: a campaign's embedded pieces (turns, scene records, its lore's vectors), WHIMSY_PARITY_PLAN.md
D-5. Vectors as bytes, searched in Python over one campaign's rows; gone with the campaign."""
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute("""
        create table recall (
          project_id text not null, campaign_id text not null, kind text not null, key text not null,
          vector bytea not null, meta json not null,
          primary key (project_id, campaign_id, kind, key),
          foreign key (project_id, campaign_id) references campaigns (project_id, id) on delete cascade)""")


def downgrade():
    op.execute("drop table recall")
