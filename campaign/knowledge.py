"""Who knows what in a campaign (narrative_engine#4). Ported from Whimsy's services/knowledge.py.

A lore entry's `visibility` is only the default. Who knows it comes from records:

    public        everyone, the player included
    family        the entry's `access`, knowledge records, and everyone in group "family"
                  (a template's or player character's `groups`)
    restricted    the entry's `access` and knowledge records only
    narrator      nobody in the story until a record says so; the narrator knows it
    undiscovered  as narrator, and hidden from the player until a discovery

An NPC also knows its template's `secret_ids`. The player knows what is public, what is in
`state.discovered_secret_ids`, and what a record gives the player character.

`templates` maps **cast member ids** to the template each member is made from. A member made
from a template at the start has the template's id, but a promoted ephemeral keeps its own id.
Every view that answers the player goes through `player_knows` / `player_view`, so a hidden
entry can't leak just by being retrieved.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Set

from campaign.models import LoreEntry, PlayerCharacter, Template, WorldState

EVERYONE = "*"
FAMILY = "family"


def knowers(entry: LoreEntry, state: WorldState, templates: Dict[str, Template],
            player: Optional[PlayerCharacter] = None) -> Set[str]:
    """Member ids (and the player character's id) who know the entry. {EVERYONE} for public lore."""
    if entry.visibility == "public":
        return {EVERYONE}
    ids: Set[str] = set(entry.access)
    ids |= {k.character_id for k in state.knowledge if k.fact_id == entry.id}
    ids |= {mid for mid, t in templates.items() if entry.id in t.secret_ids}
    if entry.visibility == FAMILY:
        ids |= {mid for mid, t in templates.items() if FAMILY in t.groups}
        if player is not None and FAMILY in player.groups:
            ids.add(player.id)
    return ids


def player_knows(entry: LoreEntry, state: WorldState, player: Optional[PlayerCharacter],
                 templates: Optional[Dict[str, Template]] = None) -> bool:
    if entry.id in state.discovered_secret_ids:
        return True
    if entry.visibility == "undiscovered" or entry.id in state.undiscovered_secret_ids:
        # Only a discovery (or a record made by one) opens it.
        return player is not None and any(
            k.character_id == player.id and k.fact_id == entry.id for k in state.knowledge)
    who = knowers(entry, state, templates or {}, player)
    return EVERYONE in who or (player is not None and player.id in who)


def visible_lore(entries: Iterable[LoreEntry], state: WorldState, player: Optional[PlayerCharacter],
                 templates: Optional[Dict[str, Template]] = None) -> List[LoreEntry]:
    """Only what the player may read."""
    return [e for e in entries if player_knows(e, state, player, templates)]


def player_view(state: WorldState, player: Optional[PlayerCharacter]) -> dict:
    """The state with what the player may not see taken out: undiscovered ids, and knowledge
    rows that aren't the player character's own or marked revealed."""
    data = state.model_dump()
    data.pop("undiscovered_secret_ids", None)
    pid = player.id if player is not None else None
    data["knowledge"] = [k.model_dump() for k in state.knowledge
                         if k.revealed_to_player or k.character_id == pid]
    return data


def annotation(entry: LoreEntry, state: WorldState, templates: Dict[str, Template],
               player: PlayerCharacter, names: Dict[str, str]) -> str:
    """One line for the narrator: who knows it, and whether it may be said."""
    user = player.name or "the player"
    who = knowers(entry, state, templates, player)
    if EVERYONE in who and entry.visibility != "undiscovered" and entry.id not in state.undiscovered_secret_ids:
        return "Common knowledge."
    known = sorted(names[i] for i in who if i in names and i != player.id)
    knows = player_knows(entry, state, player, templates)
    parts = [f"Known to: {', '.join(known)}." if known else "Known to no one in the story."]
    parts.append(f"{user} knows it." if knows else f"{user} does not know it.")
    if knows:
        # #132: a secret the player shares is still one. Said only "knows it", and the narrator stated
        # the player's family secret in a hall of strangers.
        parts.append("Not common knowledge: keep it out of the narration, and let no one else show they know it.")
    else:
        if entry.visibility == "undiscovered" or entry.id in state.undiscovered_secret_ids:
            parts.append(f"Undiscovered: never reveal it; {user} can only find it out through "
                         f"play, by their own actions.")
        elif entry.visibility == "narrator":
            parts.append("Hidden truth for you alone: let it shape the world, never state it.")
        else:
            parts.append(f"Only those listed may speak of it, and not to {user} without reason. "
                         f"Keep it out of the narration.")
    return " ".join(parts)
