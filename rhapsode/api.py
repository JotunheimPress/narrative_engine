"""FastAPI router for the narrative engine (§11), session-scoped.

Arcs live and die with a `StorySession`, the same decision as relationships:
one adventure, one set of arcs, seeded fresh next time. That is why every route
is nested under a session, and why deleting a session deletes its arcs.

The engine still imports nothing from the app. Everything this router needs —
loading a session, saving it, the current KoboldCPP URL — arrives as callables
in `EngineDeps`, so `rhapsode/` remains usable by a caller that has never heard
of a StorySession.
"""

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from fastapi import APIRouter, Body, HTTPException

from . import worldgen
from .adapters import (
    ScenarioIncomplete,
    catalog_from_scenario,
    dossier_from_character,
    find_quest_giver,
    missing_dossier_fields,
    npc_id_for,
    player_name,
    quest_givers,
    world_is_expressive,
)
from .arc import ArcError, create_arc, ensure_beat, record_outcome, replan, terminate
from .beats import ARC_LENGTH, beat
from .llm import KoboldLLM, LLMError
from .models import Arc, ArcStatus, Quest, QuestOutcome, WorldCatalog
from .store import Store


@dataclass
class EngineDeps:
    """What the router needs from whatever app is hosting it."""

    load_session: Callable[[str], Awaitable[Any]]
    save_session: Callable[[Any], Awaitable[None]]
    kobold_url: Callable[[], str]
    store: Store
    # Called once when a quest's outcome is recorded, with (session, arc, quest,
    # ledger_entry), before the session is saved. The app uses it to tell the story
    # what happened (its quest log, the questgiver's memory); the engine stays
    # ignorant of what a session holds.
    on_outcome: Optional[Callable[[Any, Arc, Quest, Any], Awaitable[None]]] = None


class _LLMHolder:
    """One client, rebuilt only when the configured URL changes under it."""

    def __init__(self, url_of: Callable[[], str]):
        self._url_of = url_of
        self._client: Optional[KoboldLLM] = None

    def get(self) -> KoboldLLM:
        url = self._url_of()
        if self._client is None or self._client.base_url != url.rstrip("/"):
            self._client = KoboldLLM(url)
        return self._client

    async def aclose(self) -> None:
        if self._client:
            await self._client.aclose()


# ---------------------------------------------------------------------------
# Presentation — the SPA should not need the catalog to render a quest
# ---------------------------------------------------------------------------
def present_quest(quest: Quest, catalog: WorldCatalog, outcome: str = "") -> dict:
    return {
        "quest_id": quest.quest_id,
        "beat": quest.beat,
        "beat_name": beat(quest.beat).name,
        "title": quest.title,
        "hook": quest.hook,
        "completion": quest.completion,
        "failure": quest.failure,
        "generated_by": quest.generated_by,
        "min_completions": quest.min_completions,
        "outcome": outcome,
        "objectives": [
            {
                "verb": o.verb.value,
                "target": o.target,
                "target_name": catalog.name_of(o.target),
                "count": o.count,
                "location": o.location,
                "location_name": catalog.name_of(o.location),
            }
            for o in quest.objectives
        ],
    }


def present_arc(arc: Arc, catalog: WorldCatalog, name: str = "") -> dict:
    outcomes = {e.quest_id: e.outcome.value for e in arc.ledger}
    return {
        "arc_id": arc.arc_id,
        "npc_id": arc.npc_id,
        "character_id": arc.character_id,
        "name": name or catalog.name_of(arc.npc_id),
        "status": arc.status.value,
        "current_beat": arc.current_beat,
        "beat_name": beat(arc.current_beat).name,
        "arc_length": ARC_LENGTH,
        "skeleton": [{"beat": s.beat, "name": s.name, "intent": s.intent}
                     for s in arc.skeleton],
        "quests": {
            index: [present_quest(q, catalog, outcomes.get(q.quest_id, ""))
                    for q in quests]
            for index, quests in sorted(arc.quests.items(), key=lambda kv: int(kv[0]))
        },
        "ledger": [{"beat": e.beat, "quest_id": e.quest_id,
                    "outcome": e.outcome.value, "summary": e.summary}
                   for e in arc.ledger],
        "flags": arc.flags,
        "updated_at": arc.updated_at,
    }


