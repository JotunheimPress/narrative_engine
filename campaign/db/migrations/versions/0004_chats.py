"""Chat scenes (WHIMSY_CHAT_PLAN.md D-4): chats, pairings and their recall rows. Only new tables."""
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.execute("""
        create table chats (
          project_id text not null, id text not null, template_id text not null, player_id text not null,
          revision integer not null, updated_at text not null, doc json not null,
          primary key (project_id, id))""")
    op.execute("create index chats_by_template on chats (project_id, template_id)")
    op.execute("""
        create table pairings (
          project_id text not null, template_id text not null, player_id text not null,
          revision integer not null, doc json not null,
          primary key (project_id, template_id, player_id))""")
    op.execute("""
        create table chat_recall (
          project_id text not null, owner text not null, kind text not null, key text not null,
          vector bytea not null, meta json not null,
          primary key (project_id, owner, kind, key))""")


def downgrade():
    op.execute("drop table chat_recall")
    op.execute("drop table pairings")
    op.execute("drop table chats")
