"""Who knows what in a campaign (narrative_engine#4). Ported from Whimsy's services/knowledge.py.

A lore entry's `visibility` is only the default. Who knows it comes from records:

    public        everyone, the player included
    family        the entry's `access`, knowledge records, and everyone in group "family"
                  (a template's or player character's `groups`)
    restricted    the entry's `access` and knowledge records only
    narrator      nobody in the story until a record says so; the narrator knows it
    undiscovered  as narrator, and hidden from the player until a discovery

An NPC also knows its template's `secret_ids`. A player character knows what is public and what a
record gives them (#7, SEVERAL_PLAYERS_PLAN.md D-9). In a state from before that (`knowledge_version` 0),
`state.discovered_secret_ids` is what its first player found out; `upgrade` writes it as their rows.

`templates` maps **cast member ids** to the template each member is made from. A member made
from a template at the start has the template's id, but a promoted ephemeral keeps its own id.
Every view that answers a player goes through `knows` / `view_for` (`player_knows` / `player_view` for the
first player), so a hidden entry can't leak just by being retrieved.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set

from campaign.models import CharacterKnowledge, LoreEntry, PlayerCharacter, Template, WorldState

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


def _first(state: WorldState) -> str:
    m = state.player()
    return m.id if m is not None else ""


def upgrade(state: WorldState) -> None:
    """A state from before knowledge per character (#7): its discoveries and its `revealed_to_player` rows go
    to its first player, as rows. Changes only this copy; it is written with the next save."""
    if state.knowledge_version >= 1:
        return
    first = _first(state)
    if first:
        have = {(k.character_id, k.fact_id) for k in state.knowledge}
        for k in state.knowledge:
            if k.revealed_to_player and first not in k.revealed_to and k.character_id != first:
                k.revealed_to.append(first)
        for fid in state.discovered_secret_ids:
            if (first, fid) not in have:
                state.knowledge.append(CharacterKnowledge(character_id=first, fact_id=fid))
    state.knowledge_version = 1


def knows(entry: LoreEntry, state: WorldState, viewer: str, templates: Optional[Dict[str, Template]] = None,
          pc: Optional[PlayerCharacter] = None) -> bool:
    """Whether the player character playing member `viewer` knows the entry. `pc` is that character, for
    their groups ("family")."""
    if not viewer:
        return False
    if state.knowledge_version < 1 and entry.id in state.discovered_secret_ids and viewer == (_first(state) or viewer):
        return True                                        # an old state's discovery is its first player's
    own = any(k.character_id == viewer and k.fact_id == entry.id for k in state.knowledge)
    if entry.visibility == "undiscovered" or entry.id in state.undiscovered_secret_ids:
        return own                                         # only a discovery (or a record made by one) opens it
    who = knowers(entry, state, templates or {}, pc)
    return own or EVERYONE in who or viewer in who or (pc is not None and pc.id in who)


def player_knows(entry: LoreEntry, state: WorldState, player: Optional[PlayerCharacter],
                 templates: Optional[Dict[str, Template]] = None) -> bool:
    """`knows` for the first player character."""
    if player is None:
        return knows(entry, state, _first(state), templates) if _first(state) else \
            entry.visibility == "public" and entry.id not in state.undiscovered_secret_ids
    return knows(entry, state, _first(state) or player.id, templates, player)


@dataclass
class Guarded:
    """A shared secret in force: who in the scene knows it, and who must not learn of it (member ids)."""
    entry: LoreEntry
    knows: List[str]
    unaware: List[str]


def guarded_from(entries: Iterable[LoreEntry], state: WorldState, templates: Dict[str, Template],
                 player: Optional[PlayerCharacter], present: Iterable[str],
                 players: Optional[List[PlayerCharacter]] = None) -> List[Guarded]:
    """The shared secrets that someone in `present` doesn't know, while somebody else there, or a player's
    character wherever they are, does (SHARED_SECRETS_PLAN.md D-3). In force whether or not their words come up
    (D-2). `present`: the member ids in the scene, whoever is reached from afar included; `players`: every player
    character, when there are several."""
    pcs = {pc.id: pc for pc in (players or ([player] if player is not None else []))}
    if player is not None:
        pcs.setdefault(_first(state) or player.id, player)       # the first one's member may have an id of its own
    playing = [m.id for m in state.players()] or list(pcs)
    here = list(dict.fromkeys(present))
    out = []
    for e in entries:
        if not (e.guarded and e.enabled):
            continue
        who = knowers(e, state, templates)
        aware = {i for i in dict.fromkeys([*here, *playing])
                 if (knows(e, state, i, templates, pcs.get(i)) if i in playing else i in who)}
        unaware = [i for i in here if i not in aware]
        if aware and unaware:
            out.append(Guarded(e, [i for i in here if i in aware], unaware))
    return out


_SENTENCE_END = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]*]*\s+")
_LISTED = re.compile(r"^\s*(?:With|Toward|Wants|Remembers)\b[^:\n]{0,80}:\s")       # parts of these are split by ";"
_HEAD = re.compile(r"^(\s*(?:- )?\[?[^\]:.!?\n]{1,80}\]?(?: \([^)\n]*\))?):\s+(?=\S)")


def _words_of(entries: Iterable[LoreEntry]) -> Optional[re.Pattern]:
    words = sorted({" ".join(k.split()) for e in entries for k in e.keys if k.strip()}, key=len, reverse=True)
    if not words:
        return None
    # From the start of a word, whatever follows: "lantern" is in "lanterns" and "lantern's" too.
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in words) + ")", re.I)


def holds(text: str, entries: Iterable[LoreEntry]) -> bool:
    """Whether `text` has one of the secrets' `keys` in it."""
    found = _words_of(entries) if text else None
    return bool(found and found.search(text))


def without(text: str, entries: Iterable[LoreEntry]) -> str:
    """`text` without each sentence that holds one of the secrets' `keys` (SHARED_SECRETS_PLAN.md D-5). A line that
    opens with a name or a label keeps it ("- Mara (lamplighter)"), unless that holds one too; a line left with
    nothing else goes. Plain matching: certain for the words listed, blind to any others."""
    found = _words_of(entries) if text else None
    if found is None or not found.search(text):
        return text
    out = []
    for line in text.split("\n"):
        if not found.search(line):
            out.append(line)
            continue
        m = _HEAD.match(line)
        head = m.group(1) if m and not found.search(m.group(1)) else ""
        body = line[m.end():] if head else line
        split, join = (re.compile(r";\s+"), "; ") if head and _LISTED.match(line) else (_SENTENCE_END, " ")
        kept = join.join(x for x in _pieces(body, split) if x and not found.search(x))
        if head and kept:
            out.append(f"{head}: {kept}")
        elif head and re.match(r"\s*(?:- |\[)", head):
            out.append(head)                          # somebody who is here, said nothing about
        elif kept:
            out.append(kept)
    return "\n".join(out)


def _pieces(text: str, split: re.Pattern) -> List[str]:
    out, at = [], 0
    for m in split.finditer(text):
        out.append(text[at:m.end()].strip().rstrip(";"))
        at = m.end()
    return out + [text[at:].strip()]


def visible_lore(entries: Iterable[LoreEntry], state: WorldState, player: Optional[PlayerCharacter],
                 templates: Optional[Dict[str, Template]] = None) -> List[LoreEntry]:
    """Only what the player may read."""
    return [e for e in entries if player_knows(e, state, player, templates)]


def view_for(state: WorldState, viewer: str) -> dict:
    """The state with what the player character playing `viewer` may not see taken out: undiscovered ids,
    and knowledge rows that aren't their own or revealed to them."""
    data = state.model_dump()
    data.pop("undiscovered_secret_ids", None)
    data.pop("circles", None)                    # the storyteller's plan (STORY_CIRCLE_PLAN.md D-10)
    data.pop("timeline_through", None)
    data.pop("timeline", None)                   # a mark on a coming event gives it away (WORLD_ERAS_PLAN.md D-10)
    old = state.knowledge_version < 1 and viewer == (_first(state) or viewer)   # no player member: the one
    data["knowledge"] = [k.model_dump() for k in state.knowledge
                         if k.character_id == viewer or viewer in k.revealed_to or (old and k.revealed_to_player)]
    return data


def player_view(state: WorldState, player: Optional[PlayerCharacter]) -> dict:
    """`view_for` the first player character."""
    return view_for(state, _first(state) or (player.id if player is not None else ""))


def _joined(names: List[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def annotation(entry: LoreEntry, state: WorldState, templates: Dict[str, Template],
               player: PlayerCharacter, names: Dict[str, str],
               players: Optional[List[PlayerCharacter]] = None) -> str:
    """One line for the narrator: who knows it, and whether it may be said. With several `players` (each with
    their member's id), which of them know it: "Ana knows it. Bo and Cy do not." (#7)"""
    if players and len(players) > 1:
        return _annotation_several(entry, state, templates, players, names)
    user = player.name or "the player"
    who = knowers(entry, state, templates, player)
    if EVERYONE in who and entry.visibility != "undiscovered" and entry.id not in state.undiscovered_secret_ids:
        return "Common knowledge."
    first = _first(state)
    known = sorted(names[i] for i in who if i in names and i != player.id and i != first)
    knows = player_knows(entry, state, player, templates)
    parts = [f"Known to: {', '.join(known)}." if known else "Known to no one in the story."]
    parts.append(f"{user} knows it." if knows else f"{user} does not know it.")
    parts += _say_rule(entry, state, knows, user)
    return " ".join(parts)


def _annotation_several(entry: LoreEntry, state: WorldState, templates: Dict[str, Template],
                        players: List[PlayerCharacter], names: Dict[str, str]) -> str:
    who = knowers(entry, state, templates)
    if EVERYONE in who and entry.visibility != "undiscovered" and entry.id not in state.undiscovered_secret_ids:
        return "Common knowledge."
    pids = {pc.id for pc in players}
    known = sorted(names[i] for i in who if i in names and i not in pids)
    told = {pc.id: knows(entry, state, pc.id, templates, pc) for pc in players}
    yes = [pc.name or "User" for pc in players if told[pc.id]]
    no = [pc.name or "User" for pc in players if not told[pc.id]]
    parts = [f"Known to: {', '.join(known)}." if known else "Known to no one in the story."]
    if yes and no:
        parts.append(f"{_joined(yes)} {'knows' if len(yes) == 1 else 'know'} it. {_joined(no)} "
                     f"{'does' if len(no) == 1 else 'do'} not.")
    elif yes:
        parts.append(f"{_joined(yes)} know it.")
    else:
        parts.append(f"{_joined(no)} do not know it.")
    if yes:
        parts += _say_rule(entry, state, True, "")
    if no:
        parts += _say_rule(entry, state, False, _joined(no))[:1]
    return " ".join(parts)


def _say_rule(entry: LoreEntry, state: WorldState, knows: bool, user: str) -> List[str]:
    parts: List[str] = []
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
    return parts
