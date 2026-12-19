"""The server's database: migrated and checked once, as soon as it can be reached."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Optional

import sqlalchemy as sa

from campaign import db as dbm
from campaign import importfiles
from campaign.pg import open_pg_tenant
from campaign.ports import StoreUnavailable, Tenant

log = logging.getLogger(__name__)


class CannotServe(Exception):
    """Waiting won't help: the server shouldn't start."""


class Stores:
    def __init__(self, url: str, files_root: Path, schema: Optional[str] = None):
        self.url, self.files_root, self.schema = url, Path(files_root), schema
        self.engine: Optional[sa.Engine] = None
        self._ready = False
        self._lock = threading.Lock()

    def ready(self) -> dbm.Db:
        with self._lock:
            if self.engine is None:
                if not self.url:
                    raise CannotServe("DATABASE_URL is not set: campaigns are in PostgreSQL. "
                                      "Run: stack db add narrative_engine --in jotunheim")
                self.engine = dbm.open_engine(self.url, self.schema)
            if not self._ready:
                try:
                    dbm.migrate(self.engine)
                except dbm.SchemaTooNew as exc:
                    raise CannotServe(str(exc)) from exc
                with dbm.Db(self.engine).tx() as c:
                    left = importfiles.missing(c, self.files_root)
                if left:
                    raise CannotServe(f"{len(left)} campaign file(s) in {self.files_root} were never imported into the "
                                      f"database ({left[0]}…). Run: ./run-podman.sh --import-campaigns")
                self._ready = True
            return dbm.Db(self.engine)

    def start(self) -> None:
        """At startup: refuse what won't get better, go on without a database that may."""
        try:
            self.ready()
        except StoreUnavailable:
            log.warning("the campaign database can't be reached yet; campaigns answer 503 until it can")

    def tenant(self, project_id: str) -> Tenant:
        try:
            return open_pg_tenant(self.ready(), project_id)
        except CannotServe as exc:                  # found only now: the database was down at startup
            log.error("%s", exc)
            raise StoreUnavailable("campaigns can't be served; see the server's log") from exc

    def up(self) -> bool:
        """The database answers a query now (for the health route). Never raises."""
        try:
            with self.ready().tx() as c:
                c.execute(sa.text("select 1"))
            return True
        except Exception:  # noqa: BLE001 - down, not configured, or refused: all "not up"
            return False

    def close(self) -> None:
        if self.engine is not None:
            self.engine.dispose()
