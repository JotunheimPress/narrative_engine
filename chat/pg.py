"""The chat store on Postgres (WHIMSY_CHAT_PLAN.md D-4): one row per chat and per pairing, each a whole
JSON document, saved only at the revision it was read at."""
from __future__ import annotations

import json
import logging
from typing import List, Optional

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql import insert

from campaign.db import Db, chat_recall, chats, pairings
from campaign.files import _now
from campaign.pg import _id
from campaign.ports import CampaignError, NotFound, RevisionClash
from chat.files import readable
from chat.models import Chat, Pairing, chat_owner, pair_owner

log = logging.getLogger(__name__)


class PgChatStore:
    def __init__(self, db: Db, project_id: str):
        self.db, self.project_id = db, project_id

    def _chat(self, chat_id: str):
        return sa.and_(chats.c.project_id == self.project_id, chats.c.id == _id(chat_id))

    def _pair(self, template_id: str, player_id: str):
        return sa.and_(pairings.c.project_id == self.project_id, pairings.c.template_id == _id(template_id),
                       pairings.c.player_id == _id(player_id))

    def _owner(self, owner: str):
        return sa.and_(chat_recall.c.project_id == self.project_id, chat_recall.c.owner == _id(owner))

    # ---- chats ----
    def create(self, chat: Chat) -> Chat:
        _id(chat.id)
        now = _now()
        chat = chat.model_copy(update={"project_id": self.project_id, "revision": 1, "created_at": now, "updated_at": now})
        with self.db.tx() as c:
            done = c.scalar(insert(chats).values(
                project_id=self.project_id, id=chat.id, template_id=chat.template_id, player_id=chat.player_id,
                revision=1, updated_at=now, doc=chat.model_dump_json()).on_conflict_do_nothing().returning(chats.c.id))
        if done is None:
            raise CampaignError(f"chat {chat.id} exists")
        return chat

    def load(self, chat_id: str) -> Optional[Chat]:
        try:
            where = self._chat(chat_id)
        except CampaignError:
            return None
        with self.db.tx() as c:
            doc = c.scalar(sa.select(chats.c.doc).where(where))
        return None if doc is None else Chat.model_validate(readable(doc, "chat"))

    def list(self) -> List[Chat]:
        with self.db.tx() as c:
            rows = c.execute(sa.select(chats.c.id, chats.c.doc).where(chats.c.project_id == self.project_id)
                             .order_by(chats.c.updated_at.desc())).all()
        out = []
        for chat_id, doc in rows:
            try:
                out.append(Chat.model_validate(readable(doc, "chat")))
            except (CampaignError, ValidationError):
                log.warning("unreadable chat %s", chat_id)
        return out

    def save(self, chat: Chat, expected_revision: int) -> Chat:
        where = self._chat(chat.id)
        with self.db.tx() as c:
            row = c.execute(sa.select(chats.c.revision, chats.c.doc).where(where).with_for_update()).first()
            if row is None:
                raise NotFound(f"no chat {chat.id}")
            if row.revision != expected_revision:
                raise RevisionClash(f"chat {chat.id} is at revision {row.revision}, not {expected_revision}")
            chat = chat.model_copy(update={"project_id": self.project_id, "revision": row.revision + 1,
                                           "created_at": row.doc.get("created_at", chat.created_at),
                                           "updated_at": _now()})
            c.execute(sa.update(chats).where(where).values(
                template_id=chat.template_id, player_id=chat.player_id, revision=chat.revision,
                updated_at=chat.updated_at, doc=chat.model_dump_json()))
        return chat

    def delete(self, chat_id: str) -> bool:
        try:
            where = self._chat(chat_id)
        except CampaignError:
            return False
        with self.db.tx() as c:
            gone = c.scalar(sa.delete(chats).where(where).returning(chats.c.id)) is not None
            if gone:
                c.execute(sa.delete(chat_recall).where(self._owner(chat_owner(chat_id))))
        return gone

    # ---- pairings ----
    def pairing(self, template_id: str, player_id: str) -> Pairing:
        with self.db.tx() as c:
            doc = c.scalar(sa.select(pairings.c.doc).where(self._pair(template_id, player_id)))
        if doc is None:
            return Pairing(project_id=self.project_id, template_id=template_id, player_id=player_id)
        return Pairing.model_validate(readable(doc, "pairing"))

    def save_pairing(self, pairing: Pairing, expected_revision: int) -> Pairing:
        where = self._pair(pairing.template_id, pairing.player_id)
        with self.db.tx() as c:
            # One pairing's first save and another can race: the row lock covers only rows that exist, so a
            # missing row is inserted with nothing on conflict, and losing that is a clash too.
            stored = c.scalar(sa.select(pairings.c.revision).where(where).with_for_update())
            if (stored or 0) != expected_revision:
                raise RevisionClash(f"pairing {pairing.key} is at revision {stored or 0}, not {expected_revision}")
            pairing = pairing.model_copy(update={"project_id": self.project_id, "revision": expected_revision + 1,
                                                 "updated_at": _now()})
            doc = pairing.model_dump_json()
            if stored is None:
                if c.scalar(insert(pairings).values(
                        project_id=self.project_id, template_id=pairing.template_id, player_id=pairing.player_id,
                        revision=1, doc=doc).on_conflict_do_nothing().returning(pairings.c.revision)) is None:
                    raise RevisionClash(f"pairing {pairing.key} was saved meanwhile")
            else:
                c.execute(sa.update(pairings).where(where).values(revision=pairing.revision, doc=doc))
        return pairing

    def pairings(self) -> List[Pairing]:
        with self.db.tx() as c:
            rows = c.execute(sa.select(pairings.c.template_id, pairings.c.player_id, pairings.c.doc)
                             .where(pairings.c.project_id == self.project_id)
                             .order_by(pairings.c.template_id, pairings.c.player_id)).all()
        out = []
        for template_id, player_id, doc in rows:
            try:
                out.append(Pairing.model_validate(readable(doc, "pairing")))
            except (CampaignError, ValidationError):
                log.warning("unreadable pairing %s__%s", template_id, player_id)
        return out

    def restore_pairing(self, pairing: Pairing) -> Pairing:
        self._pair(pairing.template_id, pairing.player_id)
        pairing = pairing.model_copy(update={"project_id": self.project_id})
        with self.db.tx() as c:
            done = c.scalar(insert(pairings).values(
                project_id=self.project_id, template_id=pairing.template_id, player_id=pairing.player_id,
                revision=pairing.revision, doc=pairing.model_dump_json())
                .on_conflict_do_nothing().returning(pairings.c.revision))
        if done is None:
            raise CampaignError(f"pairing {pairing.key} exists")
        return pairing

    def delete_pairing(self, template_id: str, player_id: str) -> bool:
        with self.db.tx() as c:
            gone = c.scalar(sa.delete(pairings).where(self._pair(template_id, player_id))
                            .returning(pairings.c.revision)) is not None
            if gone:
                c.execute(sa.delete(chat_recall).where(self._owner(pair_owner(template_id, player_id))))
        return gone

    def drop_template(self, template_id: str) -> int:
        _id(template_id)
        with self.db.tx() as c:
            ids = c.scalars(sa.delete(chats).where(chats.c.project_id == self.project_id,
                                                   chats.c.template_id == template_id).returning(chats.c.id)).all()
            players = c.scalars(sa.delete(pairings).where(pairings.c.project_id == self.project_id,
                                                          pairings.c.template_id == template_id)
                                .returning(pairings.c.player_id)).all()
            owners = [chat_owner(i) for i in ids] + [pair_owner(template_id, p) for p in players]
            if owners:
                c.execute(sa.delete(chat_recall).where(chat_recall.c.project_id == self.project_id,
                                                       chat_recall.c.owner.in_(owners)))
        return len(ids)

    def drop_player(self, player_id: str) -> int:
        _id(player_id)
        with self.db.tx() as c:
            ids = c.scalars(sa.delete(chats).where(chats.c.project_id == self.project_id,
                                                   chats.c.player_id == player_id).returning(chats.c.id)).all()
            templates = c.scalars(sa.delete(pairings).where(pairings.c.project_id == self.project_id,
                                                            pairings.c.player_id == player_id)
                                  .returning(pairings.c.template_id)).all()
            owners = [chat_owner(i) for i in ids] + [pair_owner(tid, player_id) for tid in templates]
            if owners:
                c.execute(sa.delete(chat_recall).where(chat_recall.c.project_id == self.project_id,
                                                       chat_recall.c.owner.in_(owners)))
        return len(ids)

    # ---- recall ----
    def recall_rows(self, owner: str, kind: str) -> List[dict]:
        with self.db.tx() as c:
            return [{"key": r.key, "vector": bytes(r.vector), "meta": r.meta} for r in c.execute(
                sa.select(chat_recall.c.key, chat_recall.c.vector, chat_recall.c.meta)
                .where(self._owner(owner), chat_recall.c.kind == kind).order_by(chat_recall.c.key))]

    def recall_add(self, owner: str, kind: str, rows: List[dict]) -> None:
        if not rows:
            return
        _id(owner)
        with self.db.tx() as c:
            stmt = insert(chat_recall).values([dict(project_id=self.project_id, owner=owner, kind=kind, key=r["key"],
                                                    vector=r["vector"], meta=json.dumps(r["meta"])) for r in rows])
            c.execute(stmt.on_conflict_do_update(index_elements=["project_id", "owner", "kind", "key"],
                                                 set_={"vector": stmt.excluded.vector, "meta": stmt.excluded.meta}))

    def recall_drop(self, owner: str, kind: str, keys: List[str]) -> None:
        if keys:
            with self.db.tx() as c:
                c.execute(sa.delete(chat_recall).where(self._owner(owner), chat_recall.c.kind == kind,
                                                       chat_recall.c.key.in_(list(keys))))
