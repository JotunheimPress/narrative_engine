"""Campaigns and catalogs from JSON files (campaign/files.py) into the database, once.

    python -m campaign.importfiles [ROOT] [--dry-run]        # ROOT: CAMPAIGN_DATA_DIR or data/campaign

All or nothing, in one transaction; everything is read back and compared before it commits. The files are only
read, and stay. Each imported item is remembered, so a second run never brings back what was deleted since.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Optional, Set

import sqlalchemy as sa
from pydantic import ValidationError

from campaign import db as dbm
from campaign.files import _raw_events
from campaign.models import Campaign, Event, PlayerCharacter, Scenario, Template, World, WorldState
from campaign.pg import PgCampaignStore, PgCatalog, _id, _read
from campaign.ports import CampaignCopy, CampaignError

KINDS = {"templates": Template, "players": PlayerCharacter, "worlds": World, "scenarios": Scenario}


class ImportRefused(Exception):
    pass


CampaignFiles = CampaignCopy


def found(root: Path) -> Dict[str, Path]:
    """What is there: "project/kind/id" -> its path. Reads names only, so it can run at every start."""
    out: Dict[str, Path] = {}
    for project in sorted(p for p in (Path(root) / "projects").glob("*") if p.is_dir()):
        for kind in KINDS:
            for p in sorted((project / kind).glob("*.json")):
                out[f"{project.name}/{kind}/{p.stem}"] = p
        for p in sorted((project / "campaigns").glob("*/campaign.json")):
            out[f"{project.name}/campaigns/{p.parent.name}"] = p.parent
    return out


def imported(conn: sa.Connection) -> Set[str]:
    return {item for counts in conn.scalars(sa.select(dbm.imports.c.counts)) for item in counts["items"]}


def missing(conn: sa.Connection, root: Path) -> List[str]:
    files = found(root)
    return sorted(set(files) - imported(conn)) if files else []


def _json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_record(path: Path, cls):
    item = cls.model_validate(_json(path))
    if item.id != path.stem:
        raise CampaignError(f"its id is {item.id!r}, not its file name")
    return item


def read_campaign(folder: Path) -> Optional[CampaignFiles]:
    """None for a campaign whose creation crashed before it had a state: it was never playable."""
    camp = _read("campaign", Campaign, _json(folder / "campaign.json"))
    if camp.id != folder.name:
        raise CampaignError(f"its id is {camp.id!r}, not its folder name")
    if not (folder / "state.json").exists():
        if (folder / "events.jsonl").exists() and (folder / "events.jsonl").stat().st_size:
            raise CampaignError("it has events but no state.json")
        return None
    state = _read("state", WorldState, _json(folder / "state.json"))
    events: List[Event] = []
    unread = False
    for _, ev in _raw_events(folder):
        if ev is None or ev.revision > state.state_revision:    # a crashed commit's, if nothing follows
            unread = True
            continue
        if unread:
            raise CampaignError(f"events.jsonl is damaged before event {ev.seq}")
        events.append(ev)
    if [e.seq for e in events] != list(range(1, len(events) + 1)):
        raise CampaignError("events.jsonl has events missing")
    if (events[-1].revision if events else 0) != state.state_revision:
        raise CampaignError("events.jsonl ends before state.json's revision")
    checkpoints = {int(p.stem): _read("state", WorldState, _json(p))
                   for p in (folder / "checkpoints").glob("*.json") if p.stem.isdigit()}
    pinned = folder / "checkpoints" / "pinned.json"
    pins = {int(k): str(v) for k, v in _json(pinned).items()} if pinned.exists() else {}
    # campaign.json is written after state.json, so a crash can leave it one behind.
    camp = camp.model_copy(update={"state_revision": state.state_revision})
    return CampaignFiles(camp, state, events, checkpoints, {r: t for r, t in pins.items() if r in checkpoints})


def _stored(store: PgCampaignStore, campaign_id: str) -> Optional[CampaignFiles]:
    camp = store.load_campaign(campaign_id)
    if camp is None:
        return None
    listed = store.checkpoint_list(campaign_id)
    return CampaignFiles(camp, store.load_state(campaign_id), store.read_events(campaign_id),
                         {c["revision"]: store.load_checkpoint(campaign_id, c["revision"]) for c in listed},
                         {c["revision"]: c["label"] for c in listed if c["pinned"]})


def run(engine: sa.Engine, root: Path, dry_run: bool = False) -> dict:
    """Import what hasn't been. Returns the counts, and "skipped" for campaigns that never had a state."""
    items, files = [], found(root)
    counts: Dict[str, int] = {k: 0 for k in (*KINDS, "campaigns")}
    skipped: List[str] = []
    with dbm.Db(engine).tx() as c:
        c.execute(sa.text("set local statement_timeout = 120000"))
        c.execute(sa.text("lock table imports in exclusive mode"))      # one import at a time
        done = imported(c)
        for item, path in files.items():
            if item in done:
                continue
            project, kind, item_id = item.split("/", 2)
            try:
                _id(project), _id(item_id)
                db = dbm.Db(engine, c)
                if kind == "campaigns":
                    data = read_campaign(path)
                    if data is None:
                        skipped.append(item)
                    else:
                        store = PgCampaignStore(db, project)
                        if _stored(store, item_id) is None:
                            store._insert(c, data.campaign, data.state)
                            store._put_events(c, item_id, data.events)
                            for rev, state in data.checkpoints.items():
                                c.execute(sa.insert(dbm.checkpoints).values(
                                    project_id=project, campaign_id=item_id, revision=rev, state=state.model_dump_json(),
                                    pinned=rev in data.pins, label=data.pins.get(rev, "").replace("\0", "")))
                        data.pins = {r: t.replace("\0", "") for r, t in data.pins.items()}
                        if _stored(store, item_id) != data:
                            raise CampaignError("the database has it with other content")
                        counts[kind] += 1
                else:
                    record = read_record(path, KINDS[kind])
                    coll = getattr(PgCatalog(db, project), kind)
                    coll = getattr(coll, "mirror", coll)          # templates: the records themselves (npc_templates)
                    if coll.get(item_id) is None:
                        c.execute(sa.insert(dbm.records).values(project_id=project, kind=coll.kind, id=item_id,
                                                                doc=record.model_dump_json()))
                    if coll.get(item_id) != record:
                        raise CampaignError("the database has it with other content")
                    counts[kind] += 1
            except (CampaignError, ValidationError, ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
                raise ImportRefused(f"{path}: {exc}") from exc
            items.append(item)
        if items and not dry_run:
            c.execute(sa.insert(dbm.imports).values(source=str(root), counts=json.dumps({**counts, "items": items})))
        if dry_run:
            c.rollback()
    return {**counts, "skipped": skipped}


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    from campaign.ports import StoreUnavailable
    ap = argparse.ArgumentParser(prog="python -m campaign.importfiles", description="Import campaign files into the database.")
    ap.add_argument("root", type=Path, nargs="?", default=Path(os.environ.get("CAMPAIGN_DATA_DIR") or "data/campaign"))
    ap.add_argument("--check", action="store_true", help="exit 3 if anything was never imported")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    url = dbm.url_from_env()
    if not url:
        print("DATABASE_URL is not set")
        return 1
    engine = dbm.open_engine(url)
    try:
        dbm.migrate(engine)
        if a.check:
            with dbm.Db(engine).tx() as c:
                left = missing(c, a.root)
            print(f"{len(left)} campaign file(s) never imported" + "".join(f"\n  {x}" for x in left[:20]))
            return 3 if left else 0
        report = run(engine, a.root, a.dry_run)
    except (ImportRefused, StoreUnavailable, dbm.SchemaTooNew) as exc:
        print(f"Nothing was imported: {exc}")
        return 1
    finally:
        engine.dispose()
    print(("Would import: " if a.dry_run else "Imported: ") + json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
