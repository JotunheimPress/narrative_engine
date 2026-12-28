"""JSON-file implementations of the campaign ports (campaign/ports.py).

    <root>/projects/<project_id>/
      templates/<id>.json   players/<id>.json   worlds/<id>.json   scenarios/<id>.json
      campaigns/<id>/
        campaign.json     Campaign
        state.json        WorldState at the latest revision
        events.jsonl      append-only, one Event per line
        checkpoints/      state copies at past revisions; pinned.json holds the labelled ones
        backups/          files as they were before a schema migration

A commit appends the turn's events, then replaces state.json. **state.json is the commit
point:** an event whose `revision` is above the state's came from a commit that crashed before
the state was written. Readers skip such events, and the next commit cuts them off. A torn last
line (a crash mid-append) is skipped the same way.

Only one writer works on a campaign at a time: commits take a per-campaign lock and check the
revision they started from. Model output never reaches here unvalidated; this module only
stores. Ported from Whimsy's `services/atomic.py` and `services/campaign_store.py`.
"""
from __future__ import annotations

import base64
import inspect
import json
import os
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Generic, Iterable, List, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError

from campaign import calendar
from campaign.models import (DEFAULT_PROJECT, Campaign, CampaignMember, Draft, Event, PlayerCharacter, Scenario, Template,
                             World, WorldState)
from campaign.ports import DRAFT_OPEN, CampaignCopy, CampaignError, Refused, RevisionClash, Tenant, timeline, undone

M = TypeVar("M", bound=BaseModel)


