"""An era's timeline (WORLD_ERAS_PLAN.md D-2, S-4): events that happen on their day unless the story changed them.

The events are written in the world and the story (`World.timeline`, `Scenario.timeline`; campaign/layers.py puts
them together). What became of one in a campaign is a mark in its state, `WorldState.timeline`, so a rollback or a
branch keeps the marks of its revision. Code marks an event as happened when its day has passed; a coming one is the
narrator's alone, and those in its `access` (D-11).
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Tuple

from campaign import calendar, knowledge
from campaign.models import Event, EventMark, LoreEntry, PlayerCharacter, Template, TimelineEvent, WorldState

log = logging.getLogger("campaign.timeline")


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


def ahead(events: List[TimelineEvent], state: WorldState, viewer: str, templates: Dict[str, Template],
          pc: Optional[PlayerCharacter]) -> List[dict]:
    """What isn't over yet and the player's character was told of beforehand, as it was to go: a mark on it is the
    storyteller's to keep. `templates` by template id."""
    mine = {mid: templates[m.template_id] for mid, m in state.cast.items() if m.template_id in templates}
    return [{"id": e.id, "name": e.name, "on": e.on, "until": e.until, "text": e.what} for e in ordered(events)
            if state.on and not passed(e, state)
            and knowledge.knows(as_lore(e, state).model_copy(update={"visibility": "restricted"}), state, viewer, mine, pc)]


def whole(events: List[TimelineEvent], state: WorldState) -> List[dict]:
    """Every event, the author's and the GM's: with what is to come."""
    return [{**row(e, state), "what": e.what, "access": e.access, "after": e.after, "depends_on": e.depends_on,
             "passed": passed(e, state)} for e in ordered(events)]


COMING_PLANNED = 5


def to_plan_with(events: List[TimelineEvent], state: WorldState) -> List[TimelineEvent]:
    """The next events the storyteller may build on. One the story has already changed or prevented is settled."""
    return [e for e in ordered(events) if state.on and e.on > state.on and e.id not in state.timeline][:COMING_PLANNED]


def named(e: TimelineEvent, line: str) -> bool:
    """Whether a line speaks of the event: every telling word of its name is in it, in some form ("inspectors")."""
    name = _stems(e.name)
    return bool(name) and name <= _stems(line)


def shared(e: TimelineEvent, line: str) -> set:
    """The telling words of what happens, beyond its name, that a line has too."""
    return (_stems(e.what) - _stems(e.name)) & _stems(line)


def _stems(s: str) -> set:
    return {w[:6].rstrip("s") for w in _words(s)}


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
        names = ", ".join(sorted(state.cast[x].display_name for x in who if x in state.cast))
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


# --------------------------------------------------------------------------
# What the story changes of what is coming (S-6): asked when a scene has ended, and code checks the evidence
# --------------------------------------------------------------------------
JUDGE_DAYS, JUDGE_MOST = 90, 3
JUDGE_CHARS = 9000
JUDGE_MAX_TOKENS = 200
JUDGE_PROMPT = """You keep track of what is going to happen in a role-playing story. An event is planned for later. Read the scene that has just been played, then say whether it changed that event.

The scene, on {today}:
{scene}

The event, on {day}:
{name}: {what}

Answer "prevented" if something that happened in the scene makes the event impossible: what it needs is gone or destroyed, or it was called off by someone who can.
Answer "changed" if it will still happen, but the scene has settled that it goes differently: another place, another time, another person, another outcome.
Answer "still" otherwise. Talking about the event, fearing it, warning of it, or meaning to stop it changes nothing yet. When you are not sure, answer "still".

Answer with JSON only:
{{"why": "a few words", "answer": "still, changed or prevented", "quote": "if not still: one sentence copied exactly from the scene that shows it", "note": "if not still: how the event goes now, or why it won't happen, in one sentence of at most 25 words"}}"""

_COMMON = frozenset("the and for from with that this their first last great grand day night new old".split())


def _words(s: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 3 and w not in _COMMON}


