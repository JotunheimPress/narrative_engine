"""What a player who isn't the campaign's author may see (#35, PLAYER_VIEW_PLAN.md).

Every function here builds its answer field by field (D-5): nothing is copied whole and then pruned, so a
field added to a model later stays the author's until it is named here. The full view
(`service.view`, `GET …/campaigns/{id}`) is the author's and the GM's, and is unchanged.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from campaign import knowledge, scene_limits
from campaign.export import player_events
from campaign.models import Event, LoreEntry, PlayerCharacter, Template, WorldState

# The player character as the player wrote it, without their secrets (D-1) or the engine's own settings.
ME_FIELDS = ("id", "name", "title", "pronouns", "description", "background", "appearance", "writing_style", "age",
             "origin", "family", "personality", "abilities", "limitations", "image")


def cast(state: WorldState, templates: Dict[str, Template]) -> List[dict]:
    """Present and nearby members other than the player (D-6): no tier, notes, profile, memories or `held`
    (D-2). Absent members, storyline members included, appear once they are present or nearby (#147)."""
    ids = state.present(include_nearby=True)
    out = []
    for mid in ids:
        m = state.cast[mid]
        if m.role == "player":
            continue
        t = templates.get(m.template_id) if m.template_id else None
        out.append({"id": m.id, "display_name": m.display_name, "presence": m.presence,
                    "portrait": bool(t is not None and t.image)})
    return out


def segments(segs) -> List[dict]:
    """A turn's speaker segments cut to speaker and text."""
    return [{"speaker": str(s.get("speaker", "")), "text": str(s.get("text", ""))}
            for s in (segs or []) if isinstance(s, dict)]


def me(player: Optional[PlayerCharacter]) -> Optional[dict]:
    if player is None:
        return None
    data = player.model_dump()
    return {k: data[k] for k in ME_FIELDS}


def knows(lore: List[LoreEntry], state: WorldState, player: Optional[PlayerCharacter],
          templates: Dict[str, Template]) -> List[dict]:
    """The facts the player knows, title and content only."""
    member_templates = {mid: templates[m.template_id] for mid, m in state.cast.items() if m.template_id in templates}
    return [{"title": e.name or e.id, "content": e.content} for e in lore
            if knowledge.player_knows(e, state, player, member_templates)]


def view(camp, world, state: WorldState, player: Optional[PlayerCharacter], templates: Dict[str, Template],
         events: List[Event], lore: List[LoreEntry]) -> dict:
    """`GET …/campaigns/{id}/player-view`."""
    return {
        "campaign": {"id": camp.id, "name": camp.name},
        "world": {"name": world.name},
        "scene": {"number": state.scene, "location": state.location, "date": state.date},
        "cast": cast(state, templates),
        "me": me(player),
        "knows": knows(lore, state, player, templates),
        "inventory": [str(x) for x in state.inventory],
        "events": [{"id": e["id"], "type": e["type"], "seq": e["seq"], "world_time": e["world_time"],
                    "text": e["text"], "segments": segments(e["segments"])} for e in player_events(events)],
        "beats": scene_limits.beats(None),      # the built-in buttons only (D-3)
    }
