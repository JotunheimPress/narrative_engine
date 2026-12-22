"""Campaign members: a campaign's GM and players, by jp-auth account (SEVERAL_PLAYERS_PLAN.md S-10, jp-parent D-1).
Only a new table: a campaign without rows is its project owners' to run (D-49), so nothing is written for the
campaigns already here."""
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade():
    op.execute("""
        create table campaign_members (
          project_id text not null, campaign_id text not null, account_id text not null,
          role text not null check (role in ('gm', 'player')), player_id text,
          removed_at text, doc json not null,
          primary key (project_id, campaign_id, account_id),
          foreign key (project_id, campaign_id) references campaigns (project_id, id) on delete cascade)""")


def downgrade():
    op.execute("drop table campaign_members")
