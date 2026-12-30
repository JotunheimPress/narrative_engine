"""The campaign cast export, in Whimsy's `whimsy_cast` v1 format (narrative_engine#7).

Ported from Whimsy's services/cast_io.py. The format is kept exactly, so a file exported here
and one exported from Whimsy read the same way (port phase 5b imports both). Two keys keep
Whimsy's names: a member's `card` is its template ({id, name}), and `campaign.persona` is the
player character. Version 1:

    {
      "spec": "whimsy_cast", "spec_version": 1, "exported_at": iso time,
      "campaign": {id, name, world: {id, name}, scenario: {id, name} | null,
                   persona: {id, name}, state_revision, branched_from},
      "scene": {number, location, date},
      "members": [{id, display_name, aliases, tier, role, status, presence, pinned, profile,
                   notes, card: {id, name} | null, history: [...], remembers: [...]}],
      "edges": [{source, target, has_met, relation, note, event_ids, score}],
      "facts": [{id, title, content, visibility, known_by: [member ids] | ["*"], discovered}],
      "suggestions": [{member_id, to_tier, why, event_id}],
      "summary": {text, through_seq},
      "timeline": {on, events: [{id, name, on, until, text, status, note, by}], left_out: int},
      "events": [{id, seq, revision, type, source, world_time, participants, payload, timestamp}],
      "secrets_included": bool
    }

`timeline` is there in a dated world only (WORLD_ERAS_PLAN.md S-7): what has happened and the player may know, and
how many events that leaves out; with secrets every event. Like `relation`, it is additive within v1.

`relation` on edges is additive within v1 (Whimsy added it in El-Iguana/companion#55).

By default it is the **player's view**: only facts the player knows, and only story events
(actions, narration, notes, cast and scene changes), with no narrator-only setup or
extraction logs. `secrets=True` adds every fact with who knows it, and every event.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from campaign import knowledge, timeline
from campaign.models import Campaign, Event, LoreEntry, PlayerCharacter, Scenario, Template, World, WorldState

SPEC = "whimsy_cast"
SPEC_VERSION = 1
PLAYER_EVENTS = ("campaign_created", "player_action", "narration", "note", "cast_joined", "ephemeral_created",
                 "cast_changed", "scene_changed", "rolled_back", "branched")


def player_events(events: List[Event]) -> List[dict]:
    """The story as the player sees it."""
    return [{"id": e.id, "type": e.type, "seq": e.seq, "world_time": e.world_time,
             "text": e.payload.get("text", ""), "segments": e.payload.get("segments", [])}
            for e in events if e.type in PLAYER_EVENTS]


def kept_scenario(value) -> dict | None:
    """`campaign_created`'s kept scenario, `{copy, names}`, when it has the shape S-1 writes; else None (a
    campaign from before it, or an imported file that was edited). `names` keeps only text."""
    if not (isinstance(value, dict) and isinstance(value.get("copy"), dict)):
        return None
    names = value.get("names") if isinstance(value.get("names"), dict) else {}
    return {"copy": value["copy"], "names": {str(k): v for k, v in names.items() if isinstance(v, str)}}


# What a scenario's player may see of the copy (#145): an allowlist, so a field added to Scenario later stays
# the author's until it is added here. The rest (storyline members who aren't in the opening scene, a person's
# note, `extra`, the starting state, the pack offer, scene buttons) is the author's and the narrator's.
_PLAYER_FIELDS = ("schema_version", "id", "project_id", "world_id", "name", "description", "premise",
                  "start_date", "start_location", "cast", "created_at", "updated_at")
_PLAYER_LORE = ("id", "name", "content", "visibility")


def _player_copy(kept: dict) -> tuple[dict, int, int]:
    """A kept scenario copy as its player may see it (CAMPAIGN_SCENARIO_PLAN.md D-3, D-8; #145): only
    `_PLAYER_FIELDS`, the opening without AI-only setup lines, only public lore, People by name and relation,
    and `members` as the opening scene's cast. Also how many setup lines and lore entries were left out."""
    full = kept.get("copy") or {}
    copy = {k: full[k] for k in _PLAYER_FIELDS if k in full}
    opening, lore = full.get("opening") or [], full.get("lore") or []
    # Each line and entry by its allowlist too: a lore entry's `access` can name hidden storyline members, and
    # its `comment` is the author's.
    copy["opening"] = [{"kind": o.get("kind", "narrator"), "text": o.get("text", "")}
                       for o in opening if isinstance(o, dict) and o.get("kind") != "note_ai"]
    copy["lore"] = [{k: x[k] for k in _PLAYER_LORE if k in x}
                    for x in lore if isinstance(x, dict) and x.get("visibility", "public") == "public"]
    copy["people"] = [{"name": p.get("name", ""), "relation": p.get("relation", "")}
                      for p in full.get("people") or [] if isinstance(p, dict)]
    copy["cast"] = [c for c in copy.get("cast") or [] if isinstance(c, str)]
    copy["members"] = list(copy["cast"])
    return copy, len(opening) - len(copy["opening"]), len(lore) - len(copy["lore"])


def _player_names(kept: dict, copy: dict) -> dict:
    """The kept names of the opening scene's cast only: the rest name the hidden storyline."""
    return {k: v for k, v in (kept.get("names") or {}).items() if k in copy["cast"]}


def scenario_player_view(kept: dict) -> dict:
    """The copy as `GET …/scenario` shows it to the player: flat, with its cast's names and the counts."""
    copy, setup, lore = _player_copy(kept)
    return {**copy, "names": _player_names(kept, copy), "setup_hidden": setup, "lore_hidden": lore}


def _player_safe(ev: dict, secrets: bool) -> dict:
    """An exported event: `campaign_created`'s kept scenario as its player may see it, and without its
    `core_ai_note`, unless `secrets` (CAMPAIGN_SCENARIO_PLAN.md S-3, #145)."""
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    if secrets or ev.get("type") != "campaign_created":
        return ev
    # core_ai_note says who the scenario meant as the core AI and why they aren't (#145): the author's.
    payload = {k: v for k, v in payload.items() if k != "core_ai_note"}
    if "scenario" not in payload:
        return {**ev, "payload": payload}
    kept = kept_scenario(payload["scenario"])
    if kept is None:                         # not a shape this code reads: nothing of it goes out
        return {**ev, "payload": {k: v for k, v in payload.items() if k != "scenario"}}
    copy, _, _ = _player_copy(kept)          # the kept shape, so an import of this file reads it (castimport)
    return {**ev, "payload": {**payload, "scenario": {"copy": copy, "names": _player_names(kept, copy)}}}


def _pc_name(camp: Campaign, state: WorldState, player_id: str, first: PlayerCharacter) -> str:
    if player_id == camp.player_id:
        return first.name
    mid = next((m for m, pid in camp.played_by.items() if pid == player_id), player_id)
    m = state.cast.get(mid)
    return m.display_name if m is not None else ""


def _timeline(state: WorldState, world: World, player: PlayerCharacter, templates: Dict[str, Template],
              secrets: bool) -> dict:
    if secrets:
        return {"on": state.on, "events": timeline.whole(world.timeline, state), "left_out": 0}
    first = state.player()
    events = timeline.told(world.timeline, state, first.id if first else "", templates, player)
    return {"on": state.on, "events": events, "left_out": len(timeline.ordered(world.timeline)) - len(events)}


def export(camp: Campaign, state: WorldState, events: List[Event], world: World, player: PlayerCharacter,
           scenario: Optional[Scenario], templates: Dict[str, Template], lore: List[LoreEntry],
           secrets: bool = False) -> dict:
    member_templates = {mid: templates[m.template_id] for mid, m in state.cast.items() if m.template_id in templates}
    members = []
    for m in state.cast.values():
        t = templates.get(m.template_id) if m.template_id else None
        members.append({
            "id": m.id, "display_name": m.display_name, "aliases": m.aliases, "tier": m.tier, "role": m.role,
            "status": m.status, "presence": m.presence, "pinned": m.pinned, "profile": m.profile,
            "notes": m.notes,
            "card": {"id": m.template_id, "name": t.name if t else ""} if m.template_id else None,
            "history": [h.model_dump() for h in m.history],
            "remembers": [n.model_dump(include={"text", "event_ids", "salience"})
                          for n in state.memories.get(m.id, [])],
        })
    facts = []
    for e in lore:
        known = knowledge.player_knows(e, state, player, member_templates)
        if not (secrets or known):
            continue
        who = knowledge.knowers(e, state, member_templates, player)
        facts.append({"id": e.id, "title": e.name or e.id, "content": e.content, "visibility": e.visibility,
                      "known_by": ["*"] if knowledge.EVERYONE in who else sorted(w for w in who if w in state.cast),
                      "discovered": e.id in state.discovered_secret_ids,
                      **({"guarded": True, "cover": e.cover} if e.guarded else {})})
    kept = events if secrets else [e for e in events if e.type in PLAYER_EVENTS]
    return {
        "spec": SPEC, "spec_version": SPEC_VERSION, "exported_at": datetime.now().isoformat(),
        "campaign": {"id": camp.id, "name": camp.name, "world": {"id": world.id, "name": world.name},
                     "scenario": {"id": scenario.id, "name": scenario.name} if scenario else None,
                     "persona": {"id": player.id, "name": player.name},
                     # every player character, with several (#6); a one-player export is as before
                     **({"personas": [{"id": pid, "name": _pc_name(camp, state, pid, player)}
                                      for pid in camp.player_ids]} if len(camp.player_ids) > 1 else {}),
                     "state_revision": state.state_revision, "branched_from": camp.branched_from},
        "scene": {"number": state.scene, "location": state.location, "date": state.date, "on": state.on},
        "members": members,
        "edges": [e.model_dump() for e in state.edges],
        "facts": facts,
        "suggestions": [s.model_dump(exclude={"at"}) for s in state.suggestions],
        **({"timeline": _timeline(state, world, player, templates, secrets)} if state.on else {}),
        "summary": {"text": state.session_summary, "through_seq": state.summary_through},
        "events": [_player_safe(e.model_dump(include={"id", "seq", "revision", "type", "source", "world_time",
                                                      "participants", "payload", "timestamp"}), secrets)
                   for e in kept],
        "secrets_included": bool(secrets),
    }