# --------------------------------------------------------------------------
# Atomic writes: a crash or a full disk can't leave a file half-written
# --------------------------------------------------------------------------
def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_text(path: Path, text: str) -> None:
    """Write a temporary file beside the target, flush it, then rename it over the target. A
    reader sees the old file or the new one, never a torn mix."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(path.parent)


def append_lines(path: Path, lines: List[str]) -> None:
    """Append whole lines and flush them to disk before returning."""
    if not lines:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write("".join(line.rstrip("\n") + "\n" for line in lines))
        f.flush()
        os.fsync(f.fileno())


def _safe_id(item_id: str) -> str:
    # Ids are ours (uuid4), but never let one walk out of its folder.
    if not item_id or "/" in item_id or "\\" in item_id or item_id.startswith("."):
        raise CampaignError(f"bad id {item_id!r}")
    return item_id


def _now() -> str:
    return datetime.now().isoformat()


# --------------------------------------------------------------------------
# Catalog: one JSON file per record
# --------------------------------------------------------------------------
class FileCollection(Generic[M]):
    def __init__(self, folder: Path, cls: Type[M]):
        self.folder = Path(folder)
        self.cls = cls

    def _path(self, item_id: str) -> Path:
        return self.folder / f"{_safe_id(item_id)}.json"

    def get(self, item_id: str) -> Optional[M]:
        try:
            p = self._path(item_id)
        except CampaignError:
            return None
        if not p.exists():
            return None
        return self.cls.model_validate_json(p.read_text(encoding="utf-8"))

    def list(self) -> List[M]:
        out = []
        for p in sorted(self.folder.glob("*.json")):
            try:
                out.append(self.cls.model_validate_json(p.read_text(encoding="utf-8")))
            except (ValidationError, ValueError, OSError):
                continue
        return out

    def save(self, item: M) -> M:
        self.folder.mkdir(parents=True, exist_ok=True)
        if "updated_at" in type(item).model_fields:
            item = item.model_copy(update={"updated_at": _now()})
        write_text(self._path(item.id), item.model_dump_json(indent=2))
        return item

    def delete(self, item_id: str) -> bool:
        try:
            p = self._path(item_id)
        except CampaignError:
            return False
        if not p.exists():
            return False
        p.unlink()
        return True


class FileCatalog:
    def __init__(self, folder: Path, project_id: str = ""):
        folder = Path(folder)
        from campaign.npc_templates import NpcLink, SourcedTemplates, TemplateSource
        self.templates = SourcedTemplates(project_id or folder.name,
                                          FileCollection(folder / "templates", Template),
                                          FileCollection(folder / "npc_links", NpcLink),
                                          FileCollection(folder / "template_source", TemplateSource),
                                          key=f"files:{folder.resolve()}")
        self.players: FileCollection[PlayerCharacter] = FileCollection(folder / "players", PlayerCharacter)
        self.worlds: FileCollection[World] = FileCollection(folder / "worlds", World)
        from campaign import hub_in
        self.templates.arrived = lambda templates: hub_in.arrived(self, templates)
        self.scenarios: FileCollection[Scenario] = FileCollection(folder / "scenarios", Scenario)
        from chat.models import ChatSettings
        self.chat_settings: FileCollection[ChatSettings] = FileCollection(folder / "chat_settings", ChatSettings)


# --------------------------------------------------------------------------
# Campaign store
# --------------------------------------------------------------------------
# The current schema of each file kind, and the migrations to reach it:
# {kind: {from_version: fn(dict[, folder]) -> dict}}, each one version up.
SCHEMA_VERSIONS: Dict[str, int] = {"campaign": 1, "state": 1, "event": 1, "draft": 1}
MIGRATIONS: Dict[str, Dict[int, Callable[..., dict]]] = {"campaign": {}, "state": {}, "event": {}, "draft": {}}

# Every commit keeps a copy of the state it wrote; the last KEEP_CHECKPOINTS stay, older ones
# go unless pinned.
KEEP_CHECKPOINTS = 30

_locks: Dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def _lock(folder: Path) -> threading.RLock:
    key = str(folder.resolve())
    with _locks_guard:
        return _locks.setdefault(key, threading.RLock())


def _migrate(kind: str, data: dict, folder: Path, name: str) -> tuple[dict, bool]:
    """Bring a stored dict up to its kind's schema. Backs the file up once before changing it."""
    current = SCHEMA_VERSIONS[kind]
    version = int(data.get("schema_version") or 1)
    if version > current:
        raise CampaignError(f"{name} is schema {version}, newer than this engine reads ({current})")
    if version == current:
        return data, False
    src = folder / name
    if src.exists():
        backups = folder / "backups"
        backups.mkdir(exist_ok=True)
        dst = backups / f"{name}.v{version}"
        if not dst.exists():
            shutil.copy2(src, dst)
    while version < current:
        step = MIGRATIONS.get(kind, {}).get(version)
        if step is None:
            raise CampaignError(f"no migration for {kind} schema {version}")
        takes_folder = len(inspect.signature(step).parameters) > 1
        data = step(dict(data), folder) if takes_folder else step(dict(data))
        version += 1
        data["schema_version"] = version
    return data, True


def _read_model(folder: Path, name: str, kind: str, cls):
    p = folder / name
    if not p.exists():
        return None
    data, changed = _migrate(kind, json.loads(p.read_text(encoding="utf-8")), folder, name)
    model = cls.model_validate(data)
    if changed:
        write_text(p, model.model_dump_json(indent=2))
    return model


def _raw_events(folder: Path) -> Iterable[tuple[int, Optional[Event]]]:
    """(byte offset of the line, the event or None for a line that doesn't parse)."""
    p = folder / "events.jsonl"
    if not p.exists():
        return
    offset = 0
    with open(p, "rb") as f:
        for raw in f:
            line = raw.decode("utf-8", errors="replace").strip()
            ev = None
            if line and raw.endswith(b"\n"):
                try:
                    data, _ = _migrate("event", json.loads(line), folder, "events.jsonl")
                    ev = Event.model_validate(data)
                except (ValueError, ValidationError, CampaignError):
                    ev = None
            yield offset, ev
            offset += len(raw)