def touched(events: List[TimelineEvent], state: WorldState, scene: str) -> List[TimelineEvent]:
    """The coming events a scene may have changed, likeliest first: it says something of the event's name, or someone
    named in the event is in it, or an event this one depends on has gone otherwise. One that has a mark is settled."""
    said, scored = _words(scene), []
    people = {w for m in state.cast.values() if m.role != "player" for w in _words(m.display_name)} & said
    for e in ordered(events):
        if e.id in state.timeline or passed(e, state) or days_until(e, state) > JUDGE_DAYS:
            continue
        off = any((mark := state.timeline.get(d)) and mark.status != "happened" for d in e.depends_on)
        score = 4 * off + 2 * len(_words(e.name) & said) + len(_words(e.name + " " + e.what) & people)
        if score:
            scored.append((-score, e.on, e))
    return [e for _, _, e in sorted(scored, key=lambda x: x[:2])]


async def judge(model, e: TimelineEvent, scene: str, today: str) -> Tuple[str, str]:
    """(still | changed | prevented, the note). Anything unclear, or without a sentence of the scene to show it, is
    `still`: an event that happens when it shouldn't is put right by hand, but a lost one is never noticed (D-10)."""
    from campaign import story
    from campaign.state import parse
    answer, _ = await model.generate_answer_full(JUDGE_PROMPT.format(
        scene=scene, today=calendar.day_name(today), day=calendar.day_name(e.on), name=e.name or "An event", what=e.what),
        {"max_length": JUDGE_MAX_TOKENS, "temperature": 0.2, "top_p": 0.9, "rep_pen": 1.0})
    got = parse(answer) or {}
    said = str(got.get("answer") or "").strip().lower()
    note, quote = " ".join(str(got.get("note") or "").split())[:200], str(got.get("quote") or "")
    if said not in ("changed", "prevented") or not note or not story.quoted(quote, scene):
        return "still", ""
    return said, note


async def work(tenant, model, campaign_id: str) -> None:
    """The timeline's part of a campaign's memory job: the oldest ended scene not looked at yet. A failure is its
    own, and is tried again after a later turn."""
    from campaign import memory, service                   # service imports the narrator, which reads this module
    from campaign.story import store
    try:
        p = await asyncio.to_thread(service.load, tenant, campaign_id)
        rec = next((r for r in p.state.scene_records if r.through_seq > p.state.timeline_through), None)
        if not p.state.on or rec is None:
            return
        events = await asyncio.to_thread(tenant.campaigns.read_timeline, campaign_id)
        turns = [e for e in events if e.type in ("player_action", "narration") and rec.from_seq <= e.seq <= rec.through_seq]
        scene = memory.render(turns, p.state, p.player.name or "the player")[-JUDGE_CHARS:] or rec.text
        asked: set = set()

        def present(st: WorldState) -> bool:               # the scene wasn't undone meanwhile
            return any(r.event_id == rec.event_id for r in st.scene_records)

        while len(asked) < JUDGE_MOST:
            e = next((e for e in touched(p.world.timeline, p.state, scene) if e.id not in asked), None)
            if e is None:
                break
            asked.add(e.id)
            off = [f"{d.name}: {text(d, p.state)}" for d in p.world.timeline if d.id in e.depends_on
                   and (m := p.state.timeline.get(d.id)) and m.status != "happened"]
            status, note = await judge(model, e, "\n".join([scene, *off]), p.state.on)
            if status == "still":
                continue

            def change(st: WorldState, _: List[Event]) -> bool:
                if not present(st) or e.id in st.timeline:         # settled by the player, or by its day
                    return False
                st.timeline[e.id] = EventMark(status=status, note=note, on=st.on, seq=rec.through_seq, by="story")
                return True
            if await store(tenant, campaign_id, _judged(rec, e.id), change) is not None:
                p = await asyncio.to_thread(service.load, tenant, campaign_id)

        def through(st: WorldState, _: List[Event]) -> bool:
            if not present(st) or st.timeline_through >= rec.through_seq:
                return False
            st.timeline_through = rec.through_seq
            return True
        await store(tenant, campaign_id, _judged(rec), through)
    except Exception:                                      # noqa: BLE001 - best-effort
        log.exception("campaign %s: the timeline's job failed", campaign_id)


def _judged(rec, event_id: str = "") -> Event:
    return Event(type="timeline_judged", source="model", payload={"scene": rec.scene, **({"event_id": event_id} if event_id else {})})
