"""The chat store on JSON files, beside a project's campaigns (campaign/files.py):

    <root>/projects/<project_id>/
      chats/<id>.json                       Chat
      pairings/<template_id>__<player_id>.json   Pairing
      chat_recall/<owner>/<kind>.json       recall rows

Writes are atomic (campaign.files.write_text) and take the project's chat lock.
"""
from __future__ import annotations

import base64
import json
import threading
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import ValidationError

from campaign.files import _now, _safe_id, write_text
from campaign.ports import CampaignError, NotFound, RevisionClash
from chat.models import SCHEMA_VERSION, Chat, Pairing, chat_owner, pair_owner

_locks: Dict[str, threading.RLock] = {}
_guard = threading.Lock()


def _lock(folder: Path) -> threading.RLock:
    with _guard:
        return _locks.setdefault(str(folder.resolve()), threading.RLock())


def readable(data: dict, what: str) -> dict:
    if int(data.get("schema_version") or 1) > SCHEMA_VERSION:
        raise CampaignError(f"a {what} is schema {data['schema_version']}, newer than this engine reads ({SCHEMA_VERSION})")
    return data


class FileChatStore:
    def __init__(self, folder: Path, project_id: str):
        self.folder, self.project_id = Path(folder), project_id
        self.chats, self.pair_dir, self.recall = self.folder / "chats", self.folder / "pairings", self.folder / "chat_recall"

    def _chat(self, chat_id: str) -> Path:
        return self.chats / f"{_safe_id(chat_id)}.json"

    def _pair(self, template_id: str, player_id: str) -> Path:
        return self.pair_dir / f"{_safe_id(template_id)}__{_safe_id(player_id)}.json"

    def _read_chat(self, path: Path) -> Optional[Chat]:
        if not path.exists():
            return None
        return Chat.model_validate(readable(json.loads(path.read_text(encoding="utf-8")), "chat"))

    # ---- chats ----
    def create(self, chat: Chat) -> Chat:
        path = self._chat(chat.id)
        with _lock(self.folder):
            if path.exists():
                raise CampaignError(f"chat {chat.id} exists")
            now = _now()
            chat = chat.model_copy(update={"project_id": self.project_id, "revision": 1,
                                           "created_at": now, "updated_at": now})
            self.chats.mkdir(parents=True, exist_ok=True)
            write_text(path, chat.model_dump_json(indent=2))
        return chat

    def load(self, chat_id: str) -> Optional[Chat]:
        try:
            path = self._chat(chat_id)
        except CampaignError:
            return None
        with _lock(self.folder):
            return self._read_chat(path)

    def list(self) -> List[Chat]:
        out = []
        with _lock(self.folder):
            for p in self.chats.glob("*.json"):
                try:
                    c = self._read_chat(p)
                except (CampaignError, ValidationError, ValueError, OSError):
                    continue
                if c:
                    out.append(c)
        return sorted(out, key=lambda c: c.updated_at, reverse=True)

    def save(self, chat: Chat, expected_revision: int) -> Chat:
        path = self._chat(chat.id)
        with _lock(self.folder):
            stored = self._read_chat(path)
            if stored is None:
                raise NotFound(f"no chat {chat.id}")
            if stored.revision != expected_revision:
                raise RevisionClash(f"chat {chat.id} is at revision {stored.revision}, not {expected_revision}")
            chat = chat.model_copy(update={"project_id": self.project_id, "revision": stored.revision + 1,
                                           "created_at": stored.created_at, "updated_at": _now()})
            write_text(path, chat.model_dump_json(indent=2))
        return chat

    def delete(self, chat_id: str) -> bool:
        try:
            path = self._chat(chat_id)
        except CampaignError:
            return False
        with _lock(self.folder):
            if not path.exists():
                return False
            path.unlink()
            self._drop_owner(chat_owner(chat_id))
            return True

    # ---- pairings ----
    def pairing(self, template_id: str, player_id: str) -> Pairing:
        path = self._pair(template_id, player_id)
        with _lock(self.folder):
            if path.exists():
                return Pairing.model_validate(readable(json.loads(path.read_text(encoding="utf-8")), "pairing"))
        return Pairing(project_id=self.project_id, template_id=template_id, player_id=player_id)

    def save_pairing(self, pairing: Pairing, expected_revision: int) -> Pairing:
        path = self._pair(pairing.template_id, pairing.player_id)
        with _lock(self.folder):
            stored = self.pairing(pairing.template_id, pairing.player_id)
            if stored.revision != expected_revision:
                raise RevisionClash(f"pairing {pairing.key} is at revision {stored.revision}, not {expected_revision}")
            pairing = pairing.model_copy(update={"project_id": self.project_id, "revision": stored.revision + 1,
                                                 "updated_at": _now()})
            self.pair_dir.mkdir(parents=True, exist_ok=True)
            write_text(path, pairing.model_dump_json(indent=2))
        return pairing

    def pairings(self) -> List[Pairing]:
        out = []
        with _lock(self.folder):
            for p in sorted(self.pair_dir.glob("*.json")):
                try:
                    out.append(Pairing.model_validate(readable(json.loads(p.read_text(encoding="utf-8")), "pairing")))
                except (CampaignError, ValidationError, ValueError, OSError):
                    continue
        return out

    def restore_pairing(self, pairing: Pairing) -> Pairing:
        path = self._pair(pairing.template_id, pairing.player_id)
        pairing = pairing.model_copy(update={"project_id": self.project_id})
        with _lock(self.folder):
            if path.exists():
                raise CampaignError(f"pairing {pairing.key} exists")
            self.pair_dir.mkdir(parents=True, exist_ok=True)
            write_text(path, pairing.model_dump_json(indent=2))
        return pairing

    def delete_pairing(self, template_id: str, player_id: str) -> bool:
        path = self._pair(template_id, player_id)
        with _lock(self.folder):
            if not path.exists():
                return False
            path.unlink()
            self._drop_owner(pair_owner(template_id, player_id))
            return True

    def drop_template(self, template_id: str) -> int:
        _safe_id(template_id)
        n = 0
        with _lock(self.folder):
            for c in self.list():
                if c.template_id == template_id and self.delete(c.id):
                    n += 1
            for p in list(self.pair_dir.glob(f"{template_id}__*.json")):
                p.unlink()
                self._drop_owner(pair_owner(template_id, p.stem[len(template_id) + 2:]))
        return n

    def drop_player(self, player_id: str) -> int:
        _safe_id(player_id)
        n = 0
        with _lock(self.folder):
            for c in self.list():
                if c.player_id == player_id and self.delete(c.id):
                    n += 1
            for p in list(self.pair_dir.glob(f"*__{player_id}.json")):
                p.unlink()
                self._drop_owner(pair_owner(p.stem[:-(len(player_id) + 2)], player_id))
        return n

    # ---- recall ----
    def _owner(self, owner: str) -> Path:
        return self.recall / _safe_id(owner)

    def _drop_owner(self, owner: str) -> None:
        folder = self._owner(owner)
        if folder.exists():
            for f in folder.glob("*.json"):
                f.unlink()
            folder.rmdir()

    def recall_rows(self, owner: str, kind: str) -> List[dict]:
        f = self._owner(owner) / f"{_safe_id(kind)}.json"
        with _lock(self.folder):
            data = json.loads(f.read_text()) if f.exists() else {}
        return [{"key": k, "vector": base64.b64decode(v["vector"]), "meta": v["meta"]} for k, v in sorted(data.items())]

    def recall_add(self, owner: str, kind: str, rows: List[dict]) -> None:
        self._recall_write(owner, kind, lambda data: data.update(
            {r["key"]: {"vector": base64.b64encode(r["vector"]).decode(), "meta": r["meta"]} for r in rows}))

    def recall_drop(self, owner: str, kind: str, keys: List[str]) -> None:
        self._recall_write(owner, kind, lambda data: [data.pop(k, None) for k in keys])

    def _recall_write(self, owner: str, kind: str, change) -> None:
        f = self._owner(owner) / f"{_safe_id(kind)}.json"
        with _lock(self.folder):
            data = json.loads(f.read_text()) if f.exists() else {}
            change(data)
            f.parent.mkdir(parents=True, exist_ok=True)
            write_text(f, json.dumps(data))
