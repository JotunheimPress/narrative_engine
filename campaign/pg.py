"""Postgres implementations of the campaign ports (campaign/ports.py, CAMPAIGN_POSTGRES_PLAN.md).

A commit is one transaction holding the campaign's row: it either happened or it didn't. Every query names
the project. Records are validated on the way out, as the file store does.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Generic, List, Optional, Type, TypeVar

import sqlalchemy as sa
from pydantic import BaseModel, ValidationError
from sqlalchemy.dialects.postgresql import insert

from campaign import calendar, files
from campaign.db import Db, campaign_members, campaigns, checkpoints, drafts, events, recall, records
from campaign.files import _now, _safe_id
from campaign.models import Campaign, CampaignMember, Draft, Event, PlayerCharacter, Scenario, Template, World, WorldState
from campaign.ports import DRAFT_OPEN, CampaignCopy, CampaignError, Refused, RevisionClash, Tenant, timeline, undone

log = logging.getLogger(__name__)
M = TypeVar("M", bound=BaseModel)
KEEP_CHECKPOINTS = files.KEEP_CHECKPOINTS


def _id(item_id: str) -> str:
    """The same ids the file store takes, minus what Postgres text can't hold."""
    if "\0" in _safe_id(item_id):
        raise CampaignError(f"bad id {item_id!r}")
    return item_id


def _read(kind: str, cls: Type[M], data: Any) -> M:
    """A stored dict as a model, brought up to its schema in memory (written back at its next change)."""
    version, current = int(data.get("schema_version") or 1), files.SCHEMA_VERSIONS[kind]
    if version > current:
        raise CampaignError(f"a {kind} is schema {version}, newer than this engine reads ({current})")
    while version < current:
        step = files.MIGRATIONS.get(kind, {}).get(version)
        if step is None:
            raise CampaignError(f"no migration for {kind} schema {version}")
        data, version = step(dict(data)), version + 1
        data["schema_version"] = version
    return cls.model_validate(data)


class PgCollection(Generic[M]):
    def __init__(self, db: Db, project_id: str, kind: str, cls: Type[M]):
        self.db, self.project_id, self.kind, self.cls = db, project_id, kind, cls
        self._mine = sa.and_(records.c.project_id == project_id, records.c.kind == kind)

    def get(self, item_id: str) -> Optional[M]:
        try:
            _id(item_id)
        except CampaignError:
            return None
        with self.db.tx() as c:
            doc = c.scalar(sa.select(records.c.doc).where(self._mine, records.c.id == item_id))
        return None if doc is None else self.cls.model_validate(doc)

    def list(self) -> List[M]:
        with self.db.tx() as c:
            rows = c.execute(sa.select(records.c.id, records.c.doc).where(self._mine).order_by(records.c.id)).all()
        out = []
        for item_id, doc in rows:
            try:
                out.append(self.cls.model_validate(doc))
            except ValidationError:
                log.warning("unreadable %s %s", self.kind, item_id)
        return out

    def save(self, item: M) -> M:
        _id(item.id)
        if "updated_at" in type(item).model_fields:
            item = item.model_copy(update={"updated_at": _now()})
        doc = item.model_dump_json()
        with self.db.tx() as c:
            c.execute(insert(records)
                      .values(project_id=self.project_id, kind=self.kind, id=item.id, doc=doc)
                      .on_conflict_do_update(index_elements=["project_id", "kind", "id"], set_={"doc": doc}))
        return item

    def delete(self, item_id: str) -> bool:
        try:
            _id(item_id)
        except CampaignError:
            return False
        with self.db.tx() as c:
            return c.scalar(sa.delete(records).where(self._mine, records.c.id == item_id)
                            .returning(records.c.id)) is not None


class PgCatalog:
    def __init__(self, db: Db, project_id: str):
        from campaign.npc_templates import NpcLink, SourcedTemplates, TemplateSource
        self.templates = SourcedTemplates(project_id, PgCollection(db, project_id, "template", Template),
                                          PgCollection(db, project_id, "npc_link", NpcLink),
                                          PgCollection(db, project_id, "template_source", TemplateSource),
                                          key=f"pg:{project_id}")
        self.players: PgCollection[PlayerCharacter] = PgCollection(db, project_id, "player", PlayerCharacter)
        self.worlds: PgCollection[World] = PgCollection(db, project_id, "world", World)
        from campaign import hub_in
        self.templates.arrived = lambda templates: hub_in.arrived(self, templates)
        self.scenarios: PgCollection[Scenario] = PgCollection(db, project_id, "scenario", Scenario)
        from chat.models import ChatSettings
        self.chat_settings: PgCollection[ChatSettings] = PgCollection(db, project_id, "chat_settings", ChatSettings)


