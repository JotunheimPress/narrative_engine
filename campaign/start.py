"""A campaign's state before its first turn, from its scenario. Ported from Whimsy's
`campaign_store.initial_state`."""
from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import ValidationError

from campaign.models import Scenario, SeedNote, WorldState


def initial_state(scenario: Optional[Scenario]) -> tuple[WorldState, dict]:
    """The starting state, and what the cast is built from:
    {"present": [template ids], "notes": {template id: {has_met, note, …}}, "core_ai": template id}.

    A scenario's `initial_state` uses the RPG brief's shape: `active_npc_ids`, and a
    `relationships` map of notes toward the player. It is checked against WorldState, and a bad
    one raises ValidationError. `core_ai_id` names a template for the opening scene's core AI (#32). The scenario's start date, place and cast fill in what it leaves
    empty."""
    if scenario is None:
        return WorldState(), {"present": [], "notes": {}}
    data: Dict[str, Any] = dict(scenario.initial_state or {})
    for k in ("campaign_id", "state_revision", "schema_version", "updated_at", "cast", "edges"):
        data.pop(k, None)
    present = data.pop("active_npc_ids", None)
    core_ai = data.pop("core_ai_id", "")
    notes = data.pop("relationships", None)
    if present is not None and not isinstance(present, list):
        raise ValidationError.from_exception_data("WorldState", [
            {"type": "list_type", "loc": ("active_npc_ids",), "input": present}])
    if notes is not None and not isinstance(notes, dict):
        raise ValidationError.from_exception_data("WorldState", [
            {"type": "dict_type", "loc": ("relationships",), "input": notes}])
    checked = {k: SeedNote.model_validate(v).model_dump() for k, v in (notes or {}).items()}
    known = set(WorldState.model_fields)
    extra = {k: data.pop(k) for k in list(data) if k not in known}
    state = WorldState.model_validate(data)
    if not state.date:
        state.date = scenario.start_date
    if not state.location:
        state.location = scenario.start_location
    # The brief's example carries world_id/scenario_id/player_id: those live on the Campaign.
    # Anything else is kept as flags rather than dropped.
    for k in ("world_id", "scenario_id", "player_id", "campaign_id"):
        extra.pop(k, None)
    if extra:
        state.flags = {**extra, **state.flags}
    return state, {"present": [str(x) for x in (present or scenario.cast)], "notes": checked,
                   "core_ai": str(core_ai or "")}
