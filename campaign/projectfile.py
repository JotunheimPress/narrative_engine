"""A project as one file, to start it again on another install (WHIMSY_PARITY_PLAN.md S-24, Whimsy #134;
WHIMSY_CHAT_PLAN.md S-11): every template, player character, world and scenario, the chat settings, and
where each pairing's relationship starts, in `narrative_engine_project` v2.

    manifest.json                               {format, version, exported_at, counts}
    templates/<id>.json   players/<id>.json   worlds/<id>.json   scenarios/<id>.json
    chat_settings/chat.json   pairings/<template_id>__<player_id>.json   (v2: a PairingDefault)

**A clean start, not a backup** (chat D-30, the owner's call): nothing that happened travels. No
campaigns, chats, memories or recall rows; a pairing goes only as its default relationship, and arrives
there with no history. Moving history between installs is a backup and restore of its own (#99).
A v1 file still reads: its records come in, and its campaigns are counted as left out, never read.

**Import** merges into a project and **never overwrites**: an item whose id is already in the project
is kept as it is and reported as skipped (a pairing, once it has been saved there); everything else is
added with its own id, so references between items hold. The archive is untrusted: names, sizes and every
record are checked, and the whole file is read before anything is written. If writing fails, what this
import added is removed.

`snapshot` and `CampaignStore.restore` copy a campaign whole; the project file no longer uses them, the
backup will.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Dict, List, Tuple

from pydantic import ValidationError

from campaign import layers
from campaign.importfiles import KINDS, read_record
from campaign.models import Scenario, World
from campaign.ports import CampaignCopy, CampaignError, Refused, Tenant
from chat.models import ChatSettings, Pairing, PairingDefault

FORMAT = "narrative_engine_project"
VERSION = 2
RECORDS = {**KINDS, "chat_settings": ChatSettings}      # catalog collections, one file per record
MAX_ENTRIES = 200_000
MAX_FILE = 512 * 1024 ** 2                 # uncompressed, one file
MAX_TOTAL = 4 * 1024 ** 3                  # uncompressed, the whole archive
MAX_RATIO = 400                            # uncompressed / compressed, for a file over 1 MiB
MAX_UPLOAD = 1024 ** 3                     # the zip as sent
SKIPPED_LISTED = 200

# An id as the stores take it (files._safe_id, pg._id), and short enough to be a file name.
_ID = r"[^/\\.\x00-\x1f][^/\\\x00-\x1f]{0,199}"
_NAME = re.compile(rf"^(manifest\.json|(templates|players|worlds|scenarios|chat_settings|pairings)/{_ID}\.json"
                   rf"|campaigns/{_ID}/(campaign\.json|state\.json|events\.jsonl|checkpoints/(\d{{1,9}}|pinned)\.json))$")


class ProjectFileError(Refused):
    """The file can't be imported; the message says why."""


# --- export --------------------------------------------------------------------------------
def snapshot(tenant: Tenant, campaign_id: str) -> CampaignCopy | None:
    """One campaign, consistent: its state, then its events and checkpoints up to that revision."""
    store = tenant.campaigns
    camp, state = store.load_campaign(campaign_id), store.load_state(campaign_id)
    if camp is None or state is None:
        return None
    rev = state.state_revision
    listed = [c for c in store.checkpoint_list(campaign_id) if c["revision"] <= rev]
    cps = {c["revision"]: cp for c in listed if (cp := store.load_checkpoint(campaign_id, c["revision"])) is not None}
    return CampaignCopy(camp.model_copy(update={"state_revision": rev}), state,
                        store.read_events(campaign_id, upto_revision=rev), cps,
                        {c["revision"]: c["label"] for c in listed if c["pinned"] and c["revision"] in cps})


