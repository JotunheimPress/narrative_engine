"""The arc state machine — beat advancement, divergence, replanning (§10).

This module is the "deterministic state machine owns progression" half of the
core invariant. Nothing here asks the model what happens next; it decides which
beat is legal, then calls Stage B to fill the slot.

Divergence, per §10:

| Event                | Handling                                              |
|----------------------|-------------------------------------------------------|
| Quest declined       | no state change; the cached quest is re-offered        |
| Quest failed         | ledger records the loss, the beat still advances       |
| Quest abandoned      | same, with a distinct outcome tag                      |
| World contradicts it | `replan` regenerates beats N..8, 1..N-1 pinned         |
| Questgiver dies      | `terminate`; the ledger survives as world facts        |

**Never regenerate a whole arc in response to any of it.**
"""

from dataclasses import dataclass, field
from typing import Any, Optional

from .beats import ARC_LENGTH, beat
from .expander import ExpansionResult, expand_beat
from .llm import KoboldLLM
from .models import (
    REL_AXES,
    Arc,
    ArcStatus,
    Dossier,
    LedgerEntry,
    Quest,
    QuestOutcome,
    WorldCatalog,
)
from .planner import DEFAULT_PLAYER, PlanResult, plan_arc, replan_skeleton


class ArcError(RuntimeError):
    """The arc cannot do what was asked of it in its current state."""


@dataclass
class Advance:
    """What recording an outcome did to the arc."""

    recorded: bool
    advanced: bool
    previous_beat: int
    current_beat: int
    relationship_deltas: dict[str, float] = field(default_factory=dict)
    completed_arc: bool = False


# ---------------------------------------------------------------------------
# World deltas — the bridge to the app's relationship system
# ---------------------------------------------------------------------------
def apply_world_deltas(
    arc: Arc, quest: Quest, relationship: Optional[Any] = None
) -> dict[str, float]:
    """Apply a quest's deltas. Returns the relationship axes actually moved.

    `relationship` is duck-typed on purpose: anything carrying the axis
    attributes will do, which in this app is `models.schema.Relationship`. The
    engine does not import the app's schema — it stays usable by a game client
    that has never heard of a persona.

    Axes clamp to 0..100 to match `services/relationship.py`, so a quest cannot
    push trust somewhere the rest of the app cannot render.
    """
    moved: dict[str, float] = {}

    for delta in quest.world_deltas:
        if not delta.is_relationship:
            arc.flags[delta.key] = (
                arc.flags.get(delta.key, 0.0) + delta.value
                if delta.op == "add" else delta.value
            )
            continue

        axis = delta.axis
        if axis not in REL_AXES:
            # A `rel.*` key nobody can apply is a silent no-op otherwise.
            arc.flags[delta.key] = arc.flags.get(delta.key, 0.0) + delta.value
            continue
        if relationship is None:
            continue

        before = float(getattr(relationship, axis, 0.0) or 0.0)
        after = before + delta.value if delta.op == "add" else delta.value
        after = round(max(0.0, min(100.0, after)), 2)
        setattr(relationship, axis, after)
        moved[axis] = round(after - before, 2)

    return moved


def world_state_slice(arc: Arc, relationship: Optional[Any] = None) -> str:
    """The "where things stand" paragraph handed to Stage B.

    Kept short deliberately. Stage B already receives the skeleton and the
    ledger; this is for state those cannot carry.
    """
    parts: list[str] = []
    if relationship is not None:
        axes = ", ".join(
            f"{axis} {float(getattr(relationship, axis, 0.0) or 0.0):.0f}"
            for axis in ("trust", "affection", "tension")
            if getattr(relationship, axis, None) is not None
        )
        if axes:
            parts.append(f"How they regard the player: {axes} (out of 100).")
    if arc.flags:
        parts.append("Also true: " + ", ".join(
            f"{k} {v:+g}" for k, v in sorted(arc.flags.items())))
    return " ".join(parts) or "Nothing unusual."


# ---------------------------------------------------------------------------
# Creation and expansion
# ---------------------------------------------------------------------------
async def create_arc(
    llm: KoboldLLM,
    dossier: Dossier,
    catalog: WorldCatalog,
    *,
    session_id: Optional[str] = None,
    seed: int = 0,
    temperature: float = 0.85,
    player_name: str = DEFAULT_PLAYER,
) -> tuple[Arc, PlanResult]:
    """Stage A, wrapped in an Arc. One call; regenerable while nothing hangs off it.

    Returns the PlanResult too rather than swallowing it: §12 makes recording
    every generation non-optional, and a caller that only ever sees the Arc has
    no way to store the call that produced it.
    """
    plan = await plan_arc(llm, dossier, catalog, seed=seed or None,
                          temperature=temperature, player_name=player_name)
    arc = Arc(
        npc_id=dossier.npc_id,
        character_id=dossier.character_id,
        session_id=session_id,
        catalog_id=catalog.catalog_id,
        seed=seed,
        skeleton=plan.skeleton,
    )
    return arc, plan