class PgCampaignStore:
    def __init__(self, db: Db, project_id: str):
        self.db, self.project_id = db, project_id

    def _row(self, campaign_id: str):
        return sa.and_(campaigns.c.project_id == self.project_id, campaigns.c.id == _id(campaign_id))

    def _of(self, table: sa.Table, campaign_id: str):
        return sa.and_(table.c.project_id == self.project_id, table.c.campaign_id == _id(campaign_id))

    # ---- reading ----
    def _one(self, column, campaign_id: str, kind: str, cls):
        where = self._row(campaign_id)
        with self.db.tx() as c:
            doc = c.scalar(sa.select(column).where(where))
        return None if doc is None else _read(kind, cls, doc)

    def load_campaign(self, campaign_id: str) -> Optional[Campaign]:
        return self._one(campaigns.c.doc, campaign_id, "campaign", Campaign)

    def load_state(self, campaign_id: str) -> Optional[WorldState]:
        return self._one(campaigns.c.state, campaign_id, "state", WorldState)

    def list_campaigns(self) -> List[Campaign]:
        with self.db.tx() as c:
            rows = c.execute(sa.select(campaigns.c.id, campaigns.c.doc)
                             .where(campaigns.c.project_id == self.project_id)
                             .order_by(campaigns.c.updated_at.desc(), campaigns.c.id)).all()
        out = []
        for campaign_id, doc in rows:
            try:
                out.append(_read("campaign", Campaign, doc))
            except (CampaignError, ValidationError):
                log.warning("unreadable campaign %s", campaign_id)
        return out

    def read_events(self, campaign_id: str, upto_revision: Optional[int] = None) -> List[Event]:
        q = sa.select(events.c.doc).where(self._of(events, campaign_id)).order_by(events.c.seq)
        if upto_revision is not None:
            q = q.where(events.c.revision <= upto_revision)
        with self.db.tx() as c:
            return [_read("event", Event, d) for d in c.scalars(q)]

    def read_timeline(self, campaign_id: str) -> List[Event]:
        return timeline(self.read_events(campaign_id))

    # ---- writing ----
    def _insert(self, c: sa.Connection, campaign: Campaign, state: WorldState) -> None:
        made = c.scalar(insert(campaigns).on_conflict_do_nothing().returning(campaigns.c.id).values(
            project_id=self.project_id, id=_id(campaign.id), revision=state.state_revision,
            updated_at=campaign.updated_at, doc=campaign.model_dump_json(), state=state.model_dump_json()))
        if made is None:
            raise CampaignError(f"campaign {campaign.id} already exists")

    def _lock(self, c: sa.Connection, campaign_id: str):
        """The campaign's row, held until the transaction ends."""
        row = c.execute(sa.select(campaigns.c.revision, campaigns.c.doc, campaigns.c.state)
                        .where(self._row(campaign_id)).with_for_update()).first()
        if row is None:
            raise CampaignError(f"no campaign {campaign_id}")
        return row

    def create(self, campaign: Campaign, state: WorldState, events: Optional[List[Event]] = None) -> WorldState:
        campaign = campaign.model_copy(update={"state_revision": 0})
        state = state.model_copy(update={"campaign_id": campaign.id, "state_revision": 0})
        first = events if events is not None else [
            Event(type="campaign_created", source="system",
                  payload={"world_id": campaign.world_id, "scenario_id": campaign.scenario_id,
                           "player_id": campaign.player_id})]
        with self.db.tx() as c:
            self._insert(c, campaign, state)
            return self._commit(c, campaign.id, first, state, 0)

    def commit(self, campaign_id: str, events: List[Event], state: WorldState, expected_revision: int,
               place: Optional[Dict[str, str]] = None) -> WorldState:
        with self.db.tx() as c:
            return self._commit(c, campaign_id, events, state, expected_revision, place)

    def _commit(self, c: sa.Connection, campaign_id: str, new: List[Event], state: WorldState,
                expected_revision: int, place: Optional[Dict[str, str]] = None) -> WorldState:
        row = self._lock(c, campaign_id)
        mine, revision = self._of(events, campaign_id), expected_revision + 1
        if row.revision != expected_revision:
            # Ours already, if the connection dropped after the database committed it.
            ids = [e.id for e in new]
            if ids and row.revision == revision and ids == list(c.scalars(
                    sa.select(events.c.id).where(mine, events.c.revision == revision).order_by(events.c.seq))):
                return _read("state", WorldState, row.state)
            raise RevisionClash(f"campaign is at revision {row.revision}, not {expected_revision}")
        seq = c.scalar(sa.select(sa.func.coalesce(sa.func.max(events.c.seq), 0)).where(mine))
        stamped = [ev.model_copy(update={"campaign_id": campaign_id, "seq": seq + n, "revision": revision,
                                         "world_time": ev.world_time or calendar.when(state)})
                   for n, ev in enumerate(new, 1)]
        self._put_events(c, campaign_id, stamped)
        state = state.model_copy(update={"campaign_id": campaign_id, "state_revision": revision, "updated_at": _now()})
        camp = _read("campaign", Campaign, row.doc).model_copy(
            update={**(place or {}), "state_revision": revision, "updated_at": state.updated_at})
        c.execute(sa.update(campaigns).where(self._row(campaign_id)).values(
            revision=revision, updated_at=camp.updated_at, doc=camp.model_dump_json(), state=state.model_dump_json()))
        self._checkpoint(c, campaign_id, state)
        return state

    def _put_events(self, c: sa.Connection, campaign_id: str, items: List[Event]) -> None:
        if items:
            c.execute(sa.insert(events), [dict(project_id=self.project_id, campaign_id=campaign_id, seq=e.seq,
                                               revision=e.revision, id=e.id, doc=e.model_dump_json()) for e in items])

    def save_campaign(self, campaign: Campaign) -> None:
        with self.db.tx() as c:
            row = self._lock(c, campaign.id)
            campaign = campaign.model_copy(update={"state_revision": row.revision, "updated_at": _now()})
            c.execute(sa.update(campaigns).where(self._row(campaign.id)).values(
                updated_at=campaign.updated_at, doc=campaign.model_dump_json()))

    def delete(self, campaign_id: str) -> bool:
        where = self._row(campaign_id)
        with self.db.tx() as c:
            return c.scalar(sa.delete(campaigns).where(where).returning(campaigns.c.id)) is not None

    # ---- recall (WHIMSY_PARITY_PLAN.md D-5): rows go with the campaign (on delete cascade) ----
    def _recall(self, campaign_id: str, kind: str):
        return (recall.c.project_id == self.project_id) & (recall.c.campaign_id == campaign_id) & (recall.c.kind == kind)

    def recall_rows(self, campaign_id: str, kind: str) -> List[dict]:
        with self.db.tx() as c:
            return [{"key": r.key, "vector": bytes(r.vector), "meta": r.meta} for r in c.execute(
                sa.select(recall.c.key, recall.c.vector, recall.c.meta).where(self._recall(campaign_id, kind))
                .order_by(recall.c.key))]

    def recall_add(self, campaign_id: str, kind: str, rows: List[dict]) -> None:
        if not rows:
            return
        with self.db.tx() as c:
            stmt = insert(recall).values([dict(project_id=self.project_id, campaign_id=campaign_id, kind=kind,
                                               key=r["key"], vector=r["vector"], meta=json.dumps(r["meta"]))
                                          for r in rows])
            c.execute(stmt.on_conflict_do_update(index_elements=["project_id", "campaign_id", "kind", "key"],
                                                 set_={"vector": stmt.excluded.vector, "meta": stmt.excluded.meta}))

    def recall_drop(self, campaign_id: str, kind: str, keys: List[str]) -> None:
        if keys:
            with self.db.tx() as c:
                c.execute(sa.delete(recall).where(self._recall(campaign_id, kind) & recall.c.key.in_(list(keys))))

    # ---- drafts (#34): one row per campaign, the key, so two at once can't both be saved ----
    def save_draft(self, draft: Draft) -> Draft:
        _id(draft.id)
        doc = draft.model_dump_json()
        with self.db.tx() as c:
            self._lock(c, draft.campaign_id)
            stmt = (insert(drafts).values(project_id=self.project_id, campaign_id=draft.campaign_id, id=draft.id, doc=doc)
                    .on_conflict_do_update(index_elements=["project_id", "campaign_id"], set_={"doc": doc},
                                           where=drafts.c.id == draft.id)
                    .returning(drafts.c.id))
            if c.scalar(stmt) is None:
                raise Refused(DRAFT_OPEN)
        return draft

    def _draft_row(self, campaign_id: str, draft_id: str):
        return sa.and_(self._of(drafts, campaign_id), drafts.c.id == _id(draft_id))

    def load_draft(self, campaign_id: str, draft_id: str) -> Optional[Draft]:
        with self.db.tx() as c:
            doc = c.scalar(sa.select(drafts.c.doc).where(self._draft_row(campaign_id, draft_id)))
        return None if doc is None else _read("draft", Draft, doc)

    def list_drafts(self, campaign_id: str) -> List[Draft]:
        with self.db.tx() as c:
            docs = list(c.scalars(sa.select(drafts.c.doc).where(self._of(drafts, campaign_id))))
        return sorted((_read("draft", Draft, d) for d in docs), key=lambda d: d.created_at)

    def delete_draft(self, campaign_id: str, draft_id: str) -> bool:
        with self.db.tx() as c:
            return c.scalar(sa.delete(drafts).where(self._draft_row(campaign_id, draft_id))
                            .returning(drafts.c.id)) is not None

    # ---- members (S-10): one row per account, gone with the campaign (on delete cascade) ----
    def members(self, campaign_id: str) -> List[CampaignMember]:
        with self.db.tx() as c:
            if c.scalar(sa.select(campaigns.c.id).where(self._row(campaign_id))) is None:
                raise CampaignError(f"no campaign {campaign_id}")
            docs = list(c.scalars(sa.select(campaign_members.c.doc).where(self._of(campaign_members, campaign_id))
                                  .order_by(campaign_members.c.account_id)))
        return [CampaignMember.model_validate(d) for d in docs]

    def save_member(self, member: CampaignMember) -> CampaignMember:
        doc = member.model_dump_json()
        values = dict(role=member.role, player_id=member.player_id, removed_at=member.removed_at, doc=doc)
        with self.db.tx() as c:
            self._lock(c, member.campaign_id)
            c.execute(insert(campaign_members).values(project_id=self.project_id, campaign_id=member.campaign_id,
                                                      account_id=member.account_id, **values)
                      .on_conflict_do_update(index_elements=["project_id", "campaign_id", "account_id"], set_=values))
        return member

    # ---- checkpoints, rollback and branching ----
    def _checkpoint(self, c: sa.Connection, campaign_id: str, state: WorldState) -> None:
        doc, mine = state.model_dump_json(), self._of(checkpoints, campaign_id)
        c.execute(insert(checkpoints)
                  .values(project_id=self.project_id, campaign_id=campaign_id, revision=state.state_revision, state=doc)
                  .on_conflict_do_update(index_elements=["project_id", "campaign_id", "revision"], set_={"state": doc}))
        keep = sa.select(checkpoints.c.revision).where(mine).order_by(checkpoints.c.revision.desc()).limit(KEEP_CHECKPOINTS)
        c.execute(sa.delete(checkpoints).where(mine, checkpoints.c.pinned.is_(False), checkpoints.c.revision.not_in(keep)))

    def checkpoint(self, campaign_id: str, label: str = "") -> int:
        with self.db.tx() as c:
            state = _read("state", WorldState, self._lock(c, campaign_id).state)
            self._checkpoint(c, campaign_id, state)
            label = " ".join((label or "").replace("\0", "").split())[:80] or f"revision {state.state_revision}"
            c.execute(sa.update(checkpoints).where(self._of(checkpoints, campaign_id),
                                                   checkpoints.c.revision == state.state_revision)
                      .values(pinned=True, label=label))
            return state.state_revision

    def checkpoints(self, campaign_id: str) -> List[int]:
        with self.db.tx() as c:
            return list(c.scalars(sa.select(checkpoints.c.revision).where(self._of(checkpoints, campaign_id))
                                  .order_by(checkpoints.c.revision)))

    def checkpoint_list(self, campaign_id: str) -> List[dict]:
        with self.db.tx() as c:
            rows = c.execute(sa.select(checkpoints.c.revision, checkpoints.c.label, checkpoints.c.pinned)
                             .where(self._of(checkpoints, campaign_id)).order_by(checkpoints.c.revision.desc())).all()
        gone = undone(self.read_events(campaign_id))
        return [{"revision": r.revision, "label": r.label, "pinned": r.pinned, "undone": r.revision in gone} for r in rows]

    def load_checkpoint(self, campaign_id: str, revision: int) -> Optional[WorldState]:
        where = sa.and_(self._of(checkpoints, campaign_id), checkpoints.c.revision == int(revision))
        with self.db.tx() as c:
            doc = c.scalar(sa.select(checkpoints.c.state).where(where))
        return None if doc is None else _read("state", WorldState, doc)

    def _joined(self, c: sa.Connection) -> "PgCampaignStore":
        return PgCampaignStore(Db(self.db.engine, c), self.project_id)

    def rollback(self, campaign_id: str, to_revision: int, expected_revision: int) -> WorldState:
        with self.db.tx() as c:
            current, me, to_revision = self._lock(c, campaign_id), self._joined(c), int(to_revision)
            if not 1 <= to_revision < current.revision:
                raise CampaignError(f"revision {to_revision} isn't before the current one")
            if to_revision in undone(me.read_events(campaign_id)):
                raise CampaignError(f"revision {to_revision} was itself undone")
            old = me.load_checkpoint(campaign_id, to_revision)
            if old is None:
                raise CampaignError(f"no checkpoint kept for revision {to_revision}")
            ev = Event(type="rolled_back", source="player",
                       payload={"to_revision": to_revision, "from_revision": current.revision})
            return self._commit(c, campaign_id, [ev], old, expected_revision)

    def branch(self, campaign_id: str, to_revision: int, new: Campaign) -> WorldState:
        with self.db.tx() as c:
            current, me, to_revision = self._lock(c, campaign_id), self._joined(c), int(to_revision)
            state = me.load_checkpoint(campaign_id, to_revision)
            if state is None:
                raise CampaignError(f"no checkpoint kept for revision {to_revision}")
            if to_revision > current.revision:
                raise CampaignError("that revision is in the future")
            past = me.read_events(campaign_id)
            if to_revision in undone(past):
                raise CampaignError(f"revision {to_revision} was undone")
            new = new.model_copy(update={"state_revision": state.state_revision,
                                         "branched_from": {"campaign_id": campaign_id, "revision": to_revision}})
            state = state.model_copy(update={"campaign_id": new.id})
            self._insert(c, new, state)
            self._put_events(c, new.id, [e.model_copy(update={"campaign_id": new.id})
                                         for e in past if e.revision <= to_revision])
            self._checkpoint(c, new.id, state)
            ev = Event(type="branched", source="player",
                       payload={"from_campaign": campaign_id, "from_revision": to_revision})
            return self._commit(c, new.id, [ev], state, state.state_revision)

    def restore(self, copy: CampaignCopy) -> None:
        camp, state = copy.campaign, copy.state
        with self.db.tx() as c:
            self._insert(c, camp.model_copy(update={"state_revision": state.state_revision}), state)
            self._put_events(c, camp.id, copy.events)
            for rev, st in copy.checkpoints.items():
                c.execute(sa.insert(checkpoints).values(
                    project_id=self.project_id, campaign_id=camp.id, revision=int(rev), state=st.model_dump_json(),
                    pinned=rev in copy.pins, label=copy.pins.get(rev, "").replace("\0", "")))


def open_pg_tenant(db: Db, project_id: str, user_id: str = "") -> Tenant:
    _id(project_id)
    from chat.pg import PgChatStore                 # chat.pg builds on this module
    return Tenant(project_id=project_id, catalog=PgCatalog(db, project_id),
                  campaigns=PgCampaignStore(db, project_id), user_id=user_id,
                  chats=PgChatStore(db, project_id))
