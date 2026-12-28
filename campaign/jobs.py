"""Background memory folds that step aside for turns. Ported from Whimsy's main.py
(_campaign_memory_job, _YieldingKobold, _yield_memory_jobs).

KoboldCPP runs one generation at a time. A fold (summary passes of up to 400 tokens, then a
call per member) right after a turn made the next turn wait behind it: in Whimsy, the next
reply's first token came at 52 s instead of 2–3 s. So a turn about to generate cancels the
running fold. The fold is idempotent and runs again after a later turn. A fold that has
already stepped aside MAX_YIELDS times in a row is left to finish, or a fast player would
keep the summary from ever landing.

One `MemoryJobs` per process. Port phase 5 shares it with the API, and chats run their memory jobs in
it too (`run`, WHIMSY_CHAT_PLAN.md S-8), so any turn makes any job step aside; Rhapsode's chat memory
jobs in main.py have the same machinery of their own.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any, Awaitable, Callable, Dict, Optional, Set

from campaign import cast as cast_mod
from campaign import memory, recall, story, timeline
from campaign.auth_context import detached
from campaign.models import Event
from campaign.ports import Model, RevisionClash, Tenant

MAX_YIELDS = 2


class Yielded(BaseException):
    """A fold stopped to let a turn through. A BaseException, like asyncio.CancelledError:
    the fold's steps are best-effort and catch `Exception` around every model call, which
    would swallow it and let the fold carry on (measured in Whimsy: 71 s spent on a summary
    a reply was waiting behind)."""


class YieldingModel:
    """The fold's view of the model: every call carries this job's genkey, so a turn can
    abort it, and a cancelled call never returns its partial text: it raises."""

    def __init__(self, base: Model, key: str):
        self.base, self.key, self.cancelled = base, key, False

    def _check(self, result):
        if self.cancelled:
            raise Yielded()
        return result

    async def generate_answer(self, prompt, params):
        self._check(None)                    # cancelled before this call: don't start it
        return self._check(await self.base.generate_answer(prompt, {**params, "genkey": self.key}))

    async def generate_answer_full(self, prompt, params):
        self._check(None)
        return self._check(await self.base.generate_answer_full(prompt, {**params, "genkey": self.key}))

    def __getattr__(self, name):
        return getattr(self.base, name)


class MemoryJobs:
    def __init__(self, abort_delays=(0.5, 2.0)):
        self.locks: Dict[str, asyncio.Lock] = {}
        self.running: Dict[str, YieldingModel] = {}
        self.yields: Dict[str, int] = {}
        self.tasks: Set[asyncio.Task] = set()
        self.abort_delays = abort_delays

    async def step_aside(self) -> None:
        """A turn is about to generate: stop folds that would delay it."""
        for key, k in list(self.running.items()):
            if k.cancelled or self.yields.get(key, 0) >= MAX_YIELDS:
                continue
            k.cancelled = True
            self.yields[key] = self.yields.get(key, 0) + 1
            await self._abort(k)
            # A call sent just before the abort may not have reached the backend yet, and an
            # abort for a key it doesn't know does nothing: send it again shortly.
            self._track(asyncio.create_task(self._abort_later(k)))

    def lock(self, tenant: Tenant, campaign_id: str) -> asyncio.Lock:
        """The campaign's job lock: held, no fold or record starts (a summary restore, a rebuild)."""
        return self.locks.setdefault(f"{tenant.project_id}:{campaign_id}", asyncio.Lock())

    async def stop(self, tenant: Tenant, campaign_id: str) -> None:
        """Stop the fold running for this campaign, however often it has yielded: what it is folding
        was just undone (a rollback, Whimsy #86). It stores nothing, and runs again after a later turn."""
        await self.stop_key(f"{tenant.project_id}:{campaign_id}")

    async def stop_key(self, key: str) -> None:
        """Stop the job running under `key`, however often it has yielded."""
        k = self.running.get(key)
        if k is None or k.cancelled:
            return
        k.cancelled = True
        await self._abort(k)
        self._track(asyncio.create_task(self._abort_later(k)))

    @staticmethod
    async def record_scenes(store, campaign_id: str, model, state, events, player, context_tokens: int) -> Optional[Event]:
        """Records for up to SCENES_PER_JOB finished scenes, as one revision with a scene_recorded
        event. A scene the timeline lost meanwhile (a rollback) is not stored."""
        recs = []
        for fs in memory.finished_scenes(state, events)[:memory.SCENES_PER_JOB]:
            rec = await memory.scene_record(model, fs, state, player, context_tokens)
            if rec is not None:
                recs.append(rec)
        if not recs:
            return None
        for _ in range(2):                           # a turn may land between read and commit
            fresh = store.load_state(campaign_id)
            if fresh is None:
                return None
            ids, done = {e.id for e in store.read_timeline(campaign_id)}, {r.event_id for r in fresh.scene_records}
            new = [r for r in recs if r.event_id in ids and r.event_id not in done]
            if not new:
                return None
            fresh.scene_records = fresh.scene_records + new
            ev = Event(type="scene_recorded", source="model", participants=sorted({m for r in new for m in r.present}),
                       payload={"scenes": [{"scene": r.scene, "from_seq": r.from_seq, "through_seq": r.through_seq,
                                            "text": r.text} for r in new]})
            try:
                store.commit(campaign_id, [ev], fresh, fresh.state_revision)
                return ev
            except RevisionClash:
                continue
        return None

    @staticmethod
    async def catch_up_core(store, campaign_id: str, model, events, player, context_tokens: int) -> Optional[Event]:
        """The core AI's "since you last spoke" (Whimsy #101), when they last spoke before what the
        summary covers. Its own revision; not stored if they spoke or the core AI changed meanwhile."""
        state = store.load_state(campaign_id)
        core = cast_mod.core_ai(state) if state else None
        due = memory.catch_up_due(state, events, core) if core else None
        if due is None:
            return None
        since, seen = due
        got = await memory.catch_up(model, state, core, since, seen, player, context_tokens)
        if got is None:
            return None
        for _ in range(2):                           # a turn may land between read and commit
            fresh = store.load_state(campaign_id)
            still = cast_mod.core_ai(fresh) if fresh else None
            if (still is None or still.id != core.id
                    or memory.last_spoke(store.read_timeline(campaign_id), fresh, still) != since):
                return None
            fresh.catch_up = {**fresh.catch_up, core.id: got}
            ev = Event(type="caught_up", source="model", participants=[core.id],
                       payload={"member_id": core.id, "from_seq": got.from_seq, "through_seq": got.through_seq,
                                "text": got.text})
            try:
                store.commit(campaign_id, [ev], fresh, fresh.state_revision)
                return ev
            except RevisionClash:
                continue
        return None

    @staticmethod
    async def fill_relations(store, campaign_id: str, model, player) -> Optional[Event]:
        """How cast members stand with the player, worked out from their memories when those changed
        (Whimsy #151): onto the tie when the engine owns it, as a suggestion when the player wrote it.
        A few members a job, as their own revision."""
        state = store.load_state(campaign_id)
        if state is None:
            return None
        got = []
        for mid in memory.relations_due(state):
            r = await memory.relation_from_memories(model, state, mid, player)
            if r is not None:
                got.append((mid, *r))
        if not got:
            return None
        for _ in range(2):                           # a turn may land between read and commit
            fresh = store.load_state(campaign_id)
            if fresh is None:
                return None
            done = [(mid, rel) for mid, rel, basis in got if memory.apply_relation(fresh, mid, rel, basis)]
            if not done:
                return None
            ev = Event(type="relation_updated", source="model", participants=[m for m, _ in done],
                       payload={"relations": {m: rel for m, rel in done}})
            try:
                store.commit(campaign_id, [ev], fresh, fresh.state_revision)
                return ev
            except RevisionClash:
                continue
        return None

    async def _abort(self, k: YieldingModel) -> None:
        abort = getattr(k.base, "abort", None)
        if abort is not None:
            try:
                await abort(k.key)
            except Exception:  # noqa: BLE001 — the fold still stops at its next call
                pass

    async def _abort_later(self, k: YieldingModel) -> None:
        for d in self.abort_delays:
            await asyncio.sleep(d)
            await self._abort(k)

    def _track(self, task: asyncio.Task) -> asyncio.Task:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def run(self, key: str, model: Model, work: Callable[[YieldingModel], Awaitable[Any]], label: str = "",
                  yielded: Any = None) -> Any:
        """Another kind of memory job (a chat's, WHIMSY_CHAT_PLAN.md S-8) under the same rules as the
        campaign fold: one per `key` at a time, its model calls carrying a genkey a turn can abort
        (`step_aside`), stopping without storing anything when it does. `work` gets the yielding model and
        does its own fresh-read writes. `yielded` is what it returns when it stepped aside; a failure is logged
        and it returns None."""
        async with self.locks.setdefault(key, asyncio.Lock()):
            k = YieldingModel(model, f"mem-{uuid.uuid4().hex[:12]}")
            self.running[key] = k
            try:
                out = await work(k)
                self.yields.pop(key, None)
                return out
            except Yielded:
                print(f"[memory] job for {label or key} yielded to a turn", flush=True)
                return yielded
            except Exception as exc:  # noqa: BLE001 — best-effort: the turns stay verbatim
                print(f"[memory] job for {label or key} failed: {exc!r}", flush=True)
                return None
            finally:
                if self.running.get(key) is k:
                    del self.running[key]

    def spawn_run(self, key: str, model: Model, work: Callable[[YieldingModel], Awaitable[Any]],
                  label: str = "") -> asyncio.Task:
        return self._track(asyncio.create_task(detached(self.run(key, model, work, label))))

    def spawn(self, tenant: Tenant, model: Model, campaign_id: str, context_tokens: int) -> asyncio.Task:
        return self._track(asyncio.create_task(detached(self.fold(tenant, model, campaign_id, context_tokens))))

    async def fold(self, tenant: Tenant, model: Model, campaign_id: str, context_tokens: int) -> Optional[Event]:
        """Record finished scenes (a few a job, Whimsy #99), then fold older turns into the summary
        and members' notes, if enough are due. Each writes onto a fresh read as its own revision;
        the fold only if nobody folded meanwhile. Returns the memory_folded event, or None."""
        key = f"{tenant.project_id}:{campaign_id}"
        async with self.lock(tenant, campaign_id):
            k = YieldingModel(model, f"campaign-mem-{uuid.uuid4().hex[:12]}")
            self.running[key] = k
            try:
                store = tenant.campaigns
                camp = store.load_campaign(campaign_id)
                state = store.load_state(campaign_id)
                player = tenant.catalog.players.get(camp.player_id) if camp else None
                if state is None or player is None:
                    return None
                events = store.read_timeline(campaign_id)
                # Recall covers what the summary covers: catch up first (older campaigns, branches,
                # a rollback), and again after a fold or scene records move it on.
                await asyncio.to_thread(recall.sync, store, campaign_id, state, events, player.name or "the player")
                if await self.record_scenes(store, campaign_id, k, state, events, player, context_tokens):
                    await asyncio.to_thread(recall.sync, store, campaign_id, store.load_state(campaign_id) or state,
                                            store.read_timeline(campaign_id), player.name or "the player")
                await self.catch_up_core(store, campaign_id, k, events, player, context_tokens)
                await self.fill_relations(store, campaign_id, k, player)
                await timeline.work(tenant, k, campaign_id)
                await story.work(tenant, k, campaign_id)     # before the fold, which can take a minute
                state = store.load_state(campaign_id) or state
                if not memory.needs_fold(state, events):
                    return None
                fold = await memory.compute(k, state, events, player, context_tokens)
                if fold is None:
                    return None
                for _ in range(2):                   # a turn may land between read and commit
                    fresh = store.load_state(campaign_id)
                    if fresh is None or not memory.apply_fold(fresh, fold, store.read_timeline(campaign_id)):
                        return None
                    ev = Event(type="memory_folded", source="model", participants=list(fold.notes),
                               payload={"from_seq": fold.start + 1, "through_seq": fold.through,
                                        "members": {mid: [n.text for n in ns] for mid, ns in fold.notes.items()}})
                    try:
                        after = store.commit(campaign_id, [ev], fresh, fresh.state_revision)
                        self.yields.pop(key, None)
                        await asyncio.to_thread(recall.sync, store, campaign_id, after,
                                                store.read_timeline(campaign_id), player.name or "the player")
                        return ev
                    except RevisionClash:
                        continue
                return None
            except Yielded:
                return None
            except Exception as exc:  # noqa: BLE001 — best-effort: the turns stay verbatim
                print(f"[campaign memory] {campaign_id}: {exc}", flush=True)
                return None
            finally:
                if self.running.get(key) is k:
                    del self.running[key]
