"""The storyteller: Dan Harmon's story circle in campaigns (STORY_CIRCLE_PLAN.md).

A circle is eight beats: You, Need, Go, Search, Find, Take, Return, Change. The main one carries the whole
playthrough, and smaller ones make episodes inside it. A beat is pressure on the world, never an outcome or a
player's choice (D-7). Code owns progress; the model only fills in words (D-5). The names and their order are
rhapsode's (`rhapsode/beats.py`, held to them by a test); its quests, verbs and store are not used here (D-6).
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from campaign import calendar, minors, ratings, timeline as era
from campaign.models import Event, StoryBeat, StoryCircle, TimelineEvent, WorldState
from campaign.ports import RevisionClash, Tenant

log = logging.getLogger("campaign.story")


@dataclass(frozen=True)
class Beat:
    n: int
    name: str
    job: str                             # what the beat does, for the planner and as the plan when there is none


BEATS = (
    Beat(1, "You", "Show {who}'s ordinary life and what they hold on to, with a first hint of what is wrong with it."),
    Beat(2, "Need", "Something makes what {who} lacks impossible to ignore, and staying as they are begins to cost."),
    Beat(3, "Go", "A way out of the familiar opens for {who}, and the way back starts to close."),
    Beat(4, "Search", "The unfamiliar tests {who}: old habits fail, and allies and rivals show themselves."),
    Beat(5, "Find", "What {who} wanted comes within reach, and it looks like victory."),
    Beat(6, "Take", "What {who} found has a price, and it falls on something that matters more than they knew."),
    Beat(7, "Return", "{who} is drawn back to where this began, and it no longer looks the same."),
    Beat(8, "Change", "The old trouble comes round again, and it shows how {who} is different now."),
)


def beat(n: int) -> Beat:
    return BEATS[n - 1]


def main(state: WorldState) -> Optional[StoryCircle]:
    return next((c for c in state.circles if c.kind == "main"), None)


def active(state: WorldState, kind: str = "") -> List[StoryCircle]:
    return [c for c in state.circles if c.status == "active" and (not kind or c.kind == kind)]


# --------------------------------------------------------------------------
# Planning (S-2): one call, checked by code, repaired twice, with the table's own words as the last resort
# --------------------------------------------------------------------------
PARTY = "party"
REPAIRS = 2
INTENT_WORDS = 40
PLAN_MAX_TOKENS = 900
UNDER_WAY = 12                           # turns after which a new plan starts from where the story is
START_MAX = 4                            # and no further on than Search, so there is a story still to tell

PLAN_PROMPT = """You plan the shape of a role-playing story with Dan Harmon's story circle. The narrator will use your plan, and the player never sees it.

{about}

{frame}

The eight beats:
{beats}

Rules:
- One sentence for each beat, at most 30 words, about this story's own people, places and troubles.
- A beat says what the world brings to {pc}: an offer, a loss, a visitor, a deadline, a cost. It never says what {pc} does, decides, says, learns or feels: the player decides that. So the one who acts in each sentence is someone or something else. Not "{pc} finds the letter", but "A letter turns up in {pc}'s room".
- {span}
- Every beat follows from the one before. "Find" gives {who} what they want. "Take" makes them pay for it. "Change" shows whether the need was met.
- Use only names that appear above. Invent no new people or places by name.

Answer with JSON only:
{shape}"""

# How much of a story the eight beats cover: without it a plan retold the scene it was shown, moment by moment.
SPAN = {
    "main": "Together the beats are the whole story, over weeks and many scenes. Each is a turning point that changes "
            "how things stand for {pc}, not a moment in the present scene.",
    "episode": "Together the beats are one small story, over a few scenes. Each changes something; none only sets a mood.",
}

# From nobody's story here. An answer that hands one back hasn't thought about this character.
EXAMPLES = ("to be trusted with something", "to stop running from the brother they robbed")

NEW = """{who} wants something, and needs something else. The want is what they chase; the need is what would really change things for them, and they don't see it yet. The two pull against each other: the way they chase the want is what keeps them from the need.
The need is about {who} as a person, not about the mystery: something to let in, let go of or stop doing. In other stories, a thief who wants one last haul needs {examples}; find what is true of {who}, in your own words. Never "to understand the secret" or "to find out what happened".
{given}"""

EPISODE = """Plan a small story inside the bigger one, to be told in a few scenes. It grows from one of these; choose the one that fits best now:
{seeds}

The trouble belongs to the person named there. They want something, and need something else that they don't see: something to let in, let go of or stop doing, never "to understand" or "to find out". {pc} is the one who gets drawn in, and who goes where they can't or won't.
The bigger story is now at this point, and the small one may push it on: {main}"""

GOING_ON = """The story is already under way. Say in "now" which beat it is in ({low} to {high}). For the beats before that one, write what has already happened; from that one on, plan."""

AGAIN = """This story's plan no longer fits, because the player took it elsewhere. Plan it again from beat {n}, from where the story is now.
{who} wants: {want}
{who} needs, and doesn't see it: {need}
What has been told so far:
{told}
Why the old plan no longer fits: {why}"""


# Era events (S-6). The calendar keeps its days; a beat is what one of them means in this story (D-4).
CALENDAR = """What is coming, whatever anyone does. Nobody in the story knows of it yet:
{events}
If one of these can be a turning point of this story, build one beat on it: that beat says what it brings to {pc}. The beats before it lead there and don't mention it. It comes on its own day, never early and never late. Give its number in "event" and the number of its beat in "event_beat". If none fits, both are 0."""
GONE = "What won't happen in this story after all, so no beat may have it happen: {names}."
_MOVED = re.compile(r"\b(?:early|earlier|ahead of (?:time|schedule)|brought forward|postponed|delayed|too soon)\b", re.I)
_OFF = re.compile(r"\b(?:called off|cancel\w*|abandon\w*|scrapped|won['\u2019]t|not|never|no|without|instead of|lost)\b", re.I)