async def ensure_beat(
    llm: KoboldLLM,
    arc: Arc,
    dossier: Dossier,
    catalog: WorldCatalog,
    beat_index: Optional[int] = None,
    *,
    relationship: Optional[Any] = None,
    temperature: float = 0.85,
    player_name: str = DEFAULT_PLAYER,
) -> tuple[list[Quest], Optional[ExpansionResult]]:
    """The quests for a beat, expanding only if they do not exist yet.

    Idempotent — `GET /next` must hand a player the same text on a client
    restart as it did the first time (§9.2). Returns (quests, result), where
    result is None when the cache was hit.
    """
    index = beat_index or arc.current_beat
    if arc.status is not ArcStatus.ACTIVE:
        raise ArcError(f"arc {arc.arc_id} is {arc.status.value}; it expands no further")
    if not 1 <= index <= ARC_LENGTH:
        raise ArcError(f"beat {index} is outside the arc")
    if arc.is_beat_expanded(index):
        return arc.quests_at(index), None

    result = await expand_beat(
        llm, arc, dossier, catalog, index, temperature=temperature,
        world_state=world_state_slice(arc, relationship),
        player_name=player_name,
    )
    arc.quests[str(index)] = result.quests
    arc.updated_at = _now()
    return result.quests, result


# ---------------------------------------------------------------------------
# Outcomes and advancement
# ---------------------------------------------------------------------------
def record_outcome(
    arc: Arc,
    quest_id: str,
    outcome: QuestOutcome,
    summary: str = "",
    relationship: Optional[Any] = None,
) -> Advance:
    """Record what happened to one quest and advance the beat if it is resolved.

    A declined quest is simply not recorded: §10 says no state change, and the
    cached quest is re-offered on the next interaction.
    """
    if arc.status is not ArcStatus.ACTIVE:
        raise ArcError(f"arc {arc.arc_id} is {arc.status.value}")

    quest = next((q for qs in arc.quests.values() for q in qs if q.quest_id == quest_id),
                 None)
    if quest is None:
        raise ArcError(f"quest {quest_id} does not belong to arc {arc.arc_id}")
    if any(e.quest_id == quest_id for e in arc.ledger):
        raise ArcError(f"quest {quest_id} already has an outcome recorded")

    previous = arc.current_beat
    arc.ledger.append(LedgerEntry(
        beat=quest.beat, quest_id=quest_id, outcome=outcome,
        summary=summary or quest.title,
    ))

    moved: dict[str, float] = {}
    if outcome is QuestOutcome.COMPLETED:
        moved = apply_world_deltas(arc, quest, relationship)

    advanced = False
    if quest.beat == arc.current_beat and arc.can_advance(arc.current_beat):
        if arc.current_beat < ARC_LENGTH:
            arc.current_beat += 1
        else:
            arc.status = ArcStatus.COMPLETE
        advanced = True

    arc.updated_at = _now()
    return Advance(
        recorded=True, advanced=advanced, previous_beat=previous,
        current_beat=arc.current_beat, relationship_deltas=moved,
        completed_arc=arc.status is ArcStatus.COMPLETE,
    )


def terminate(arc: Arc) -> Arc:
    """The questgiver died. The arc stops; the ledger stays queryable as world fact.

    This is what makes a set of NPCs an ecosystem rather than eight isolated
    storylines — a terminated arc's history is still true.
    """
    arc.status = ArcStatus.TERMINATED
    arc.updated_at = _now()
    return arc


# ---------------------------------------------------------------------------
# Replanning
# ---------------------------------------------------------------------------
async def replan(
    llm: KoboldLLM,
    arc: Arc,
    dossier: Dossier,
    catalog: WorldCatalog,
    from_beat: int,
    *,
    reason: str = "",
    temperature: float = 0.85,
    player_name: str = DEFAULT_PLAYER,
) -> Arc:
    """Regenerate beats `from_beat`..8. Beats before it are pinned, not touched.

    Quests already expanded at or after `from_beat` are discarded — their
    skeleton lines no longer exist. Quests before it, and the whole ledger,
    survive: what happened, happened.
    """
    if arc.status is not ArcStatus.ACTIVE:
        raise ArcError(f"arc {arc.arc_id} is {arc.status.value}; it cannot be replanned")
    if not 2 <= from_beat <= ARC_LENGTH:
        raise ArcError(
            f"replan needs a beat between 2 and {ARC_LENGTH} (got {from_beat}); "
            f"to redo an arc from beat 1, create a new one"
        )
    if not arc.skeleton:
        raise ArcError("arc has no skeleton to replan")

    pinned = [s for s in arc.skeleton if s.beat < from_beat]
    tail = await replan_skeleton(
        llm, dossier, catalog, pinned=pinned, from_beat=from_beat,
        reason=reason, seed=arc.seed + from_beat, temperature=temperature,
        player_name=player_name,
    )
    arc.skeleton = pinned + tail
    for index in range(from_beat, ARC_LENGTH + 1):
        arc.quests.pop(str(index), None)
    arc.updated_at = _now()
    return arc


def _now() -> str:
    from datetime import datetime
    return datetime.now().isoformat()
