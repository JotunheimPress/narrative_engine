"""Persistence (§12).

SQLite to start — single-writer, which is exactly what a local single-user app
is — with the schema written so a Postgres swap is mechanical:

  * every primary key is a TEXT uuid, so nothing depends on SQLite's rowid or
    on AUTOINCREMENT semantics
  * timestamps are ISO-8601 TEXT, not SQLite's date functions
  * structured payloads are JSON TEXT columns, portable to `jsonb` as-is
  * foreign keys are declared and enforced

This deviates from the rest of the app, which keeps sessions and scenarios as
plain JSON files. The reason is the `generations` table: §12 makes storing every
raw request/response non-optional, because arc-quality tuning is impossible
without it, and that is tens of thousands of rows nobody wants as files.

The database lives at `data/rhapsode/rhapsode.db`. Note that only the immediate
subdirectories of `data/` are volume-mounted, so the directory matters.
"""

import functools
import json
import os
import pathlib
import sqlite3
import threading
import uuid
from typing import Callable, Iterable, Optional

from .llm import Generation
from .models import Arc, LedgerEntry, Quest, SkeletonBeat, WorldCatalog

DEFAULT_PATH = pathlib.Path(
    os.environ.get("RHAPSODE_DB", "data/rhapsode/rhapsode.db")
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS catalogs (
    catalog_id  TEXT PRIMARY KEY,
    payload     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS arcs (
    arc_id        TEXT PRIMARY KEY,
    npc_id        TEXT NOT NULL,
    character_id  TEXT,
    session_id    TEXT,
    catalog_id    TEXT,
    seed          INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL,
    current_beat  INTEGER NOT NULL,
    skeleton      TEXT NOT NULL,
    flags         TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS arcs_session ON arcs (session_id);
CREATE INDEX IF NOT EXISTS arcs_npc ON arcs (npc_id);

CREATE TABLE IF NOT EXISTS quests (
    quest_id       TEXT PRIMARY KEY,
    arc_id         TEXT NOT NULL REFERENCES arcs (arc_id) ON DELETE CASCADE,
    beat           INTEGER NOT NULL,
    position       INTEGER NOT NULL,
    generated_by   TEXT NOT NULL,
    prompt_version TEXT,
    payload        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS quests_arc_beat ON quests (arc_id, beat, position);

CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id    TEXT PRIMARY KEY,
    arc_id      TEXT NOT NULL REFERENCES arcs (arc_id) ON DELETE CASCADE,
    beat        INTEGER NOT NULL,
    quest_id    TEXT,
    outcome     TEXT NOT NULL,
    summary     TEXT,
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ledger_arc ON ledger_entries (arc_id, beat);

CREATE TABLE IF NOT EXISTS generations (
    generation_id  TEXT PRIMARY KEY,
    arc_id         TEXT,
    beat           INTEGER,
    stage          TEXT,
    attempt        INTEGER NOT NULL DEFAULT 0,
    prompt_version TEXT,
    seed           INTEGER,
    grammar_hash   TEXT,
    latency_ms     INTEGER,
    truncated      INTEGER NOT NULL DEFAULT 0,
    prompt         TEXT,
    response       TEXT,
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS generations_arc ON generations (arc_id, beat);
"""


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> str:
    from datetime import datetime
    return datetime.now().isoformat()


def _locked(method: Callable) -> Callable:
    """Serialise access to the single connection.

    A `sqlite3.Connection` is not safe to share between threads, and the store
    is created once at import time while requests are served from the event
    loop — and, for any sync route handler, from a threadpool. Without this the
    very first request raised "SQLite objects created in a thread can only be
    used in that same thread".
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class Store:
    """Arc persistence. Synchronous — SQLite writes here are sub-millisecond."""

    def __init__(self, path: os.PathLike | str = DEFAULT_PATH):
        self.path = pathlib.Path(path)
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # Safe only in combination with `_lock`, which is what actually
        # serialises access; this just lifts sqlite3's own thread assertion.
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    @_locked
    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- catalogs ----------------------------------------------------------
    @_locked
    def save_catalog(self, catalog: WorldCatalog) -> str:
        self.conn.execute(
            "INSERT INTO catalogs (catalog_id, payload, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT (catalog_id) DO UPDATE SET payload = excluded.payload",
            (catalog.catalog_id, catalog.model_dump_json(), _now()),
        )
        self.conn.commit()
        return catalog.catalog_id

    @_locked
    def load_catalog(self, catalog_id: str) -> Optional[WorldCatalog]:
        row = self.conn.execute(
            "SELECT payload FROM catalogs WHERE catalog_id = ?", (catalog_id,)
        ).fetchone()
        return WorldCatalog.model_validate_json(row["payload"]) if row else None

    @_locked
    def list_catalogs(self) -> list[str]:
        return [r["catalog_id"] for r in
                self.conn.execute("SELECT catalog_id FROM catalogs ORDER BY created_at")]

    # -- arcs --------------------------------------------------------------
    @_locked
    def save_arc(self, arc: Arc) -> str:
        """Upsert the arc and everything hanging off it, in one transaction.

        Quests and ledger entries are rewritten wholesale rather than diffed.
        An arc holds at most a dozen of each, and a correct rewrite beats a
        clever merge that drops a beat under a race.
        """
        with self.conn:
            self.conn.execute(
                "INSERT INTO arcs (arc_id, npc_id, character_id, session_id, catalog_id,"
                " seed, status, current_beat, skeleton, flags, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (arc_id) DO UPDATE SET"
                "   status = excluded.status, current_beat = excluded.current_beat,"
                "   skeleton = excluded.skeleton, flags = excluded.flags,"
                "   session_id = excluded.session_id, updated_at = excluded.updated_at",
                (arc.arc_id, arc.npc_id, arc.character_id, arc.session_id,
                 arc.catalog_id, arc.seed, arc.status.value, arc.current_beat,
                 json.dumps([json.loads(s.model_dump_json()) for s in arc.skeleton]),
                 json.dumps(arc.flags), arc.created_at, arc.updated_at),
            )
            self.conn.execute("DELETE FROM quests WHERE arc_id = ?", (arc.arc_id,))
            self.conn.executemany(
                "INSERT INTO quests (quest_id, arc_id, beat, position, generated_by,"
                " prompt_version, payload) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(q.quest_id, arc.arc_id, q.beat, position, q.generated_by,
                  q.prompt_version, q.model_dump_json())
                 for quests in arc.quests.values()
                 for position, q in enumerate(quests)],
            )
            self.conn.execute("DELETE FROM ledger_entries WHERE arc_id = ?", (arc.arc_id,))
            self.conn.executemany(
                "INSERT INTO ledger_entries (entry_id, arc_id, beat, quest_id, outcome,"
                " summary, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(_uid(), arc.arc_id, e.beat, e.quest_id, e.outcome.value,
                  e.summary, e.recorded_at) for e in arc.ledger],
            )
        return arc.arc_id

    @_locked
    def load_arc(self, arc_id: str) -> Optional[Arc]:
        row = self.conn.execute(
            "SELECT * FROM arcs WHERE arc_id = ?", (arc_id,)).fetchone()
        if row is None:
            return None

        quests: dict[str, list[Quest]] = {}
        for q in self.conn.execute(
            "SELECT beat, payload FROM quests WHERE arc_id = ? ORDER BY beat, position",
            (arc_id,),
        ):
            quests.setdefault(str(q["beat"]), []).append(
                Quest.model_validate_json(q["payload"]))

        ledger = [
            LedgerEntry(beat=e["beat"], quest_id=e["quest_id"] or "",
                        outcome=e["outcome"], summary=e["summary"] or "",
                        recorded_at=e["recorded_at"])
            for e in self.conn.execute(
                "SELECT * FROM ledger_entries WHERE arc_id = ? ORDER BY recorded_at",
                (arc_id,))
        ]

        return Arc(
            arc_id=row["arc_id"], npc_id=row["npc_id"],
            character_id=row["character_id"], session_id=row["session_id"],
            catalog_id=row["catalog_id"] or "", seed=row["seed"],
            status=row["status"], current_beat=row["current_beat"],
            skeleton=[SkeletonBeat.model_validate(s)
                      for s in json.loads(row["skeleton"])],
            quests=quests, ledger=ledger, flags=json.loads(row["flags"]),
            created_at=row["created_at"], updated_at=row["updated_at"],
        )

    @_locked
    def list_arcs(self, session_id: Optional[str] = None,
                  npc_id: Optional[str] = None) -> list[dict]:
        """Summaries, not whole arcs — this backs a list view."""
        sql = ("SELECT arc_id, npc_id, session_id, status, current_beat, updated_at"
               " FROM arcs")
        clauses, params = [], []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if npc_id is not None:
            clauses.append("npc_id = ?")
            params.append(npc_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC"
        return [dict(r) for r in self.conn.execute(sql, params)]

    @_locked
    def delete_arc(self, arc_id: str) -> bool:
        """Remove an arc and its quests and ledger.

        Generations are deliberately NOT cascaded: they are the tuning record,
        and deleting an arc should not destroy the evidence of how it generated.
        """
        with self.conn:
            cur = self.conn.execute("DELETE FROM arcs WHERE arc_id = ?", (arc_id,))
        return cur.rowcount > 0

    # -- generations -------------------------------------------------------
    @_locked
    def record_generation(
        self, generation: Generation, arc_id: Optional[str] = None,
        beat: Optional[int] = None,
    ) -> str:
        generation_id = _uid()
        with self.conn:
            self.conn.execute(
                "INSERT INTO generations (generation_id, arc_id, beat, stage, attempt,"
                " prompt_version, seed, grammar_hash, latency_ms, truncated, prompt,"
                " response, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (generation_id, arc_id, beat, generation.stage, generation.attempt,
                 generation.prompt_version, generation.seed, generation.grammar_hash,
                 generation.latency_ms, int(generation.truncated), generation.prompt,
                 generation.text, _now()),
            )
        return generation_id

    @_locked
    def record_generations(
        self, generations: Iterable[Generation], arc_id: Optional[str] = None,
        beat: Optional[int] = None,
    ) -> int:
        return sum(1 for g in generations
                   if self.record_generation(g, arc_id=arc_id, beat=beat))

    @_locked
    def generation_stats(self, arc_id: Optional[str] = None) -> dict:
        """Repair rate and latency by stage — the §9.1 tuning signal."""
        sql = ("SELECT stage, COUNT(*) AS calls, SUM(attempt > 0) AS repairs,"
               " AVG(latency_ms) AS mean_ms, SUM(truncated) AS truncated"
               " FROM generations")
        params: list = []
        if arc_id is not None:
            sql += " WHERE arc_id = ?"
            params.append(arc_id)
        sql += " GROUP BY stage"
        return {r["stage"]: dict(r) for r in self.conn.execute(sql, params)}