@dataclass
class Dates:
    """The era events a plan is made beside: those it may build on, and those the story has prevented."""
    coming: List[TimelineEvent]
    gone: List[TimelineEvent]
    known: str                           # what the planner read besides, plain: a name in it gives nothing away
    text: str = ""

    def about(self, e: TimelineEvent, line: str) -> bool:
        """Whether a line has the event in it. A name the story already uses (a fair everyone waits for, a disaster of
        the same name long ago) isn't enough: the line must share something of what happens too."""
        if not era.named(e, line):
            return False
        return f" {_plain(e.name).removeprefix('the ')} " not in f" {self.known} " or len(era.shared(e, line)) >= 2

    def ties(self, lines: List[str], first: int, raw: dict) -> List[Optional[TimelineEvent]]:
        """The event each line is built on: the one the plan names, if its line is about it at all, and any other that
        gives a coming event away, which would else be pressed for before its day."""
        n, i, out = raw.get("event_beat"), raw.get("event"), []
        for at, line in enumerate(lines, first):
            e = next((e for e in self.coming if self.about(e, line)), None)
            if e is None and at == n and isinstance(i, int) and 1 <= i <= len(self.coming):
                x = self.coming[i - 1]
                e = x if era.named(x, line) or era.shared(x, line) else None
            out.append(e)
        return out

    def check(self, lines: List[str], first: int, raw: dict) -> dict:
        """Why lines can't stand beside the calendar, by index."""
        bad, last = {}, None
        for i, (line, e) in enumerate(zip(lines, self.ties(lines, first, raw))):
            off = next((x for x in self.gone if self.about(x, line)), None)
            moved = next((x for x in self.coming if era.named(x, line)), None) if _MOVED.search(line) else None
            if off is not None and not _OFF.search(line):
                bad[i] = f"is about {off.name}, which won't happen in this story; make it something else"
            elif moved is not None:
                bad[i] = f"moves {moved.name}, whose day is fixed; it comes neither early nor late"
            elif e is not None and last is not None and e.on < last.on:
                bad[i] = f"is about {e.name}, which comes before {last.name}, and that is in an earlier beat; keep the order of their days"
            elif e is not None:
                last = e
        return bad


def _calendar(p, name: str, known: str) -> Dates:
    coming = era.to_plan_with(p.world.timeline, p.state)
    gone = [e for e in era.ordered(p.world.timeline) if e.id in p.state.timeline and p.state.timeline[e.id].status == "prevented"]
    lines = "\n".join(f"{i}. {calendar.day_name(e.on)}, in {era.days_until(e, p.state)} days: {e.name}: {_clip(e.what, 220)}"
                      for i, e in enumerate(coming, 1))
    text = "\n\n" + CALENDAR.format(events=lines, pc=name) if coming else ""
    if gone:
        text += "\n\n" + GONE.format(names=", ".join(e.name for e in gone[-era.COMING_PLANNED:]))
    return Dates(coming, gone, _plain(known), text)


def _tie(beats: List[StoryBeat], first: int, dates: Dates, raw: dict) -> None:
    for b, e in zip(beats[first - 1:], dates.ties([b.intent for b in beats[first - 1:]], first, raw)):
        b.event_id = e.id if e is not None else ""


@dataclass
class Plan:
    want: str
    need: str
    beats: List[str]                     # the beats asked for, in order
    now: int = 1
    plain: int = 0                       # how many are the table's own words
    raw: dict = field(default_factory=dict)   # the answer as read, for what else was asked
    tries: int = 1