def _cut_uncommitted(folder: Path, revision: int) -> int:
    """Drop what a crashed commit left at the end of the log: events above the state's revision
    and a torn last line. Returns the last committed seq.

    Only ever cuts a tail. A committed event after a bad line means the file was damaged some
    other way; that raises rather than lose it."""
    last_seq, cut_at = 0, None
    for offset, ev in _raw_events(folder):
        if ev is None or ev.revision > revision:
            if cut_at is None:
                cut_at = offset
            continue
        if cut_at is not None:
            raise CampaignError(f"{folder.name}/events.jsonl is damaged before event {ev.seq}")
        last_seq = ev.seq
    if cut_at is not None:
        with open(folder / "events.jsonl", "r+b") as f:
            f.truncate(cut_at)
    return last_seq


class FileCampaignStore:
    """CampaignStore over one folder per campaign."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _folder(self, campaign_id: str) -> Path:
        return self.root / _safe_id(campaign_id)

    # ---- reading ----
    def load_campaign(self, campaign_id: str) -> Optional[Campaign]:
        return _read_model(self._folder(campaign_id), "campaign.json", "campaign", Campaign)

    def load_state(self, campaign_id: str) -> Optional[WorldState]:
        return _read_model(self._folder(campaign_id), "state.json", "state", WorldState)

    def list_campaigns(self) -> List[Campaign]:
        out = []
        for d in sorted(self.root.glob("*/campaign.json")):
            try:
                c = self.load_campaign(d.parent.name)
            except (CampaignError, ValidationError, ValueError, OSError):
                continue
            if c:
                out.append(c)
        return sorted(out, key=lambda c: c.updated_at, reverse=True)

    def read_events(self, campaign_id: str, upto_revision: Optional[int] = None) -> List[Event]:
        """The committed events, oldest first; with `upto_revision`, only those up to it."""
        folder = self._folder(campaign_id)
        state = self.load_state(campaign_id)
        if state is None:
            return []
        limit = state.state_revision if upto_revision is None else min(upto_revision, state.state_revision)
        return [ev for _, ev in _raw_events(folder) if ev is not None and ev.revision <= limit]

    def read_timeline(self, campaign_id: str) -> List[Event]:
        return timeline(self.read_events(campaign_id))

    # ---- writing ----
    def create(self, campaign: Campaign, state: WorldState,
               events: Optional[List[Event]] = None) -> WorldState:
        """Write a new campaign at revision 0, then commit `events` (default: one
        campaign_created event) as revision 1."""
        folder = self._folder(campaign.id)
        with _lock(folder):
            if (folder / "campaign.json").exists():
                raise CampaignError(f"campaign {campaign.id} already exists")
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "checkpoints").mkdir(exist_ok=True)
            campaign = campaign.model_copy(update={"state_revision": 0})
            write_text(folder / "campaign.json", campaign.model_dump_json(indent=2))
            state = state.model_copy(update={"campaign_id": campaign.id, "state_revision": 0})
            write_text(folder / "state.json", state.model_dump_json(indent=2))
            (folder / "events.jsonl").touch()
            first = events if events is not None else [
                Event(type="campaign_created", source="system",
                      payload={"world_id": campaign.world_id, "scenario_id": campaign.scenario_id,
                               "player_id": campaign.player_id})]
            return self.commit(campaign.id, first, state, expected_revision=0)

    def commit(self, campaign_id: str, events: List[Event], state: WorldState,
               expected_revision: int, place: Optional[Dict[str, str]] = None) -> WorldState:
        """Store a turn: its events and the state after it, as one new revision."""
        folder = self._folder(campaign_id)
        with _lock(folder):
            current = self.load_state(campaign_id)
            if current is None:
                raise CampaignError(f"no campaign {campaign_id}")
            if current.state_revision != expected_revision:
                raise RevisionClash(f"campaign is at revision {current.state_revision}, "
                                    f"not {expected_revision}")
            revision = expected_revision + 1
            seq = _cut_uncommitted(folder, current.state_revision)
            stamped = []
            for ev in events:
                seq += 1
                stamped.append(ev.model_copy(update={"campaign_id": campaign_id, "seq": seq,
                                                     "revision": revision,
                                                     "world_time": ev.world_time or calendar.when(state)}))
            append_lines(folder / "events.jsonl", [e.model_dump_json() for e in stamped])
            new_state = state.model_copy(update={"campaign_id": campaign_id, "state_revision": revision,
                                                 "updated_at": _now()})
            write_text(folder / "state.json", new_state.model_dump_json(indent=2))   # commit point
            self._auto_checkpoint(folder, new_state)
            camp = self.load_campaign(campaign_id)
            if camp is not None:
                camp = camp.model_copy(update={**(place or {}), "state_revision": revision,
                                               "updated_at": new_state.updated_at})
                write_text(folder / "campaign.json", camp.model_dump_json(indent=2))
            return new_state

    def save_campaign(self, campaign: Campaign) -> None:
        """Rename, change status, etc. Never the revision: commit() owns that."""
        folder = self._folder(campaign.id)
        with _lock(folder):
            state = self.load_state(campaign.id)
            if state is None:
                raise CampaignError(f"no campaign {campaign.id}")
            campaign = campaign.model_copy(update={"state_revision": state.state_revision,
                                                   "updated_at": _now()})
            write_text(folder / "campaign.json", campaign.model_dump_json(indent=2))

    def delete(self, campaign_id: str) -> bool:
        folder = self._folder(campaign_id)
        with _lock(folder):
            if not folder.exists():
                return False
            shutil.rmtree(folder)
            return True

    # ---- recall (WHIMSY_PARITY_PLAN.md D-5): recall/<kind>.json in the campaign's folder ----
    def _recall_file(self, campaign_id: str, kind: str) -> Path:
        return self._folder(campaign_id) / "recall" / f"{_safe_id(kind)}.json"

    def recall_rows(self, campaign_id: str, kind: str) -> List[dict]:
        f = self._recall_file(campaign_id, kind)
        with _lock(self._folder(campaign_id)):
            data = json.loads(f.read_text()) if f.exists() else {}
        return [{"key": k, "vector": base64.b64decode(v["vector"]), "meta": v["meta"]} for k, v in sorted(data.items())]

    def recall_add(self, campaign_id: str, kind: str, rows: List[dict]) -> None:
        self._recall_write(campaign_id, kind, lambda data: data.update(
            {r["key"]: {"vector": base64.b64encode(r["vector"]).decode(), "meta": r["meta"]} for r in rows}))

    def recall_drop(self, campaign_id: str, kind: str, keys: List[str]) -> None:
        self._recall_write(campaign_id, kind, lambda data: [data.pop(k, None) for k in keys])

    def _recall_write(self, campaign_id: str, kind: str, change) -> None:
        folder = self._folder(campaign_id)
        with _lock(folder):
            if not folder.exists():
                return                              # deleted meanwhile: nothing to keep
            f = self._recall_file(campaign_id, kind)
            data = json.loads(f.read_text()) if f.exists() else {}
            change(data)
            f.parent.mkdir(exist_ok=True)
            write_text(f, json.dumps(data))

    # ---- drafts (#34): drafts/<id>.json in the campaign's folder ----
    def _drafts(self, campaign_id: str) -> Path:
        return self._folder(campaign_id) / "drafts"

    def save_draft(self, draft: Draft) -> Draft:
        folder = self._folder(draft.campaign_id)
        with _lock(folder):
            if not (folder / "campaign.json").exists():
                raise CampaignError(f"no campaign {draft.campaign_id}")
            drafts = self._drafts(draft.campaign_id)
            name = f"{_safe_id(draft.id)}.json"
            if any(p.name != name for p in drafts.glob("*.json")):
                raise Refused(DRAFT_OPEN)
            drafts.mkdir(exist_ok=True)
            write_text(drafts / name, draft.model_dump_json(indent=2))
            return draft

    def load_draft(self, campaign_id: str, draft_id: str) -> Optional[Draft]:
        return _read_model(self._drafts(campaign_id), f"{_safe_id(draft_id)}.json", "draft", Draft)

    def list_drafts(self, campaign_id: str) -> List[Draft]:
        drafts = self._drafts(campaign_id)
        out = [_read_model(drafts, p.name, "draft", Draft) for p in sorted(drafts.glob("*.json"))]
        return sorted((d for d in out if d is not None), key=lambda d: d.created_at)

    def delete_draft(self, campaign_id: str, draft_id: str) -> bool:
        folder = self._folder(campaign_id)
        with _lock(folder):
            p = self._drafts(campaign_id) / f"{_safe_id(draft_id)}.json"
            if not p.exists():
                return False
            p.unlink()
            _fsync_dir(p.parent)
            return True

    # ---- members (S-10): members.json in the campaign's folder, one row per account ----
    def members(self, campaign_id: str) -> List[CampaignMember]:
        folder = self._folder(campaign_id)
        if not (folder / "campaign.json").exists():
            raise CampaignError(f"no campaign {campaign_id}")
        f = folder / "members.json"
        rows = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
        return [CampaignMember.model_validate(r) for r in rows]

    def save_member(self, member: CampaignMember) -> CampaignMember:
        folder = self._folder(member.campaign_id)
        with _lock(folder):
            rows = [m for m in self.members(member.campaign_id) if m.account_id != member.account_id] + [member]
            write_text(folder / "members.json", json.dumps([m.model_dump() for m in rows], indent=2))
        return member

    # ---- checkpoints, rollback and branching ----
    @staticmethod
    def _pinned(folder: Path) -> Dict[str, str]:
        f = folder / "checkpoints" / "pinned.json"
        try:
            data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        except ValueError:
            data = {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def _auto_checkpoint(self, folder: Path, state: WorldState) -> None:
        cp = folder / "checkpoints"
        cp.mkdir(exist_ok=True)
        write_text(cp / f"{state.state_revision}.json", state.model_dump_json(indent=2))
        keep = set(self._pinned(folder))
        revs = sorted((int(p.stem) for p in cp.glob("*.json") if p.stem.isdigit()), reverse=True)
        for rev in revs[KEEP_CHECKPOINTS:]:
            if str(rev) not in keep:
                (cp / f"{rev}.json").unlink(missing_ok=True)

    def checkpoint(self, campaign_id: str, label: str = "") -> int:
        """Keep the current state for good (pinned), with a label. Returns its revision."""
        folder = self._folder(campaign_id)
        with _lock(folder):
            state = self.load_state(campaign_id)
            if state is None:
                raise CampaignError(f"no campaign {campaign_id}")
            self._auto_checkpoint(folder, state)
            pins = self._pinned(folder)
            pins[str(state.state_revision)] = (" ".join((label or "").split())[:80]
                                               or f"revision {state.state_revision}")
            write_text(folder / "checkpoints" / "pinned.json", json.dumps(pins, indent=2))
            return state.state_revision

    def checkpoints(self, campaign_id: str) -> List[int]:
        folder = self._folder(campaign_id) / "checkpoints"
        return sorted(int(p.stem) for p in folder.glob("*.json") if p.stem.isdigit())

    def checkpoint_list(self, campaign_id: str) -> List[dict]:
        """[{revision, label, pinned, undone}] newest first, for a picker."""
        pins = self._pinned(self._folder(campaign_id))
        gone = undone(self.read_events(campaign_id))
        return [{"revision": r, "label": pins.get(str(r), ""), "pinned": str(r) in pins, "undone": r in gone}
                for r in sorted(self.checkpoints(campaign_id), reverse=True)]

    def load_checkpoint(self, campaign_id: str, revision: int) -> Optional[WorldState]:
        return _read_model(self._folder(campaign_id) / "checkpoints", f"{int(revision)}.json",
                           "state", WorldState)

    def rollback(self, campaign_id: str, to_revision: int, expected_revision: int) -> WorldState:
        """Go back to the state at `to_revision`, as a new revision. Nothing is deleted: the
        events after it are undone (left out of the timeline) and the rollback is an event."""
        folder = self._folder(campaign_id)
        with _lock(folder):
            current = self.load_state(campaign_id)
            if current is None:
                raise CampaignError(f"no campaign {campaign_id}")
            to_revision = int(to_revision)
            if not 1 <= to_revision < current.state_revision:
                raise CampaignError(f"revision {to_revision} isn't before the current one")
            if to_revision in undone(self.read_events(campaign_id)):
                raise CampaignError(f"revision {to_revision} was itself undone")
            old = self.load_checkpoint(campaign_id, to_revision)
            if old is None:
                raise CampaignError(f"no checkpoint kept for revision {to_revision}")
            ev = Event(type="rolled_back", source="player",
                       payload={"to_revision": to_revision, "from_revision": current.state_revision})
            return self.commit(campaign_id, [ev], old, expected_revision)

    def branch(self, campaign_id: str, to_revision: int, new: Campaign) -> WorldState:
        """A new campaign that starts from this one at `to_revision`: its state then, and its
        events up to then (same ids; the new campaign's id on them). The original is untouched."""
        src = self._folder(campaign_id)
        with _lock(src):
            state = self.load_checkpoint(campaign_id, to_revision)
            if state is None:
                raise CampaignError(f"no checkpoint kept for revision {to_revision}")
            current = self.load_state(campaign_id)
            if current is None or int(to_revision) > current.state_revision:
                raise CampaignError("that revision is in the future")
            all_events = self.read_events(campaign_id)
            if int(to_revision) in undone(all_events):
                raise CampaignError(f"revision {to_revision} was undone")
            events = [e for e in all_events if e.revision <= int(to_revision)]
        dst = self._folder(new.id)
        with _lock(dst):
            if (dst / "campaign.json").exists():
                raise CampaignError(f"campaign {new.id} already exists")
            dst.mkdir(parents=True, exist_ok=True)
            (dst / "checkpoints").mkdir(exist_ok=True)
            new = new.model_copy(update={"state_revision": state.state_revision,
                                         "branched_from": {"campaign_id": campaign_id,
                                                           "revision": int(to_revision)}})
            write_text(dst / "campaign.json", new.model_dump_json(indent=2))
            write_text(dst / "events.jsonl", "".join(
                e.model_copy(update={"campaign_id": new.id}).model_dump_json() + "\n" for e in events))
            state = state.model_copy(update={"campaign_id": new.id})
            write_text(dst / "state.json", state.model_dump_json(indent=2))
            self._auto_checkpoint(dst, state)
            ev = Event(type="branched", source="player",
                       payload={"from_campaign": campaign_id, "from_revision": int(to_revision)})
            return self.commit(new.id, [ev], state, state.state_revision)

    def restore(self, copy: CampaignCopy) -> None:
        camp = copy.campaign
        folder = self._folder(camp.id)
        with _lock(folder):
            if (folder / "campaign.json").exists():
                raise CampaignError(f"campaign {camp.id} already exists")
            (folder / "checkpoints").mkdir(parents=True, exist_ok=True)
            for rev, st in copy.checkpoints.items():
                write_text(folder / "checkpoints" / f"{int(rev)}.json", st.model_dump_json(indent=2))
            if copy.pins:
                write_text(folder / "checkpoints" / "pinned.json",
                           json.dumps({str(r): t for r, t in copy.pins.items()}, indent=2))
            write_text(folder / "events.jsonl", "".join(e.model_dump_json() + "\n" for e in copy.events))
            write_text(folder / "state.json", copy.state.model_dump_json(indent=2))
            # campaign.json last: until it is there, the campaign isn't.
            write_text(folder / "campaign.json", camp.model_copy(
                update={"state_revision": copy.state.state_revision}).model_dump_json(indent=2))


# --------------------------------------------------------------------------
# A project's stores
# --------------------------------------------------------------------------
def open_tenant(root: Path, project_id: str = DEFAULT_PROJECT, user_id: str = "") -> Tenant:
    """The file stores of one project under `root` (e.g. data/campaign)."""
    folder = Path(root) / "projects" / _safe_id(project_id)
    (folder / "campaigns").mkdir(parents=True, exist_ok=True)
    from chat.files import FileChatStore            # chat.files builds on this module
    return Tenant(project_id=project_id, catalog=FileCatalog(folder, project_id),
                  campaigns=FileCampaignStore(folder / "campaigns"), user_id=user_id,
                  chats=FileChatStore(folder, project_id))