def export_project(tenant: Tenant, out: BinaryIO) -> dict:
    """Write the project's file to `out`; returns the manifest."""
    cat = tenant.catalog
    counts = {k: 0 for k in (*RECORDS, "pairings")}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        def put(name: str, body: str) -> None:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o600 << 16
            zf.writestr(info, body.encode())

        for kind in RECORDS:
            for item in getattr(cat, kind).list():
                put(f"{kind}/{item.id}.json", item.model_dump_json(indent=2))
                counts[kind] += 1
        if tenant.chats is not None:
            for p in tenant.chats.pairings():
                if p.default is not None:
                    seed = PairingDefault(template_id=p.template_id, player_id=p.player_id, default=p.default)
                    put(f"pairings/{seed.key}.json", seed.model_dump_json(indent=2))
                    counts["pairings"] += 1
        manifest = {"format": FORMAT, "version": VERSION,
                    "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "counts": counts}
        put("manifest.json", json.dumps(manifest, indent=2))
    return manifest


def filename(manifest: dict) -> str:
    return f"narrative-engine-project-{str(manifest.get('exported_at', ''))[:10] or 'export'}.zip"


# --- import --------------------------------------------------------------------------------
@dataclass
class Contents:
    manifest: dict
    records: Dict[str, list] = field(default_factory=dict)        # kind -> models
    pairings: List[PairingDefault] = field(default_factory=list)
    campaigns_left_out: int = 0                                    # a v1 file's, never read (D-30)


def _check(infos: List[zipfile.ZipInfo]) -> None:
    if len(infos) > MAX_ENTRIES:
        raise ProjectFileError(f"too many files ({len(infos)})")
    names, total = set(), 0
    for info in infos:
        name = info.filename
        if not _NAME.match(name) or name in names:
            raise ProjectFileError(f"{name}: not part of a project file")
        names.add(name)
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ProjectFileError(f"{name}: links aren't allowed")
        if info.file_size > MAX_FILE:
            raise ProjectFileError(f"{name} is too large")
        if info.file_size > 1024 ** 2 and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise ProjectFileError(f"{name} is compressed too tightly to be safe")
        total += info.file_size
    if total > MAX_TOTAL:
        raise ProjectFileError("too large")
    if "manifest.json" not in names:
        raise ProjectFileError("not a project file (no manifest.json)")


def _manifest(zf: zipfile.ZipFile) -> dict:
    m = json.loads(zf.read("manifest.json").decode("utf-8"))
    if not isinstance(m, dict) or m.get("format") != FORMAT:
        raise ProjectFileError("not a project file")
    version = m.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ProjectFileError("its manifest has no valid version")
    if version > VERSION:
        raise ProjectFileError(f"it was made by a newer version of the format ({version})")
    return m


def read_file(source: BinaryIO) -> Contents:
    """Read and check the whole file. Writes nothing but a temporary folder, removed before it returns."""
    tmp = Path(tempfile.mkdtemp(prefix="ne-project-"))
    try:
        with zipfile.ZipFile(source) as zf:
            infos = [i for i in zf.infolist() if not i.filename.endswith("/")]
            _check(infos)
            out = Contents(_manifest(zf))
            for info in infos:
                dest = tmp.joinpath(*info.filename.split("/"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(dest, "wb") as f:
                    shutil.copyfileobj(src, f)
        for kind, cls in RECORDS.items():
            out.records[kind] = [_one(p, lambda p=p, cls=cls: read_record(p, cls))
                                 for p in sorted((tmp / kind).glob("*.json"))]
        out.pairings = [_one(p, lambda p=p: _pairing_file(p)) for p in sorted((tmp / "pairings").glob("*.json"))]
        out.campaigns_left_out = sum(1 for p in (tmp / "campaigns").glob("*/campaign.json"))
        return out
    except ProjectFileError:
        raise
    except (zipfile.BadZipFile, EOFError) as exc:
        raise ProjectFileError(f"not a readable zip file ({exc})")
    except (ValueError, KeyError, RuntimeError, NotImplementedError, RecursionError, OverflowError, OSError,
            zipfile.LargeZipFile) as exc:
        raise ProjectFileError(f"unreadable ({exc})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _pairing_file(path: Path) -> PairingDefault:
    item = PairingDefault.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if item.key != path.stem:
        raise CampaignError(f"it is {item.key!r}, not its file name")
    return item


def _one(path: Path, read):
    try:
        return read()
    except (CampaignError, ValidationError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ProjectFileError(f"{'/'.join(path.parts[-2:])}: {str(exc).splitlines()[0]}")


def _name(item) -> str:
    return str(getattr(item, "name", "") or "")


def import_file(tenant: Tenant, contents: Contents, dry_run: bool = False) -> dict:
    """Add what the project doesn't have; keep what it has. Returns what was (or would be) added and skipped."""
    cat, project, chats = tenant.catalog, tenant.project_id, tenant.chats
    added = {k: 0 for k in (*RECORDS, "pairings")}
    skipped = dict(added)
    listed: List[dict] = []
    todo: List[Tuple[str, object]] = []
    for kind, items in contents.records.items():
        coll = getattr(cat, kind)
        for item in items:
            if coll.get(item.id) is not None:
                skipped[kind] += 1
                listed.append({"kind": kind, "id": item.id, "name": _name(item)})
            else:
                todo.append((kind, item.model_copy(update={"project_id": project})))
    for _, item in todo:
        if isinstance(item, (World, Scenario)):
            layers.unread(item)
    # A setting before the worlds that build on it (WORLD_ERAS_PLAN.md S-7). Sorting keeps the rest in order.
    todo.sort(key=lambda x: (list(contents.records).index(x[0]), getattr(x[1], "kind", "") != "setting"))
    players = {p.id for p in cat.players.list()} | {i.id for i in contents.records.get("players", [])}
    todo = [(kind, item.model_copy(update={"default_player_id": ""}))
            if kind == "chat_settings" and item.default_player_id not in players else (kind, item)
            for kind, item in todo]                     # a default must name a player there (WHIMSY_FRONTEND_PLAN.md S-5)
    if chats is None and contents.pairings:
        raise ProjectFileError("this project can't hold chats")
    for seed in contents.pairings:
        if chats.pairing(seed.template_id, seed.player_id).revision > 0:      # saved there: its own, kept
            skipped["pairings"] += 1
            listed.append({"kind": "pairings", "id": seed.key, "name": seed.key})
        else:
            todo.append(("pairings", Pairing(
                template_id=seed.template_id, player_id=seed.player_id, default=seed.default,
                relationship=seed.default.relationship(seed.template_id, seed.player_id), revision=1)))
    for kind, _ in todo:
        added[kind] += 1
    report = {"added": added, "skipped": skipped, "skipped_items": listed[:SKIPPED_LISTED],
              "left_out": {"campaigns": contents.campaigns_left_out}, "dry_run": dry_run}
    if dry_run:
        return report
    done: List[Tuple[str, object]] = []
    try:
        for kind, item in todo:
            if kind == "pairings":
                p = chats.restore_pairing(item)
                done.append((kind, (p.template_id, p.player_id)))
            else:
                done.append((kind, getattr(cat, kind).save(item).id))
    except BaseException:
        for kind, item_id in reversed(done):
            if kind == "pairings":
                chats.delete_pairing(*item_id)
            else:
                getattr(cat, kind).delete(item_id)
        raise
    return report


def read_upload(data: bytes) -> Contents:
    return read_file(io.BytesIO(data))