def who(p, circle: Optional[StoryCircle] = None) -> str:
    """Whose circle it is, by name: the player character, the players together, or a cast member."""
    if circle is not None and circle.owner in p.state.cast and p.state.cast[circle.owner].role != "player":
        return p.state.cast[circle.owner].display_name
    names = [m.display_name for m in p.state.players()] or [p.player.name or "the player"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _clip(text: str, chars: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= chars else text[:chars].rsplit(" ", 1)[0] + " …"


def turns(events: List[Event], since: int = 0) -> List[Event]:
    """The turns told after event `since`: one for each narration of the model's or the GM's."""
    return [e for e in events if e.type == "narration" and e.source in ("model", "gm") and e.seq > since]


def about(p, events: List[Event]) -> str:
    """What the planner reads: the world, the premise, the player's character, the people and the story so far."""
    from campaign import memory, narrator
    parts = [f"The world: {p.world.name}. {_clip(p.world.description, 900)}"]
    if p.scenario is not None:
        parts.append("The story: " + _clip(" ".join(x for x in (p.scenario.name + ".", p.scenario.description,
                                                                p.scenario.premise) if x), 1200))
        if p.scenario.story.question:
            parts.append(f"The question it asks: {p.scenario.story.question}")
    for pc in p.pcs():
        parts.append(f"The player's character, {pc.name}: " + _clip(" ".join(x for x in (
            pc.description, pc.background, pc.personality, pc.family) if x), 1200))
    people = []
    for m in p.state.cast.values():
        if m.role == "player" or m.status != "active" or m.tier not in ("core", "side"):
            continue
        t = p.templates.get(m.template_id)
        line = narrator._first_sentence(t.description if t else m.profile)
        people.append(f"- {m.display_name}: {line}" + (f" Wants: {'; '.join(t.goals[:3])}" if t and t.goals else ""))
    if people:
        parts.append("People:\n" + "\n".join(people[:14]))
    lore = sorted((e for e in [*p.world.lore, *(p.scenario.lore if p.scenario else [])] if e.enabled and e.content),
                  key=lambda e: -e.priority)[:10]
    if lore:
        parts.append("Worth knowing:\n" + "\n".join(f"- {e.name}: {_clip(e.content, 200)}" for e in lore))
    if p.state.session_summary:
        parts.append("The story so far:\n" + p.state.session_summary[-2500:])
    told = [e for e in events if e.type in ("player_action", "narration") and e.payload.get("text")]
    if told:
        parts.append("The latest of it:\n" + memory.render(told, p.state, who(p))[-3500:])
    return "\n\n".join(parts)


# A clause with the player's character as the one who acts: "Wren finds the map", "and Wren quietly leaves".
# Things may happen to them ("Wren is offered a bed"), and they may be anyone's object ("Mara offers Wren a bed").
_CLAUSE = r"(?:^|[.!?;:,\u2014\u2013-]\s*|\b(?i:and|as|while|when|where|but|until|after|before|if|because|that|so|once)\s+)"
_HAPPENS = r"(?!(?:is|was|has|gets|lacks|receives|loses|remains|hears|sees)\b)"
_CHOICE = (r"(?:decides?|chooses?|feels?|reali[sz]es?|admits?|agrees?|vows?|understands?|"
           r"(?:must|will|can|should)\s+(?:decide|choose))\b")
# A need that only names the plot ("to understand the lantern debt") pulls against nothing.
_PLOT = re.compile(r"(?:to\s+)?(?:\w+ly\s+)?(?:understand|learn|discover|find|uncover|solve|know|complete|map|win|get|prove)\b", re.I)
_PRONOUN = re.compile(rf"{_CLAUSE}((?:(?:she|he)\s+(?:\w+ly\s+)?{_HAPPENS}[a-z]+s|they\s+(?:\w+ly\s+)?"
                      r"(?!(?:are|were|had|have|get|lack|receive|lose|remain|hear|see|can|could|must|may|might|will|would|once)\b)"
                      r"[a-z]+))\b(?!['\u2019])")
_NAME = re.compile(r"\b[A-Z][\w'\u2019-]*[a-z]\b")


def check_line(line: str, player_names: List[str], known: str) -> str:
    """Why a beat's line can't be used, or "". `known`: every word the planner was shown, lowercase."""
    if not line:
        return "is empty"
    if len(line.split()) > INTENT_WORDS:
        return f"is {len(line.split())} words long; write at most 30"
    for name in player_names:
        n = re.escape(name)
        m = (re.search(rf"{_CLAUSE}({n}\s+(?:\w+ly\s+)?{_HAPPENS}[a-z]+s)\b(?!\s*['\u2019])", line)
             or re.search(rf"\b({n}\s+(?:\w+ly\s+)?(?:{_CHOICE}|(?:doesn|won)['\u2019]t\b))", line))
        if m:
            return (f'acts for the player ("{m.group(1)}"); make someone or something else the one who acts, '
                    f"and leave what {name} does open")
    if m := re.search(r"(?:^|[.!?;:\u2014]\s*)(You\s+\w+)|\b(you\s+(?:\w+ly\s+)?(?:grab|realize|realise|decide|choose|walk|go|"
                      r"feel|find|take|understand|demand|learn))\b", line):
        return f'speaks to the player ("{m.group(1) or m.group(2)}"); write about {(player_names or ["them"])[0]} by name, and never what they do'
    for m in _PRONOUN.finditer(line):                       # "…, and they greet them": who, by the name last said
        names = [x for x in _NAME.findall(line[:m.start(1)]) if re.sub(r"['\u2019]s$", "", x).lower() in known]
        if names and re.sub(r"['\u2019]s$", "", names[-1]) in {w for x in player_names for w in x.split()}:
            return (f'acts for the player ("{m.group(1)}"); make someone or something else the one who acts, '
                    f"and leave what {player_names[0]} does open")
    body = re.sub(r"(^|[.!?:;]\s+|[\"\u201c])[A-Z]", lambda m: m.group(0).lower(), line)    # a sentence's first word
    new = [w for w in _NAME.findall(body) if re.sub(r"['\u2019]s$", "", w).lower() not in known]
    if new:
        return f"uses a name the story doesn't have: {', '.join(dict.fromkeys(new))}"
    return ""


def _words_of(text: str) -> frozenset:
    return frozenset(re.sub(r"['\u2019]s$", "", w).lower() for w in re.findall(r"[\w'\u2019-]+", text))


def _minors(p) -> str:
    """The rule for everyone in the story who is under 18, or looks it, last in what plans it (minors.py),
    after the campaign's own content rating."""
    from campaign import narrator
    rule = minors.rule([pc.name for pc in p.players.values() if minors.player(pc)]
                       + [m.display_name for m in p.state.cast.values()
                          if m.role != "player" and m.status == "active" and narrator.member_minor(m, p.templates)])
    rated = ratings.rule(p.scenario.content_rating if p.scenario else "", bool(rule))
    return "".join(f"\n\n[{r}]" for r in (rated, rule) if r)


async def _ask(model, prompt: str, first: int, names: List[str], known: frozenset, name: str,
               want: str = "", need: str = "", span: Tuple[int, int] = (1, 1), fixed: bool = False,
               dates: Optional[Dates] = None) -> Plan:
    """Ask for beats `first`..8. Each problem goes back to the model, twice; a line that still can't be used is
    the table's own. `want` and `need` given are kept as they are."""
    from campaign.state import parse
    count, best, problems, usable = 9 - first, None, [], {}
    for attempt in range(1 + REPAIRS):
        ask = prompt if not problems else minors.keep_last(
            prompt, "Your last answer had these problems. Answer again, whole, with them put right:\n"
            + "\n".join(f"- {x}" for x in problems))
        text, _ = await model.generate_answer_full(ask, {"max_length": PLAN_MAX_TOKENS, "temperature": 0.8,
                                                         "top_p": 0.95, "rep_pen": 1.05})
        got = parse(text) or {}
        raw = got.get("beats") if isinstance(got.get("beats"), list) else []
        lines = [" ".join(str(x.get("intent", "") if isinstance(x, dict) else x).split()) for x in raw][:count]
        lines = [re.sub(r"^(?:\d+[.):]\s*)?(?:" + "|".join(b.name for b in BEATS) + r")\s*[:\u2013\u2014\u2026-]\s*", "", x)
                 for x in lines] + [""] * (count - len(lines))
        bad = {i: why for i, x in enumerate(lines) if (why := check_line(x, names, known))}
        if dates is not None:
            bad = {**dates.check(lines, first, got), **bad}
        usable.update({i: x for i, x in enumerate(lines) if i not in bad})
        problems = [f"beat {first + i} {why}" for i, why in bad.items()]
        w = want or _clip(str(got.get("want") or ""), 300)
        n = need or _clip(str(got.get("need") or ""), 300)
        if not fixed and (not w or not n or w.lower() == n.lower()):
            problems.append("the want and the need must both be there, and differ")
        elif not fixed and not need and _PLOT.match(n):
            problems.append(f'the need "{n}" is about the mystery; say what they must let in, let go of or stop doing')
        elif not fixed and not need and _plain(n) in {_plain(x) for x in EXAMPLES}:
            problems.append(f'the need "{n}" is the example\'s; say what is true of {name}')
        now = got.get("now") if isinstance(got.get("now"), int) else span[0]
        # A line from an earlier answer to the same question fits better than the table's words.
        plan = Plan(w, n, [x if i not in bad else usable.get(i) or beat(first + i).job.format(who=name)
                           for i, x in enumerate(lines)],
                    min(max(now, span[0]), span[1]), len(bad.keys() - usable.keys()), got, attempt + 1)
        if best is None or plan.plain <= best.plain:       # a later answer is the better one, all else equal
            best = plan
        if not problems:
            break
    best.tries = attempt + 1
    return best


def _table(name: str) -> str:
    return "\n".join(f"{b.n}. {b.name}: {b.job.format(who=name)}" for b in BEATS)


async def plan(p, model, events: List[Event]) -> StoryCircle:
    """The main circle of a playthrough: the player character's (D-2), or the players' together."""
    name, told = who(p), turns(events)
    opts, sc = p.campaign.options, p.scenario.story if p.scenario is not None else None
    want = opts.story_want or (sc.want if sc else "")
    need = sc.need if sc else ""
    under_way = len(told) >= UNDER_WAY
    text = about(p, events)
    frame = NEW.format(who=name, examples='"' + '" or "'.join(EXAMPLES) + '"', given="\n".join(x for x in (
        f"The want is settled: {want}" if want else "", f"The need is settled: {need}" if need else "") if x))
    if under_way:
        frame += "\n" + GOING_ON.format(low=1, high=START_MAX)
    dates = _calendar(p, name, text)
    text += dates.text
    shape = ('{"want": "a few words", "need": "a few words", ' + ('"now": 1, ' if under_way else "")
             + ('"event": 0, "event_beat": 0, ' if dates.coming else "") + '"beats": ["You …", "Need …", "Go …", "Search …", "Find …", "Take …", "Return …", "Change …"]}')
    prompt = PLAN_PROMPT.format(about=text, frame=frame, beats=_table(name), who=name, pc=name, shape=shape,
                                span=SPAN["main"].format(pc=name))
    got = await _ask(model, prompt + _minors(p), 1, _players(p), _words_of(text + " " + want + " " + need), name, want, need,
                     (1, START_MAX) if under_way else (1, 1), dates=dates)
    last = max((e.seq for e in events), default=0)
    # Beats the story had passed before there was a plan are the model's reading of it, not checked: never shown.
    beats = [StoryBeat(n=i, intent=x, status="landed" if i < got.now else "now" if i == got.now else "ahead",
                       told=x if i < got.now else "") for i, x in enumerate(got.beats, 1)]
    _tie(beats, got.now, dates, got.raw)
    players = p.state.players()
    # The plan comes after the first turn, and its first beat is often the opening itself: that counts too.
    since = 0 if got.now == 1 and not under_way else last
    return StoryCircle(kind="main", owner=players[0].id if len(players) == 1 else PARTY, want=got.want, need=got.need,
                       beats=beats, current=got.now, opened_seq=last, beat_seq=since, judged_seq=last)


async def replan(p, model, events: List[Event], circle: StoryCircle, why: str = "", first: int = 0) -> StoryCircle:
    """The beats from the present one on, or from `first`, planned again from where the story is. What was told
    stays (D-7)."""
    name, n = who(p, circle), first or circle.current
    text = about(p, events)
    dates = _calendar(p, who(p), text) if circle.kind == "main" else Dates([], [], "")
    text += dates.text
    told = "\n".join(f"{b.n}. {beat(b.n).name}: {b.told or b.intent}" for b in circle.beats[:n - 1]) or "nothing yet"
    frame = AGAIN.format(n=n, who=name, want=circle.want, need=circle.need, told=told, why=why or "the story moved on")
    shape = "{" + ('"event": 0, "event_beat": 0, ' if dates.coming else "") + '"beats": [' + ", ".join(f'"{b.name} …"' for b in BEATS[n - 1:]) + "]}"
    prompt = PLAN_PROMPT.format(about=text, frame=frame, beats=_table(name), who=name, pc=who(p), shape=shape,
                                span=SPAN["main" if circle.kind == "main" else "episode"].format(pc=who(p)))
    got = await _ask(model, prompt + _minors(p), n, _players(p), _words_of(text + " " + frame), name, circle.want, circle.need,
                     fixed=True, dates=dates)
    new = circle.model_copy(deep=True)
    for b, x in zip(new.beats[n - 1:], got.beats):
        b.intent = x
    _tie(new.beats, n, dates, got.raw)
    new.diverged = 0
    if n == circle.current:                                # the new beat gets its own patience
        new.beat_seq, new.came_seq = max((e.seq for e in events), default=circle.beat_seq), 0
    return new


def _players(p) -> List[str]:
    """What the player characters are called in a line: whole and first names."""
    out = []
    for m in p.state.players():
        out += [m.display_name, m.display_name.split()[0]] if m.display_name.split() else []
    return list(dict.fromkeys(out))


# --------------------------------------------------------------------------
# Pressure (S-3): what a turn's prompt gets of the present beat, and how hard it pushes
# --------------------------------------------------------------------------
LAYER_CHARS = 700
# Turns in a beat before it is pressed for, before it is brought on, and the ease after each push.
PATIENCE = {"main": (15, 30, 5), "episode": (2, 4, 2), "quest": (2, 4, 2)}
# A beat built on an era event, from the day it comes: the day won't wait for it.
EVENT_PATIENCE = (0, 2, 3)
PUSH = {
    "wait": "Its day hasn't come, and nobody knows of it. A small sign at most, and never what it means.",
    "ease": "Let the scene breathe. A small sign of this at most, and only if it fits.",
    "press": "Bring this a step closer through the world and its people: a cost, an offer, an arrival, a deadline.",
    "turn": "It is time. Bring this on with one concrete thing that happens now.",
}
HEAD = ("Where the story is heading. Never state or explain it, and never write {who}'s part in it: what {who} "
        "does about it is the player's.")
# The very last thing the narrator reads, and it says where the event goes. Told only that "something happens", or
# told it before "continue from the player's action", a small model let the talk go on instead.
NOW = ("This turn opens with an event. In the first paragraph, as plain narration, this happens in front of {who}: "
       "{what} Fit it to the scene, but it does happen, here and now, and nobody only talks about it. Then the others "
       "react to it, and to what {who} just did. What {who} does about it is the player's.")


def tied(circle: StoryCircle, p) -> Optional[TimelineEvent]:
    """The era event the present beat is built on."""
    held = circle.beats[circle.current - 1].event_id
    return next((e for e in p.world.timeline if e.id == held and e.enabled), None) if held and p.state.on else None


def waits(circle: StoryCircle, p) -> bool:
    """The present beat is an event whose day hasn't come: it isn't pressed for, or looked for."""
    e = tied(circle, p)
    return e is not None and p.state.on < e.on


def _patience(circle: StoryCircle, p) -> Tuple[int, int, int]:
    return EVENT_PATIENCE if p is not None and tied(circle, p) is not None else PATIENCE[circle.kind]


def _pushes(circle: StoryCircle, events: List[Event], p=None) -> Tuple[int, Optional[int], bool]:
    """(turns the present beat has had, which of them was the last push, whether one is owed now). Only the
    narrator can carry a push: a turn a character answered for themself never saw it, so it is owed still."""
    _, due_at, rest = _patience(circle, p)
    # The first beat may look for itself before the plan, but its wait starts there. One built on an event has its
    # turns from the day that came; until the job has seen that, none.
    since = max(circle.beat_seq, circle.opened_seq)
    if p is not None and tied(circle, p) is not None:
        if waits(circle, p) or not circle.came_seq:
            return 0, None, False
        since = max(since, circle.came_seq)
    had = turns(events, since)
    last = None
    for i, e in enumerate(had[due_at:], due_at):
        if (last is None or i - last > rest) and not e.provenance.get("voice"):
            last = i
    return len(had), last, len(had) >= due_at and (last is None or len(had) - last > rest)


def pressure(circle: StoryCircle, events: List[Event], p=None) -> str:
    """How hard the present beat pushes, from the turns told since it began, and with `p` by its event's day."""
    if p is not None and waits(circle, p):
        return "wait"
    press, turn, _ = _patience(circle, p)
    n, _, owed = _pushes(circle, events, p)
    if n >= turn:                                          # a push, a rest, a push
        return "turn" if owed else "ease"
    return "press" if n >= press else "ease"


def for_turn(p, events: List[Event]) -> Tuple[str, str]:
    """(the layer, its closing line) for a turn: the main beat, and the smaller circle whose owner is in the
    scene. The present beats only: a narrator who has read the ending writes toward it."""
    if p.campaign.options.story == "off":
        return "", ""
    here = set(p.state.present())
    big = next(iter(active(p.state, "main")), None)
    small = next((c for c in active(p.state) if c.kind != "main" and (c.owner in here or c.owner == PARTY)), None)
    missed = next((c for c in p.state.circles if c.status == "faded" and len(turns(events, c.closed_seq)) < AFTERMATH), None)
    if big is None and small is None:
        return "", ""
    name, push = who(p), {c.id: pressure(c, events, p) for c in (big, small) if c is not None}
    if big and small and push[small.id] == "turn" == push[big.id]:
        push[big.id] = "ease"                              # one thing happens at a time
    out = [HEAD.format(who=name)]
    room = LAYER_CHARS - len(out[0]) - sum(len(PUSH[x]) + 30 for x in push.values())
    for c, lead in ((big, "The main story"), (small, "Beside it" if big else "The story")):
        if c is not None:
            text = _clip(c.beats[c.current - 1].intent, room // len(push))
            out.append(f"{lead}: {text} {PUSH[push[c.id]]}")
    if missed is not None and small is None:
        out.append(f"While {name} was elsewhere, this went on without them, and may show: "
                   + _clip(missed.beats[missed.current - 1].intent, max(room // len(push), 80)))
    now = next((c for c in (small, big) if c is not None and push[c.id] == "turn"), None)
    return "\n".join(out), NOW.format(what=_clip(now.beats[now.current - 1].intent, 300), who=name) if now else ""


# --------------------------------------------------------------------------
# Landing (S-4): the model says whether the present beat has happened, and must quote the story; code checks
# --------------------------------------------------------------------------
# Turns between checks (the end of a scene brings one too), and the beats that may land in one: an episode is
# told in a few scenes, and has eight of them.
JUDGE_EVERY = {"main": 6, "episode": 3, "quest": 3}
LAND_MOST = {"main": 1, "episode": 2, "quest": 2}
JUDGE_CHARS = 14000                      # about six turns: what a check of the main story has to read
JUDGE_MAX_TOKENS = 220
QUOTE_WORDS = 5
DIVERGED_TWICE = 2
OUTGROWN = ("it was brought on and still didn't happen, because the story is busy with something else. Make beat {n} "
            "something the latest turns are already moving toward, close enough to happen in the next turn or two")

JUDGE_PROMPT = """You keep track of where a role-playing story is. Read the turns, then answer one question about them.

The turns:
{turns}

The question: has this happened in the turns above?
"{intent}"
What it is for: {job}

Answer "landed" if something in the turns did this, even in another way or with other people. Someone fearing, planning or mentioning it is not enough: it has to have happened.
Answer "diverged" if the story has gone somewhere that makes it impossible or pointless now.
Answer "not_yet" otherwise, and when you are not sure.

Answer with JSON only:
{{"why": "a few words", "answer": "landed, diverged or not_yet", "quote": "if landed: one sentence copied exactly from the turns that shows it", "told": "if landed: what happened, in one past-tense sentence of at most 25 words, using only what the turns say"}}"""


@dataclass
class Verdict:
    answer: str                          # not_yet | landed | diverged
    seq: int = 0                         # the turn that shows it
    told: str = ""
    why: str = ""


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", re.sub(r"['\u2019]", "", (text or "").lower())))


# What people only say has happened, elsewhere: told, not shown.
_HEARSAY = re.compile(r"\b(?:(?:they|folk|people|some|everyone)\s+(?:say|says|reckon)|rumou?r(?:s|ed)?|supposedly|"
                      r"(?:i|i've|i\u2019ve)\s+heard|word is)\b", re.I)


def quoted(quote: str, text: str) -> bool:
    """Whether a sentence is in the text, its words in a row, and shows something rather than reports a rumour."""
    q = _plain(quote)
    return len(q.split()) >= QUOTE_WORDS and f" {q} " in f" {_plain(text)} " and not _HEARSAY.search(quote)


def _found(quote: str, evs: List[Event]) -> Optional[Event]:
    """The turn that has the quote, its words in a row; None for a short or made-up one."""
    q = _plain(quote)
    if len(q.split()) < QUOTE_WORDS:
        return None
    return next((e for e in reversed(evs) if f" {q} " in f" {_plain(e.payload.get('text', ''))} "), None)


def _told(told: str, quote: str, intent: str, evs: List[Event], known: str) -> str:
    """The line a player may read: only what the turns say. One that carries something of the plan the story
    hasn't told, or a name it doesn't have, gives way to the story's own sentence."""
    told = " ".join((told or "").split())
    seen = _words_of(" ".join(e.payload.get("text", "") for e in evs) + " " + known)
    unsaid = {w for w in _words_of(intent) if len(w) > 4 and w not in seen}
    new = [w for w in _NAME.findall(told[1:]) if re.sub(r"['\u2019]s$", "", w).lower() not in seen]
    if told and len(told.split()) <= INTENT_WORDS and not new and not unsaid & _words_of(told):
        return told
    return _clip(quote.strip().strip("\"\u201c\u201d"), 240)


def pushed(circle: StoryCircle, events: List[Event], p=None) -> bool:
    """The present beat has had its push: a turn was told to bring it on."""
    return _pushes(circle, events, p)[1] is not None


def _gone_by(circle: StoryCircle, p) -> bool:
    """The day of the present beat's event is over."""
    e = tied(circle, p)
    return e is not None and era.passed(e, p.state)


def due(circle: StoryCircle, events: List[Event], p=None) -> bool:
    """A check is due: enough turns since the last, a scene that ended, a push to look for the effect of, or its
    event's day gone by."""
    n = len(turns(events, circle.judged_seq))
    if p is not None and waits(circle, p):
        return False
    return n >= JUDGE_EVERY[circle.kind] or (n > 0 and (pushed(circle, events, p) or (p is not None and _gone_by(circle, p)) or any(
        e.type == "scene_changed" and e.seq > circle.judged_seq for e in events)))


async def judge(p, model, circle: StoryCircle, events: List[Event]) -> Verdict:
    from campaign import memory
    from campaign.state import parse
    evs = [e for e in events if e.seq > circle.beat_seq and e.type in ("player_action", "narration")
           and e.payload.get("text")]
    text = memory.render(evs, p.state, who(p))
    if len(text) > JUDGE_CHARS:
        text = "[…] " + text[-JUDGE_CHARS:]
    b = circle.beats[circle.current - 1]
    answer, _ = await model.generate_answer_full(
        JUDGE_PROMPT.format(turns=text, intent=b.intent, job=beat(b.n).job.format(who=who(p, circle))),
        {"max_length": JUDGE_MAX_TOKENS, "temperature": 0.2, "top_p": 0.9, "rep_pen": 1.0})
    got = parse(answer) or {}
    said, why = str(got.get("answer") or "").strip().lower(), _clip(str(got.get("why") or ""), 200)
    if said == "diverged":
        return Verdict("diverged", why=why)
    quote = str(got.get("quote") or "")
    shown = _found(quote, evs) if said == "landed" and not _HEARSAY.search(quote) else None
    if shown is None:
        return Verdict("not_yet", why=why)
    names = " ".join(m.display_name for m in p.state.cast.values())
    return Verdict("landed", shown.seq, _told(str(got.get("told") or ""), quote, b.intent, evs, names), why)


def land(circle: StoryCircle, seq: int, told: str, on: str = "", reveal: bool = True) -> None:
    """The present beat has happened: the next one begins, or the circle closes. One at a time, in order (D-5)."""
    b = circle.beats[circle.current - 1]
    b.status, b.told, b.evidence_seq, b.on, b.revealed = "landed", told, seq, on, reveal
    circle.diverged = circle.came_seq = 0
    if circle.current == len(circle.beats):
        circle.status = "complete"
        return
    circle.current += 1
    circle.beats[circle.current - 1].status = "now"


async def check(tenant: Tenant, campaign_id: str, p, model, circle: StoryCircle, events: List[Event]) -> Optional[Event]:
    """One check of a circle, and what follows from it: a beat lands, or the rest is planned again."""
    last = max((e.seq for e in events), default=0)
    v = await judge(p, model, circle, events)
    new = None
    if v.answer == "diverged" and circle.diverged + 1 >= DIVERGED_TWICE:
        new = await replan(p, model, events, circle, v.why)
    elif v.answer != "landed" and _gone_by(circle, p):
        new = await replan(p, model, events, circle, _happened(tied(circle, p), p))
    elif v.answer != "landed" and pushed(circle, events, p):   # the story has left this beat behind: don't wait for it
        new = await replan(p, model, events, circle, OUTGROWN.format(n=circle.current))
    n = circle.current

    def change(st: WorldState, timeline: List[Event]) -> bool:
        c = next((x for x in st.circles if x.id == circle.id), None)
        if c is None or c.status != "active" or c.current != n or c.beat_seq != circle.beat_seq:
            return False
        ids = {e.id for e in timeline}
        if any(e.id not in ids for e in events[-1:]):      # the turns it read were undone meanwhile
            return False
        c.judged_seq = last
        if v.answer == "landed":
            land(c, v.seq, v.told, calendar.when(st))
            c.beat_seq = max(v.seq, c.opened_seq) if c.kind != "main" else last     # the next may already have begun
            if c.status == "complete":
                c.closed_seq = last
                for other in active(st, "main"):                 # a finished episode may have moved the main story
                    other.judged_seq = min(other.judged_seq, other.beat_seq)
        elif new is not None:
            for b, x in zip(c.beats[n - 1:], new.beats[n - 1:]):
                b.intent, b.event_id = x.intent, x.event_id
            c.diverged, c.beat_seq, c.came_seq = 0, last, 0
        else:
            c.diverged = c.diverged + 1 if v.answer == "diverged" else 0
        return True

    return await store(tenant, campaign_id, Event(type="story_beat", source="model", payload={
        "circle": circle.id, "beat": n, "answer": "replanned" if new is not None else v.answer}), change)


# --------------------------------------------------------------------------
# Era events (S-6): the date wins, so a plan built on an event bends to what became of it
# --------------------------------------------------------------------------
def _happened(e: TimelineEvent, p) -> str:
    return f"{e.name} has already happened, before this story made anything of it: {era.text(e, p.state)}"


def overtaken(circle: StoryCircle, p, events: List[Event]) -> Optional[Tuple[str, int]]:
    """(why, the first beat to plan again) when an event the plan is built on went otherwise, came before its beat,
    or is too far off to wait for. The present beat's own event, once its day is over, is `check`'s to look for."""
    by_id = {e.id: e for e in p.world.timeline if e.enabled}
    told = {b.event_id for b in circle.beats if b.status == "landed"}
    for b in circle.beats[circle.current - 1:]:
        if not b.event_id or b.event_id in told:           # told: the later beats are what came of it
            continue
        e, now = by_id.get(b.event_id), b.n == circle.current
        mark = p.state.timeline.get(b.event_id)
        first = circle.current if now else circle.current + 1
        if e is None or not p.state.on:
            return "what it was built on isn't part of this world any more", first
        if mark is not None and mark.status != "happened":
            return f"{e.name}, which it was built on, " + ("won't happen: " if mark.status == "prevented" else
                                                           "goes differently now: ") + mark.note, first
        if era.passed(e, p.state) and not now:
            return _happened(e, p), first
        if now and waits(circle, p) and len(turns(events, max(circle.beat_seq, circle.opened_seq))) >= PATIENCE[circle.kind][1]:
            return (f"{e.name} is still {era.days_until(e, p.state)} days off, and the story can't wait for it. Make beat "
                    f"{b.n} something that comes before it"), first
        told.add(b.event_id)                               # only its first beat decides
    return None


async def bend(tenant: Tenant, campaign_id: str, p, model, circle: StoryCircle, events: List[Event], why: str,
               first: int) -> Optional[Event]:
    """Plan again from beat `first`, after what became of an event."""
    new = await replan(p, model, events, circle, why, first)
    n, held = circle.current, [b.event_id for b in circle.beats]

    def change(st: WorldState, timeline: List[Event]) -> bool:
        c = next((x for x in active(st) if x.id == circle.id), None)
        if c is None or c.current != n or [b.event_id for b in c.beats] != held or events[-1].id not in {e.id for e in timeline}:
            return False
        c.beats[first - 1:] = [b.model_copy() for b in new.beats[first - 1:]]
        c.beat_seq, c.came_seq, c.diverged = new.beat_seq, new.came_seq, 0
        return True
    return await store(tenant, campaign_id, Event(type="story_beat", source="model", payload={
        "circle": circle.id, "beat": n, "answer": "replanned"}), change)


async def day_came(tenant: Tenant, campaign_id: str, circle: StoryCircle, events: List[Event]) -> Optional[Event]:
    """Its event's day is here: the present beat's turns count from now."""
    def change(st: WorldState, _: List[Event]) -> bool:
        c = next((x for x in active(st) if x.id == circle.id), None)
        if c is None or c.current != circle.current or c.came_seq:
            return False
        c.came_seq = max(e.seq for e in events)
        return True
    return await store(tenant, campaign_id, Event(type="story_beat", source="system", payload={
        "circle": circle.id, "beat": circle.current, "answer": "day_came"}), change)


# --------------------------------------------------------------------------
# Episodes (S-5): small circles that grow from what is there
# --------------------------------------------------------------------------
EPISODE_GAP = 6                          # turns after the main circle began, or the last episode ended
FADE_AFTER = 12                          # turns without its owner before an episode goes on without the player
AFTERMATH = 6                            # turns the narrator is told of one that did
SEEDS_MAX = 8
LOOK_BACK = 6                            # turns before an episode in which its first beat may be found


@dataclass(frozen=True)
class Seed:
    kind: str                            # goal | thread
    owner: str                           # a cast member's id
    text: str


def _in_turn(e: Event, member_id: str) -> bool:
    return member_id in e.participants or member_id in (e.payload.get("present") or [])


def seeds(p, events: List[Event]) -> List[Seed]:
    """What an episode could grow from: the goals of people in the story and the loose threads of its last scenes.
    Those seen lately come first; the last episode's owner has had their turn."""
    from campaign import cast
    st = p.state
    last = next((c.owner for c in reversed(st.circles) if c.kind == "episode"), "")
    lately = turns(events)[-20:]
    people = [m for m in st.cast.values() if m.role != "player" and m.status == "active" and not m.held
              and m.tier in ("core", "side") and m.id != last]
    people.sort(key=lambda m: -sum(_in_turn(e, m.id) for e in lately))
    out = []
    for r in reversed(st.scene_records[-3:]):
        for line in r.text.splitlines():
            owner = next((m.id for m in people if cast.named_in(st, m.id, line)), "")
            if owner:
                out.append(Seed("thread", owner, line.lstrip("- ").strip()))
    goals = [Seed("goal", m.id, g) for m in people if m.template_id in p.templates
             for g in p.templates[m.template_id].goals[:2]]
    return (goals[:SEEDS_MAX - min(len(out), 3)] + out[:3])[:SEEDS_MAX]


def may_open(state: WorldState, events: List[Event]) -> bool:
    big = main(state)
    if big is None or big.status != "active" or active(state, "episode"):
        return False
    since = max([c.closed_seq for c in state.circles if c.kind == "episode"] + [big.opened_seq])
    return len(turns(events, since)) >= EPISODE_GAP


async def open_episode(tenant: Tenant, campaign_id: str, p, model, events: List[Event]) -> Optional[Event]:
    if not may_open(p.state, events) or not (found := seeds(p, events)):
        return None
    name, big = who(p), main(p.state)
    text = about(p, events)
    lines = "\n".join(f"{i}. {p.state.cast[s.owner].display_name}" + (f" wants: {s.text}" if s.kind == "goal" else
                      f", from what happened: {s.text}") for i, s in enumerate(found, 1))
    frame = EPISODE.format(seeds=lines, pc=name, main=big.beats[big.current - 1].intent)
    shape = ('{"choice": 1, "title": "two to five words", "want": "a few words", "need": "a few words", "beats": ["'
             + '", "'.join(f"{b.name} …" for b in BEATS) + '"]}')
    prompt = PLAN_PROMPT.format(about=text, frame=frame, beats=_table("the person whose trouble it is"),
                                who="the person whose trouble it is", pc=name, shape=shape, span=SPAN["episode"])
    got = await _ask(model, prompt + _minors(p), 1, _players(p), _words_of(text + " " + frame), "someone in this story")
    n = got.raw.get("choice")
    seed = found[n - 1] if isinstance(n, int) and 1 <= n <= len(found) else found[0]
    owner = p.state.cast[seed.owner].display_name
    title = " ".join(str(got.raw.get("title") or "").split()).strip("\"' .")
    if not title or len(title.split()) > 8 or check_line(title, _players(p), _words_of(text + " " + frame + " " + title.lower())):
        title = f"{owner}'s trouble"
    last = max(e.seq for e in events)
    # Its first beat is how things are for its owner, which the turns it grew from may have shown already.
    lately = turns(events)[-LOOK_BACK - 1:]
    since = lately[0].seq if len(lately) > LOOK_BACK else 0
    c = StoryCircle(kind="episode", title=title, owner=seed.owner, want=got.want or seed.text, need=got.need, parent=big.id,
                    beats=[StoryBeat(n=i, intent=x.replace("someone in this story", owner), status="now" if i == 1 else "ahead")
                           for i, x in enumerate(got.beats, 1)],
                    opened_seq=last, beat_seq=since, judged_seq=since)
    return await store(tenant, campaign_id, Event(type="story_planned", source="model", payload={"circle": c.id}),
                        lambda st, _: (main(st) is not None and seed.owner in st.cast and not active(st, "episode")
                                       and (st.circles.append(c) or True)))


def left_alone(circle: StoryCircle, state: WorldState, events: List[Event]) -> bool:
    """The story has gone on for a good while without the one whose trouble it is."""
    since = turns(events, circle.opened_seq)[-FADE_AFTER:]
    return len(since) >= FADE_AFTER and circle.owner not in state.present() and not any(
        _in_turn(e, circle.owner) for e in since)


async def fade(tenant: Tenant, campaign_id: str, circle: StoryCircle, events: List[Event]) -> Optional[Event]:
    last = max(e.seq for e in events)

    def change(st: WorldState, _: List[Event]) -> bool:
        c = next((x for x in active(st, "episode") if x.id == circle.id), None)
        if c is None or c.owner in st.present():
            return False
        c.status, c.closed_seq = "faded", last
        return True
    return await store(tenant, campaign_id, Event(type="story_beat", source="model", payload={
        "circle": circle.id, "beat": circle.current, "answer": "faded"}), change)


# --------------------------------------------------------------------------
# What a player may see (S-7): what the story has told, and a circle only once it is closed
# --------------------------------------------------------------------------
def revealed(state: WorldState, events: List[Event], viewer: Optional[str] = None) -> dict:
    """`{told, complete}` for a player, or for one of several (`viewer`, a member id): only what happened in turns
    they were in. A told line has no beat name or number, which would say what comes next (D-10)."""
    from campaign.player_view import seen_events
    seen = {e.seq: e.id for e in seen_events(events, state, viewer)}
    told, complete = [], []
    for c in state.circles:
        if c.status == "proposed" or (viewer and c.players and viewer not in c.players):
            continue
        shown = [b for b in c.beats if b.revealed and b.told and b.evidence_seq in seen]
        title = c.title if c.kind != "main" and len(shown) > 1 else ""
        told += [{"circle": c.id, "kind": c.kind, "title": title, "text": b.told, "on": b.on, "seq": b.evidence_seq,
                  "event_id": seen[b.evidence_seq]} for b in shown]
        by_hand = c.by == "gm" and any(not b.revealed for b in c.beats)      # the GM hasn't shown all of it
        if c.status == "complete" and shown and not by_hand:
            complete.append({"circle": c.id, "kind": c.kind, "title": c.title, "want": c.want, "need": c.need,
                             "beats": [{"name": beat(b.n).name, "text": b.told if b in shown else ""} for b in c.beats]})
    return {"told": sorted(told, key=lambda x: x["seq"]), "complete": complete}


# --------------------------------------------------------------------------
# The background job
# --------------------------------------------------------------------------
async def store(tenant: Tenant, campaign_id: str, ev: Event, change: Callable[[WorldState, List[Event]], bool]):
    """`change` onto a fresh read, as its own revision; False from it stores nothing. A turn may land between."""
    held = tenant.campaigns
    for _ in range(3):
        fresh = await asyncio.to_thread(held.load_state, campaign_id)
        timeline = await asyncio.to_thread(held.read_timeline, campaign_id)
        if fresh is None or not change(fresh, timeline):
            return None
        try:
            await asyncio.to_thread(held.commit, campaign_id, [ev], fresh, fresh.state_revision)
            return ev
        except RevisionClash:
            continue
    return None


async def work(tenant: Tenant, model, campaign_id: str) -> Optional[Event]:
    """The storyteller's part of a campaign's memory job. Any failure is its own: the memory work goes on."""
    from campaign import service                           # it imports the narrator, which reads this module
    try:
        p = await asyncio.to_thread(service.load, tenant, campaign_id)
        if p.campaign.options.story != "hidden":          # a GM's circles are the GM's to move (D-9)
            return None
        events = await asyncio.to_thread(tenant.campaigns.read_timeline, campaign_id)
        if not turns(events):
            return None
        if main(p.state) is None:
            c = await plan(p, model, events)
            return await store(tenant, campaign_id, Event(type="story_planned", source="model",
                                                           payload={"circle": c.id}),
                                lambda st, _: main(st) is None and (st.circles.append(c) or True))
        done = None
        for c in sorted(active(p.state), key=lambda c: c.kind == "main"):     # an episode's end counts for the main one
            if c.kind == "episode" and left_alone(c, p.state, events):
                done = await fade(tenant, campaign_id, c, events) or done
                continue
            if bent := overtaken(c, p, events):
                done = await bend(tenant, campaign_id, p, model, c, events, *bent) or done
                continue
            if tied(c, p) is not None and not waits(c, p) and not c.came_seq:
                done = await day_came(tenant, campaign_id, c, events) or done
                p = await asyncio.to_thread(service.load, tenant, campaign_id)
                c = next((x for x in active(p.state) if x.id == c.id), c)
            if not due(c, events, p):
                continue
            for _ in range(LAND_MOST[c.kind]):
                ev = await check(tenant, campaign_id, p, model, c, events)
                done = ev or done
                p = await asyncio.to_thread(service.load, tenant, campaign_id)
                c = next((x for x in active(p.state) if ev is not None and x.id == c.id), None)
                if c is None or ev.payload["answer"] != "landed" or not turns(events, c.beat_seq):
                    break
        return done or await open_episode(tenant, campaign_id, p, model, events)
    except Exception:                                     # noqa: BLE001 - best-effort, tried again after a later turn
        log.exception("campaign %s: the storyteller's job failed", campaign_id)
        return None
