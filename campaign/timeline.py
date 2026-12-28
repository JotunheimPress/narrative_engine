"""An era's timeline (WORLD_ERAS_PLAN.md D-2, S-4): events that happen on their day unless the story changed them.

The events are written in the world and the story (`World.timeline`, `Scenario.timeline`; campaign/layers.py puts
them together). What became of one in a campaign is a mark in its state, `WorldState.timeline`, so a rollback or a
branch keeps the marks of its revision. Code marks an event as happened when its day has passed; a coming one is the
narrator's alone, and those in its `access` (D-11).
"""
from __future__ import annotations

from datetime import date
from typing import Dict, List, Optional

from campaign import knowledge
from campaign.models import EventMark, LoreEntry, PlayerCharacter, Template, TimelineEvent, WorldState


def end(e: TimelineEvent) -> str:
    return max(e.until, e.on)


def ordered(events: List[TimelineEvent]) -> List[TimelineEvent]:
    return sorted((e for e in events if e.enabled), key=lambda e: (e.on, end(e)))


def passed(e: TimelineEvent, state: WorldState) -> bool:
    return bool(state.on) and end(e) < state.on


def settle(state: WorldState, events: List[TimelineEvent]) -> List[str]:
    """Mark what has happened by the campaign's day, in order. Returns the ids newly marked. A mark the story or the
    player made stays; the day's own go again when the day is set back."""
    new = []
    for e in ordered(events):
        mark = state.timeline.get(e.id)
        if passed(e, state):
            if mark is None:
                state.timeline[e.id] = EventMark(status="happened", on=e.on, by="date")
                new.append(e.id)
        elif mark is not None and mark.by == "date":
            del state.timeline[e.id]
    return new


def as_lore(e: TimelineEvent, state: WorldState) -> LoreEntry:
    """An event that has passed, as the fact it now is: who knows it goes by the rules of lore."""
    by_template = {m.template_id: mid for mid, m in state.cast.items() if m.template_id}
    return LoreEntry(id=e.id, name=e.name, content=text(e, state), visibility=e.after,
                     access=[by_template.get(a, a) for a in e.access])


def text(e: TimelineEvent, state: WorldState) -> str:
    """How it went in this campaign: as written, or as the story changed it."""
    mark = state.timeline.get(e.id)
    if mark is not None and mark.status == "prevented":
        return f"It didn't happen. {mark.note}".strip()
    return mark.note if mark is not None and mark.status == "changed" and mark.note else e.what


def row(e: TimelineEvent, state: WorldState) -> dict:
    mark = state.timeline.get(e.id)
    return {"id": e.id, "name": e.name, "on": e.on, "until": e.until, "text": text(e, state),
            "status": mark.status if mark else "", "note": mark.note if mark else "", "by": mark.by if mark else ""}


def told(events: List[TimelineEvent], state: WorldState, viewer: str, templates: Dict[str, Template],
         pc: Optional[PlayerCharacter]) -> List[dict]:
    """What a player's character may know of the timeline: events whose day has passed. How many are to come isn't
    said, since that would give them away (D-10). `templates` by template id."""
    mine = {mid: templates[m.template_id] for mid, m in state.cast.items() if m.template_id in templates}
    return [row(e, state) for e in ordered(events)
            if passed(e, state) and knowledge.knows(as_lore(e, state), state, viewer, mine, pc)]


def whole(events: List[TimelineEvent], state: WorldState) -> List[dict]:
    """Every event, the author's and the GM's: with what is to come."""
    return [{**row(e, state), "what": e.what, "access": e.access, "after": e.after, "depends_on": e.depends_on,
             "passed": passed(e, state)} for e in ordered(events)]


def days_until(e: TimelineEvent, state: WorldState) -> int:
    return (date.fromisoformat(e.on) - date.fromisoformat(state.on)).days
