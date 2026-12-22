"""The campaign tables and the connection to them (CAMPAIGN_POSTGRES_PLAN.md).

Records are whole JSON documents in `json` columns, never `jsonb`: it reorders keys (cast order matters)
and refuses the \\u0000 an import can contain. Tables are unqualified: the login's search_path names the
schema, as `stack db` sets it up.
"""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from campaign.ports import StoreUnavailable

log = logging.getLogger(__name__)


class Json(sa.types.UserDefinedType):
    """A `json` column: text in (pydantic's own dump), Python objects out, key order kept."""
    cache_ok = True

    def get_col_spec(self, **kw):
        return "JSON"


meta = sa.MetaData()
records = sa.Table(
    "records", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text, primary_key=True),
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("doc", Json, nullable=False))
campaigns = sa.Table(
    "campaigns", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("updated_at", sa.Text, nullable=False),
    sa.Column("doc", Json, nullable=False),
    sa.Column("state", Json, nullable=False))
_own = lambda: sa.ForeignKeyConstraint(["project_id", "campaign_id"], ["campaigns.project_id", "campaigns.id"],   # noqa: E731
                                       ondelete="CASCADE")
events = sa.Table(
    "events", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("campaign_id", sa.Text, primary_key=True),
    sa.Column("seq", sa.Integer, primary_key=True),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("id", sa.Text, nullable=False),
    sa.Column("doc", Json, nullable=False),
    _own(), sa.Index("events_by_revision", "project_id", "campaign_id", "revision"))
checkpoints = sa.Table(
    "checkpoints", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("campaign_id", sa.Text, primary_key=True),
    sa.Column("revision", sa.Integer, primary_key=True),
    sa.Column("pinned", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("label", sa.Text, nullable=False, server_default=""),
    sa.Column("state", Json, nullable=False),
    _own())
drafts = sa.Table(                       # at most one open draft per campaign (#34)
    "drafts", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("campaign_id", sa.Text, primary_key=True),
    sa.Column("id", sa.Text, nullable=False),
    sa.Column("doc", Json, nullable=False),
    _own())
campaign_members = sa.Table(             # its GM and players by account (SEVERAL_PLAYERS_PLAN.md S-10)
    "campaign_members", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("campaign_id", sa.Text, primary_key=True),
    sa.Column("account_id", sa.Text, primary_key=True),
    sa.Column("role", sa.Text, nullable=False),
    sa.Column("player_id", sa.Text),
    sa.Column("removed_at", sa.Text),
    sa.Column("doc", Json, nullable=False),
    _own())
recall = sa.Table(                       # a campaign's embedded pieces (WHIMSY_PARITY_PLAN.md D-5)
    "recall", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("campaign_id", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text, primary_key=True),
    sa.Column("key", sa.Text, primary_key=True),
    sa.Column("vector", sa.LargeBinary, nullable=False),
    sa.Column("meta", Json, nullable=False),
    _own())
chats = sa.Table(                        # a chat scene, whole (WHIMSY_CHAT_PLAN.md D-4)
    "chats", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("template_id", sa.Text, nullable=False),
    sa.Column("player_id", sa.Text, nullable=False),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("updated_at", sa.Text, nullable=False),
    sa.Column("doc", Json, nullable=False),
    sa.Index("chats_by_template", "project_id", "template_id"))
pairings = sa.Table(                     # a template and a player character: relationship and long-term memory
    "pairings", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("template_id", sa.Text, primary_key=True),
    sa.Column("player_id", sa.Text, primary_key=True),
    sa.Column("revision", sa.Integer, nullable=False),
    sa.Column("doc", Json, nullable=False))
chat_recall = sa.Table(                  # a pairing's or a scenario chat's embedded pieces (chat.models owners)
    "chat_recall", meta,
    sa.Column("project_id", sa.Text, primary_key=True),
    sa.Column("owner", sa.Text, primary_key=True),
    sa.Column("kind", sa.Text, primary_key=True),
    sa.Column("key", sa.Text, primary_key=True),
    sa.Column("vector", sa.LargeBinary, nullable=False),
    sa.Column("meta", Json, nullable=False))
imports = sa.Table(
    "imports", meta,
    sa.Column("id", sa.Integer, sa.Identity(), primary_key=True),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("counts", Json, nullable=False))


class SchemaTooNew(Exception):
    pass


def open_engine(url: str, schema: Optional[str] = None) -> sa.Engine:
    """`schema` is for tests; a stack login already has its own first in its search_path."""
    u = sa.make_url(url)
    if u.drivername in ("postgres", "postgresql"):
        u = u.set(drivername="postgresql+psycopg")
    options = "-c statement_timeout=5000" + (f" -c search_path={schema},public" if schema else "")
    return sa.create_engine(u, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_timeout=3,
                            connect_args={"connect_timeout": 3, "options": options})


_DOWN = (sa.exc.OperationalError, sa.exc.InterfaceError, sa.exc.TimeoutError)


class Db:
    """Where the stores get their transactions. With `conn`, everything joins that one."""

    def __init__(self, engine: sa.Engine, conn: Optional[sa.Connection] = None):
        self.engine, self.conn = engine, conn

    @contextmanager
    def tx(self) -> Iterator[sa.Connection]:
        if self.conn is not None:
            yield self.conn
            return
        try:
            with self.engine.begin() as conn:
                yield conn
        except sa.exc.DBAPIError as exc:
            if isinstance(exc, _DOWN) or exc.connection_invalidated:
                raise _unavailable(exc) from exc
            raise
        except sa.exc.TimeoutError as exc:
            raise _unavailable(exc) from exc


def _unavailable(exc: Exception) -> StoreUnavailable:
    why = str(getattr(exc, "orig", None) or exc).strip().splitlines()
    log.warning("campaign database: %s", why[-1] if why else type(exc).__name__)
    return StoreUnavailable("the campaign database can't be reached")


def _config(conn: sa.Connection) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations").replace("%", "%%"))
    cfg.attributes["connection"] = conn
    return cfg


def migrate(engine: sa.Engine) -> None:
    """Bring the schema up to date, one server at a time, in one transaction."""
    with Db(engine).tx() as conn:
        conn.execute(sa.text("set local statement_timeout = 120000"))
        conn.execute(sa.text("select pg_advisory_xact_lock(hashtext('narrative_engine:' || current_schema()))"))
        cfg = _config(conn)
        script = ScriptDirectory.from_config(cfg)
        known = {r.revision for r in script.walk_revisions()}
        for rev in MigrationContext.configure(conn).get_current_heads():
            if rev not in known:
                raise SchemaTooNew(f"the campaign database is at {rev}, which this version doesn't know: update narrative_engine")
        command.upgrade(cfg, "head")


def url_from_env() -> str:
    return os.environ.get("DATABASE_URL", "").strip()
