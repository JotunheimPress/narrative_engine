"""An era's timeline (WORLD_ERAS_PLAN.md D-2, S-4): events that happen on their day unless the story changed them.

The events are written in the world and the story (`World.timeline`, `Scenario.timeline`; campaign/layers.py puts
them together). What became of one in a campaign is a mark in its state, `WorldState.timeline`, so a rollback or a
branch keeps the marks of its revision. Code marks an event as happened when its day has passed; a coming one is the
narrator's alone, and those in its `access` (D-11).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional

from campaign import calendar, knowledge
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


# --------------------------------------------------------------------------
# What a turn's prompt gets of it (S-5)
# --------------------------------------------------------------------------
LAYER_CHARS = 1200
COMING_DAYS, COMING_MOST = 14, 3
PAST_DAYS, PAST_MOST = 30, 5
# The model may know a famous story from its training, and have someone mention what comes later in it (D-11).
NO_FUTURE = ("Nobody in the story knows anything of what happens after today. If you know this world from books or "
             "films, what comes later there has not happened: no one mentions it, hints at it or acts on it.")


def knowers(e: TimelineEvent, state: WorldState, templates: Dict[str, Template]) -> set:
    """Member ids who know of an event, or {EVERYONE}. Before it has passed only those told of it: what everyone
    will know tomorrow may still be a surprise tonight. `templates` by member id."""
    entry = as_lore(e, state)
    if not passed(e, state):
        entry = entry.model_copy(update={"visibility": "restricted"})
    return knowledge.knowers(entry, state, templates)


def facts(events: List[TimelineEvent], state: WorldState) -> List[LoreEntry]:
    """The events that have passed, as lore. A prevented one is nobody's fact: it never was."""
    return [as_lore(e, state) for e in ordered(events) if passed(e, state)
            and not ((mark := state.timeline.get(e.id)) and mark.status == "prevented")] if state.on else []


@dataclass
class Shown:
    today: List[str] = field(default_factory=list)
    past: List[str] = field(default_factory=list)          # newest first
    coming: List[str] = field(default_factory=list)        # soonest first
    past_ids: List[str] = field(default_factory=list)

    def chars(self) -> int:
        return sum(len(x) + 1 for x in self.today + self.past + self.coming)


def _line(e: TimelineEvent, state: WorldState, when: str, chars: int, who: str = "") -> str:
    words = text(e, state)
    if len(words) > chars:
        words = words[:chars].rsplit(" ", 1)[0] + " …"
    return f"- {when}{e.name or 'Something'}: {words}{who}"


def _far(days: int) -> str:
    return "tomorrow" if days == 1 else f"in {days} days"


def shown(events: List[TimelineEvent], state: WorldState, templates: Dict[str, Template], member: str = "") -> Shown:
    """The events near today, for the narrator, or only those that `member` knows of. Within LAYER_CHARS: the
    oldest past ones go first, then the farthest to come."""
    out = Shown()
    if not state.on:
        return out
    for e in ordered(events):
        mark = state.timeline.get(e.id)
        off = mark is not None and mark.status == "prevented"
        who = knowers(e, state, templates)
        if member and (off or not (knowledge.EVERYONE in who or member in who)):
            continue
        names = ", ".join(state.cast[x].display_name for x in sorted(who) if x in state.cast)
        known = "" if member or knowledge.EVERYONE in who else f" (Known to {names}.)" if names else " (Known to no one.)"
        if passed(e, state):
            if (date.fromisoformat(state.on) - date.fromisoformat(end(e))).days <= PAST_DAYS:
                out.past.insert(0, _line(e, state, calendar.day_name(e.on) + ", ", 220, known))
                out.past_ids.insert(0, e.id)
        elif e.on <= state.on:
            out.today.append(_line(e, state, "", 420, known))
        elif (days := days_until(e, state)) <= COMING_DAYS and len(out.coming) < COMING_MOST:
            out.coming.append(_line(e, state, _far(days) + ", ", 220, known))
    del out.past[PAST_MOST:], out.past_ids[PAST_MOST:]
    room = LAYER_CHARS - 420                               # the headings and NO_FUTURE are the layer's too
    while out.chars() > room and (out.past or out.coming or len(out.today) > 1):
        if out.past:
            out.past.pop(), out.past_ids.pop()
        else:
            (out.coming or out.today).pop()
    return out


def coming_text(s: Shown) -> str:
    return ("Still to come. Only you know: never state it. At most let a small sign show, and nobody understands it:\n"
            + "\n".join(s.coming)) if s.coming else ""


def layer(s: Shown, member_name: str = "") -> str:
    """The layer's text: today, what has happened, what is coming, and that nobody knows more."""
    parts = []
    if s.today:
        parts.append("Today:\n" + "\n".join(s.today))
    if s.past:
        parts.append("Lately:\n" + "\n".join(s.past))
    if s.coming:
        parts.append(f"{member_name} knows this is to come:\n" + "\n".join(s.coming) if member_name else coming_text(s))
    return "\n\n".join(parts + [NO_FUTURE])