def build_router(deps: EngineDeps) -> APIRouter:
    router = APIRouter(prefix="/api/sessions/{session_id}", tags=["narrative engine"])
    llm_holder = _LLMHolder(deps.kobold_url)
    router.llm_holder = llm_holder  # so the host app can close it on shutdown

    # -- helpers ----------------------------------------------------------
    async def _session_and_scenario(session_id: str):
        session = await deps.load_session(session_id)
        if not session.scenario:
            raise HTTPException(400, "This session has no scenario, so it has no world.")
        return session, session.scenario

    def _load_arc(session_id: str, arc_id: str) -> Arc:
        arc = deps.store.load_arc(arc_id)
        if arc is None:
            raise HTTPException(404, f"Arc '{arc_id}' not found")
        if arc.session_id != session_id:
            # Arcs are session-scoped; one session must not reach into another's.
            raise HTTPException(404, f"Arc '{arc_id}' does not belong to this session")
        return arc

    def _dossier_for(scenario: Any, arc: Arc, session: Any = None):
        character = find_quest_giver(scenario, arc.character_id or "")
        if character is None:
            raise HTTPException(
                409, "The character this arc belongs to is no longer a quest giver "
                     "in this scenario.")
        try:
            return dossier_from_character(
                character, scenario,
                user=player_name(session) if session is not None else "the player")
        except ScenarioIncomplete as e:
            raise HTTPException(400, str(e)) from e

    # -- world ------------------------------------------------------------
    @router.get("/world")
    async def get_world(session_id: str):
        """What the engine can see, and what it is missing."""
        _, scenario = await _session_and_scenario(session_id)
        catalog = catalog_from_scenario(scenario)
        return {
            "catalog_id": catalog.catalog_id,
            "locations": [l.model_dump() for l in catalog.locations],
            "items": [i.model_dump() for i in catalog.items],
            "creatures": [c.model_dump() for c in catalog.creatures],
            "factions": [f.model_dump() for f in catalog.factions],
            "npcs": [n.model_dump() for n in catalog.npcs],
            "gaps": world_is_expressive(catalog),
            "authored": bool(scenario.world.locations),
        }

    @router.post("/world/generate")
    async def generate_world(session_id: str, body: dict = Body(default={})):
        """Invent the world's furniture and save it onto the session's scenario.

        Authoring help, not a runtime path — it runs once and the result is
        editable afterwards. Refuses to silently overwrite hand-authored
        entities unless asked.
        """
        session, scenario = await _session_and_scenario(session_id)
        if scenario.world.locations and not body.get("overwrite"):
            raise HTTPException(
                409, "This world already has locations. Pass overwrite: true to "
                     "replace them.")
        try:
            entities = await worldgen.generate_world(
                llm_holder.get(), scenario.world,
                [c.name for c in scenario.characters],
                seed=body.get("seed"),
            )
        except LLMError as e:
            raise HTTPException(502, f"World generation failed: {e}") from e

        scenario.world.locations = entities.locations
        scenario.world.factions = entities.factions
        scenario.world.creatures = entities.creatures
        scenario.world.items = entities.items
        await deps.save_session(session)
        deps.store.record_generations(entities.generations)

        catalog = catalog_from_scenario(scenario)
        return {"ok": True, "warnings": entities.warnings,
                "gaps": world_is_expressive(catalog),
                "counts": {"locations": len(entities.locations),
                           "factions": len(entities.factions),
                           "creatures": len(entities.creatures),
                           "items": len(entities.items)}}

    # -- quest givers ------------------------------------------------------
    @router.get("/quest-givers")
    async def list_quest_givers(session_id: str):
        session, scenario = await _session_and_scenario(session_id)
        arcs = {a["npc_id"]: a for a in deps.store.list_arcs(session_id=session_id)}
        return [
            {
                "character_id": c.id,
                "npc_id": npc_id_for(c),
                "name": c.name,
                "ready": not missing_dossier_fields(c),
                "missing": missing_dossier_fields(c),
                "arc_id": arcs.get(npc_id_for(c), {}).get("arc_id"),
                "arc_status": arcs.get(npc_id_for(c), {}).get("status"),
            }
            for c in quest_givers(scenario)
        ]

    # -- arcs --------------------------------------------------------------
    @router.get("/arcs")
    async def list_arcs(session_id: str):
        await deps.load_session(session_id)
        return deps.store.list_arcs(session_id=session_id)

    @router.post("/arcs")
    async def create(session_id: str, body: dict = Body(...)):
        session, scenario = await _session_and_scenario(session_id)
        character = find_quest_giver(scenario, body.get("character_id", ""))
        if character is None:
            raise HTTPException(
                404, "No such quest giver in this scenario. Mark the character as a "
                     "quest giver first.")

        existing = deps.store.list_arcs(session_id=session_id,
                                        npc_id=npc_id_for(character))
        if existing and not body.get("replace"):
            raise HTTPException(
                409, f"{character.name} already has an arc in this session. "
                     f"Pass replace: true to start over.")
        for old in existing:
            deps.store.delete_arc(old["arc_id"])

        try:
            dossier = dossier_from_character(character, scenario,
                                             user=player_name(session))
        except ScenarioIncomplete as e:
            raise HTTPException(400, str(e)) from e

        catalog = catalog_from_scenario(scenario)
        deps.store.save_catalog(catalog)
        try:
            arc, plan = await create_arc(
                llm_holder.get(), dossier, catalog, session_id=session_id,
                seed=body.get("seed") or 0, player_name=player_name(session),
            )
        except LLMError as e:
            raise HTTPException(502, f"Planning failed: {e}") from e

        deps.store.save_arc(arc)
        deps.store.record_generations(plan.generations, arc.arc_id, 0)
        return present_arc(arc, catalog, character.name) | {"warnings": plan.warnings}

    @router.get("/arcs/{arc_id}")
    async def get_arc(session_id: str, arc_id: str):
        _, scenario = await _session_and_scenario(session_id)
        arc = _load_arc(session_id, arc_id)
        return present_arc(arc, catalog_from_scenario(scenario))

    @router.get("/arcs/{arc_id}/next")
    async def next_quest(session_id: str, arc_id: str):
        """Expand and cache the current beat. Idempotent (§11).

        A client restart must hand the player the same text, so a beat that is
        already expanded is returned from the store untouched.
        """
        session, scenario = await _session_and_scenario(session_id)
        arc = _load_arc(session_id, arc_id)
        dossier = _dossier_for(scenario, arc, session)
        catalog = catalog_from_scenario(scenario)
        relationship = session.relationships.get(arc.character_id or "")

        try:
            quests, result = await ensure_beat(
                llm_holder.get(), arc, dossier, catalog, relationship=relationship,
                player_name=player_name(session))
        except ArcError as e:
            raise HTTPException(409, str(e)) from e
        except LLMError as e:
            raise HTTPException(502, f"Expansion failed: {e}") from e

        if result is not None:
            deps.store.save_arc(arc)
            deps.store.record_generations(result.generations, arc.arc_id,
                                          arc.current_beat)
        return {
            "beat": arc.current_beat,
            "beat_name": beat(arc.current_beat).name,
            "cached": result is None,
            "fell_back": bool(result and result.fell_back),
            "warnings": list(result.warnings) if result else [],
            "quests": [present_quest(q, catalog) for q in quests],
        }

    @router.post("/arcs/{arc_id}/events")
    async def record_event(session_id: str, arc_id: str, body: dict = Body(...)):
        """Record a quest outcome and advance the beat.

        This is where an arc moves the session's relationship: the quest's
        `rel.*` deltas are applied to the same `Relationship` the relationship
        strip renders.
        """
        session, scenario = await _session_and_scenario(session_id)
        arc = _load_arc(session_id, arc_id)

        try:
            outcome = QuestOutcome(body.get("outcome", ""))
        except ValueError:
            raise HTTPException(
                400, f"outcome must be one of "
                     f"{[o.value for o in QuestOutcome]}") from None

        relationship = session.relationships.get(arc.character_id or "")
        try:
            advance = record_outcome(arc, body.get("quest_id", ""), outcome,
                                     summary=body.get("summary", ""),
                                     relationship=relationship)
        except ArcError as e:
            raise HTTPException(409, str(e)) from e

        deps.store.save_arc(arc)
        if deps.on_outcome is not None:
            quest = next(q for qs in arc.quests.values() for q in qs
                         if q.quest_id == arc.ledger[-1].quest_id)
            await deps.on_outcome(session, arc, quest, arc.ledger[-1])
        if advance.relationship_deltas or deps.on_outcome is not None:
            await deps.save_session(session)

        return {
            "recorded": advance.recorded,
            "advanced": advance.advanced,
            "current_beat": arc.current_beat,
            "beat_name": beat(arc.current_beat).name,
            "status": arc.status.value,
            "arc_complete": advance.completed_arc,
            "relationship_deltas": advance.relationship_deltas,
        }

    @router.post("/arcs/{arc_id}/replan")
    async def replan_arc(session_id: str, arc_id: str, body: dict = Body(default={})):
        session, scenario = await _session_and_scenario(session_id)
        arc = _load_arc(session_id, arc_id)
        dossier = _dossier_for(scenario, arc, session)
        from_beat = int(body.get("from_beat") or arc.current_beat)

        try:
            await replan(llm_holder.get(), arc, dossier,
                         catalog_from_scenario(scenario), from_beat,
                         reason=body.get("reason", ""),
                         player_name=player_name(session))
        except ArcError as e:
            raise HTTPException(409, str(e)) from e
        except LLMError as e:
            raise HTTPException(502, f"Replanning failed: {e}") from e

        deps.store.save_arc(arc)
        return present_arc(arc, catalog_from_scenario(scenario))

    @router.delete("/arcs/{arc_id}")
    async def delete_arc(session_id: str, arc_id: str, terminated: bool = False):
        """Delete an arc, or mark it terminated if the questgiver died.

        Termination keeps the ledger: a dead questgiver's history stays true,
        and that is what makes the NPCs an ecosystem rather than eight isolated
        storylines.
        """
        arc = _load_arc(session_id, arc_id)
        if terminated:
            terminate(arc)
            deps.store.save_arc(arc)
            return {"ok": True, "status": arc.status.value}
        deps.store.delete_arc(arc_id)
        return {"ok": True, "status": "deleted"}

    return router


def delete_session_arcs(store: Store, session_id: str) -> int:
    """Drop every arc belonging to a session. Arcs are session-scoped."""
    arcs = store.list_arcs(session_id=session_id)
    for row in arcs:
        store.delete_arc(row["arc_id"])
    return len(arcs)
