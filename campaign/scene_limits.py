"""What a campaign turn may do to the scene: where it is, and who can join it (WHIMSY_PARITY_PLAN.md
S-17, Whimsy #131), and the scene buttons a client offers as `direction` presets (Whimsy #58).

Shifts stick (S-18, Whimsy #147): the place and time change when the player's character drives it,
by their own words, by going along with a plan someone made in the last narration, or with a button.
The narrator is asked for a `# <place> — <time>` heading then (`parse_heading`); a short where-and-when
call fills what it left out (`state.where_when`), and the extraction is the last resort. When the story
and the scene disagree afterwards, the turn's `state_update` carries a `drift` warning (`drift`).

A narrator left to itself moved a common-room talk to a classroom because a teacher came to mind,
and scenes grew to fifteen people (companion's Haldon campaign, 2026-11-18). So the place changes
only when the player's action or note moves it, and the fuller the room, the harder it is for
someone new to come in (`cast.join_gap`). Anyone the player names, and the Someone arrives button,
get past the limit. `turn_limits` works this out from what the player sent; the prompt is told
(`prompt_line`), and the code holds to it (`gate_newcomers`, `strip_headings`, `state.apply`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from campaign import cast
from campaign.models import Scenario, WorldState

# The built-in scene buttons (companion's prompt_builder.SCENE_BEATS). A client sends a button's
# `direction` as the turn's direction; `turn_limits` recognises Time skip, Change of scene and
# Someone arrives by their text.
SCENE_BEATS = (
    {"id": "time", "label": "Time skip",
     "direction": "Time passes. Skip ahead to later (an hour, that evening, the next morning, "
                  "whatever fits the story) and show where things stand now."},
    {"id": "describe", "label": "Describe the scene",
     "direction": "Describe the place as it is right now, in vivid detail: what can be seen, "
                  "heard and smelled, including one detail nobody has noticed yet."},
    {"id": "arrive", "label": "Someone arrives",
     "direction": "Someone new arrives or interrupts: a person who fits this setting, who says "
                  "something."},
    {"id": "stakes", "label": "Raise the stakes",
     "direction": "Something complicates the situation: a problem, a deadline, a discovery or "
                  "a surprise that both of them now have to deal with."},
    {"id": "move", "label": "Change of scene",
     "direction": "The story moves on to a new place that follows naturally from what has "
                  "happened. Describe that place as they arrive."},
)
SCENE_BEAT_MAX = 6                  # a scenario's own buttons
SCENE_BEAT_LABEL_CHARS = 32
SCENE_BEAT_DIRECTION_CHARS = 300
BEAT_TARGETS = ("narrator", "core", "player")   # who acts on a scenario's button

_BEATS = {b["id"]: b["direction"] for b in SCENE_BEATS}
_MOVES = re.compile(
    r"\b(?:go|goes|going|went|head|heads|heading|walk|walks|walking|leave|leaves|leaving|follow|"
    r"follows|following|return|returns|returning|enter|enters|entering|climb|climbs|climbing|run|"
    r"runs|running|travel|travels|fly|flies|flying|apparate|apparates|teleport|teleports|"
    r"jump in|jumps in|jump into|jumps into|dive|dives|swim|swims|board|boards|ride|rides|sneak|"
    r"sneaks|hurry|hurries|rush|rushes|dash|dashes|cross|crosses|descend|descends|ascend|ascends|"
    r"exit|exits|retreat|retreats|flee|flees|escape|escapes|wander|wanders|slip out|slips out|"
    r"step (?:out|outside|into)|steps (?:out|outside|into)|come with|lead (?:me|us|the way)|"
    r"take (?:me|us)|back to|down to|up to|over to|out to|off to|move to|moves to)\b", re.I)
# A time shift the player asks for in their own words. "later" alone is not here: "I'll tell you later"
# is talk, not a jump; it counts only when the player goes along with a plan.
_TIME = re.compile(
    r"\b(?:the next (?:morning|day|evening|night)|next (?:morning|day)|tomorrow|"
    r"that (?:morning|afternoon|evening|night)|after (?:breakfast|lunch|dinner|supper|class(?:es)?)|"
    r"at (?:breakfast|lunch|dinner|supper|dawn|dusk|noon|midnight)|for (?:breakfast|lunch|dinner|supper)|"
    r"hours? later|(?:go|goes|went|going) to (?:bed|sleep)|falls? asleep|fell asleep|wakes? up|woke up|"
    r"when (?:we|they) meet)\b", re.I)
# Going along with a plan someone made in the last narration ("Later, when they meet…").
_AGREES = re.compile(r"\b(?:later|see you (?:there|then)|i'?ll be there|sounds good|it'?s a date|deal|"
                     r"agreed|when (?:we|they) meet)\b", re.I)
# A plan in the last narration: a meal or a time of day, or a capitalised place of two words or more.
_PLAN_TIME = re.compile(r"\b(?:breakfast|lunch|dinner|supper|tonight|tomorrow|morning|afternoon|evening|"
                        r"midnight|noon|dawn|dusk|after (?:class(?:es)?|practice))\b", re.I)
_PLAN_PLACE = re.compile(r"\b(?:at|in|to|by) (?:the )?((?:[A-Z][\w']+)(?: (?:of |the )?[A-Z][\w']+)+)")
# A time jump in the narration itself, for the "unasked" warning. Narrower than _TIME: a meal named
# in talk ("at dinner yesterday") is not a jump.
_JUMP = re.compile(r"\b(?:the next (?:morning|day)|the following (?:morning|day|evening)|by morning|"
                   r"hours later|later that (?:day|evening|night)|morning came|dawn broke)\b", re.I)
# Someone new the player brings in by name: "a house elf named Tippy", "a girl called Wren Ash".
_NAMED = re.compile(r"\b(?:named|called)\s+([A-Z][\w'-]+(?:\s+[A-Z][\w'-]+)?)")
_ARRIVES = re.compile(r"\b(?:arrives?|enters?|joins?|comes? in|walks? in|someone|summons?|"
                      r"brings? in|shows? up|turns? up)\b", re.I)
_PLAIN_PLACE_WORDS = {"room", "hall", "late", "early", "evening", "morning", "night", "class",
                      "classroom", "with", "from", "near", "outside", "inside", "later"}


def clean_beats(items) -> List[dict]:
    """A scenario's own scene buttons, cleaned: [{label, direction, target, fill}], at most
    SCENE_BEAT_MAX. `target`: the narrator writes it, the core AI acts on it, or it drafts the
    player's move. `fill`: put the text in the box to edit first. Rows missing a label or a
    direction are dropped."""
    out = []
    for b in items or []:
        if not isinstance(b, dict):
            continue
        label = " ".join(str(b.get("label") or "").split())[:SCENE_BEAT_LABEL_CHARS]
        direction = " ".join(str(b.get("direction") or "").split())[:SCENE_BEAT_DIRECTION_CHARS]
        target = b.get("target") if b.get("target") in BEAT_TARGETS else "narrator"
        if label and direction:
            out.append({"label": label, "direction": direction, "target": target, "fill": bool(b.get("fill"))})
    return out[:SCENE_BEAT_MAX]


def beats(scenario: Optional[Scenario]) -> List[dict]:
    """The campaign's scene buttons: the built-in ones (the narrator writes them), then the
    scenario's own."""
    out = [dict(b, target="narrator", fill=False) for b in SCENE_BEATS]
    out += [dict(b, id=f"scen{i}") for i, b in enumerate(clean_beats(scenario.scene_beats if scenario else []))]
    return out


def _own_move(text: str, name: str) -> bool:
    """The player's own character moving: "I head out", "we walk to", "let's go", "Rowan climbs", or an
    action that starts with the move ("*walks to the door*"). A move word about someone else or the past
    ("she was a Ravenclaw when she went", Whimsy #160) lets the scene move but doesn't announce that it does."""
    verbs = _MOVES.pattern[2:]                     # "(?:go|goes|…)\b"
    who = r"(?:i|we|let'?s|let us" + (r"|" + re.escape(name) if name else "") + r")"
    return bool(re.search(r"\b" + who + r"\b(?:\s+[\w']+){0,3}?\s+\b" + verbs, text, re.I)
                or re.search(r"(?:^|[.!?*]\s*)\*?\b" + verbs, text.strip(), re.I))


@dataclass
class TurnLimits:
    player_text: str = ""               # the action and any note of the player's own
    may_move: bool = False              # the scene may move: a move word anywhere, a button, a plan
    own_move: bool = False              # and it does: the player's own character moves (= expects_move)
    someone_arrives: bool = False       # the player asked for a newcomer
    invited: set = field(default_factory=set)    # members the player named, not in the scene
    newcomers: set = field(default_factory=set)  # people not in the cast the player named ("an elf named Tippy")
    expects_time: bool = False          # the player's words or Time skip move time on
    agrees: bool = False                # the player goes along with a plan from the last narration
    plan_place: str = ""                # that plan's place, if it named one
    plan_by: set = field(default_factory=set)    # who spoke in the narration whose plan the player took up
    last_narration: str = ""            # the turn before, for the where-and-when call
    destination: str = ""               # a place the player named as where they go ("to the Great Hall")
    move_button: bool = False           # Change of scene
    directed: bool = False              # the turn has a button's direction or a (( note ))
    note_time: bool = False             # and it asks for time to pass ("(( skip to the next morning ))")
    one_voice: bool = False             # written by the one character spoken to, not the core AI: the others
                                        #   didn't go quiet, they weren't written (service.for_voice)
    rested: set = field(default_factory=set)     # members the narrator was told to leave out this turn
                                        #   (scene_habits.to_rest): they didn't go quiet either
    narrated_place: str = ""            # the narration's "# place — time" heading, once parsed
    narrated_time: str = ""

    @property
    def expects_move(self) -> bool:
        return self.own_move

    @property
    def expects_shift(self) -> bool:
        return self.own_move or self.expects_time


def plan_in(narration: str) -> tuple:
    """(whether the narration proposes a time or a place, the place if it names one)."""
    text = narration or ""
    m = _PLAN_PLACE.search(text)
    place = m.group(1) if m else ""
    return bool(place or _PLAN_TIME.search(text)), place


def _destination(text: str) -> str:
    m = _PLAN_PLACE.search(text or "")
    return m.group(1) if m else ""


def turn_limits(state: WorldState, player_input: str, direction: str = "",
                last_narration: str = "", last_speakers=()) -> TurnLimits:
    """`direction` is the player's own note or button for this turn. `last_narration` is the turn
    before, for a plan the player may go along with, and `last_speakers` who spoke in it."""
    note = direction or ""
    move_button = _BEATS["time"] in note or _BEATS["move"] in note
    time_button = _BEATS["time"] in note
    arrive_button = _BEATS["arrive"] in note
    for text in _BEATS.values():
        note = note.replace(text, " ")
    said = " ".join(x for x in ((player_input or "").strip(), note.strip()) if x)
    here = set(state.present())
    invited = {m.id for m in state.cast.values()
               if m.role != "player" and m.status != "archived" and m.id not in here
               and cast.named_in(state, m.id, said)}
    newcomers = {n for n in _NAMED.findall(said) if not cast.match(state, n)}
    planned, plan_place = plan_in(last_narration)
    agrees = planned and bool(_AGREES.search(said))
    me = state.player()
    first = (me.display_name.split() or [""])[0] if me is not None else ""
    destination = _destination(said) if _MOVES.search(said) else ""
    own = move_button or (agrees and bool(plan_place)) or bool(destination) or _own_move(said, first)
    return TurnLimits(player_text=said, may_move=move_button or agrees or bool(_MOVES.search(said)),
                      own_move=own, someone_arrives=arrive_button or bool(_ARRIVES.search(note)),
                      invited=invited, newcomers=newcomers,
                      expects_time=time_button or agrees or bool(_TIME.search(said)),
                      agrees=agrees, plan_place=plan_place if agrees else "",
                      plan_by=set(last_speakers) if agrees else set(), last_narration=last_narration or "",
                      destination=destination, move_button=_BEATS["move"] in note, directed=bool(note.strip()),
                      note_time=bool(_TIME.search(note)))


def drift(limits: Optional[TurnLimits], moved: bool, time_moved: bool, narration: str,
          same_place) -> Optional[dict]:
    """Where the story and the scene disagree after a turn, or None. "missed": the player clearly moved
    on (a button, a named destination, an agreed plan, a time phrase) and the scene didn't follow.
    "unasked": the narration moved on (a heading, or a narrated time jump) and the player didn't.
    `same_place(place)` says whether a place is the scene's own."""
    if limits is None:
        return None
    place = limits.narrated_place or limits.plan_place or limits.destination
    if limits.expects_shift:
        want_move = bool(limits.destination or limits.plan_place or limits.move_button)
        miss_move = want_move and not moved
        miss_time = limits.expects_time and not time_moved and not moved
        if miss_move or miss_time:
            return {"kind": "missed", "place": place if miss_move else "",
                    "time": limits.narrated_time if miss_time else ""}
        return None
    p = limits.narrated_place if limits.narrated_place and not same_place(limits.narrated_place) else ""
    jump = limits.narrated_time or (m.group(0) if (m := _JUMP.search(narration or "")) else "")
    t = jump if jump and not time_moved else ""
    if p or t:
        return {"kind": "unasked", "place": p, "time": t}
    return None


def named_in(place: str, *texts: str) -> bool:
    """Whether a place someone proposes was named in one of `texts`: each of its words past "the"
    must be there (a model inventing a place nobody named)."""
    words = [w for w in re.findall(r"[^\W_]+", place.lower()) if w not in ("the", "of", "a")]
    said = set(re.findall(r"[^\W_]+", " ".join(texts).lower()))
    return bool(words) and all(w in said or w.rstrip("s") in said for w in words)


def place_allowed(limits: Optional[TurnLimits], place: str) -> bool:
    """The scene may go there: nothing limits it, the player moved, or they named the place."""
    if limits is None or limits.may_move:
        return True
    said = set(re.findall(r"[a-z]+", limits.player_text.lower()))
    return any(len(w) > 3 and w not in _PLAIN_PLACE_WORDS and w in said
               for w in re.findall(r"[a-z]+", (place or "").lower()))


_HEADING = re.compile(r"^\s*#+\s+(.+?)\s*#*\s*$")
_SPLIT = re.compile(r"\s+[—–-]\s+|,\s+")
_TIME_WORDS = re.compile(r"\b(?:morning|afternoon|evening|night|midnight|noon|dawn|dusk|later|next day|"
                         r"breakfast|lunch|dinner|supper|tomorrow|hours?)\b", re.I)


def parse_heading(segments: list) -> tuple:
    """(place, time) from the first "# <place> — <time>" line the narrator (or a core AI) wrote. The two
    may be split by a spaced dash of any kind or a comma; a heading of only a time ("# The Next Morning")
    is a time. ("", "") when there is none."""
    for s in segments:
        for line in s["text"].splitlines():
            m = _HEADING.match(line)
            if not m:
                continue
            head = m.group(1).strip(" *_")
            parts = [p.strip(" *_.") for p in _SPLIT.split(head, maxsplit=1) if p.strip(" *_.")]
            if len(parts) == 2:
                return parts[0], parts[1]
            if parts and _TIME_WORDS.search(parts[0]) and not re.search(
                    r"\b[A-Z][a-z]+ [A-Z]", parts[0].replace("The ", "").replace("Next ", "")):
                return "", parts[0]
            return (parts[0], "") if parts else ("", "")
    return "", ""


def strip_headings(segments: list, limits: Optional[TurnLimits]) -> list:
    """Heading lines aren't prose: they go from the stored narration. With `limits`, the first one's
    place and time are kept on it first: applied when the player moved the scene, shown as a warning
    when not."""
    if limits is None:
        return segments
    limits.narrated_place, limits.narrated_time = parse_heading(segments)
    out = []
    for s in segments:
        text = "\n".join(x for x in s["text"].splitlines() if not re.match(r"\s*#+\s", x)).strip()
        if text:
            out.append({**s, "text": text})
    return out or segments


def _is_newcomer(name: str, limits: TurnLimits) -> bool:
    """A speaker tag that is, or starts with, a newcomer the player named ("Tippy" for "Tippy the elf")."""
    low = name.lower()
    return any(low == n.lower() or low.startswith(n.lower() + " ") or n.lower().startswith(low + " ")
               for n in limits.newcomers)


def gate_newcomers(segments: list, state: WorldState, limits: Optional[TurnLimits],
                   voice: str = "") -> tuple:
    """Paragraphs of people who may not come in yet go. (segments, whether any went). A turn
    that would be left with nothing keeps what it wrote."""
    if limits is None:
        return segments, False
    here = set(state.present()) | ({voice} if voice else set())
    slot = limits.someone_arrives or cast.arrivals_open(state)
    came, out, dropped = set(), [], False
    for s in segments:
        mid, name = s["member_id"], (s["speaker"] or "").strip()
        if not name or mid == "player" or (mid in state.cast and state.cast[mid].role == "player") or mid in here or name.lower() in cast.GENERIC:
            out.append(s)
            continue
        who = mid or cast.match(state, name) or name.lower()
        if who in came or who in limits.invited or cast.turned_away(state, who) or _is_newcomer(name, limits):
            out.append(s)
        elif slot:
            slot = False
            came.add(who)
            out.append(s)
        else:
            dropped = True
    return (out, dropped) if out else (segments, False)


def _narrator_has_someone(state: WorldState) -> bool:
    """Whether anyone in the scene besides the player is the narrator's to write: not held for the GM
    (#34), not the core AI. Without anyone, "begin with what someone does or says" leaves it only the
    people it may not write, and their lines are then removed (the phase 5 live check: a held Mara, then
    a core Mara, each alone with the player, and the narration came up empty)."""
    core = cast.core_ai(state)
    return any(not m.held and m.role != "player" and (core is None or m.id != core.id)
               for m in (state.cast[i] for i in state.present()))


def prompt_line(limits: Optional[TurnLimits], state: WorldState, user: str, core: bool = False) -> str:
    """What the writer is told about this turn; "" when nothing limits it."""
    if limits is None:
        return ""
    parts = []
    if limits.expects_shift:
        moves = (" in time" if limits.expects_time else "") + (
            (" and" if limits.expects_time else "") + " to a new place" if limits.expects_move else "")
        parts.append(f"This turn moves on{moves}. Begin with one heading line: '# <place> — <time of day>', "
                     "using the place and time the story has now reached.")
    if not limits.may_move:
        where = state.location or "the current place"
        parts.append(f"The scene stays in {where}: don't move it anywhere else or write a location heading.")
    if not limits.expects_time:
        parts.append("Time doesn't jump ahead in this turn.")
    if not limits.expects_shift and state.scene_turn >= 1 and (core or _narrator_has_someone(state)):
        # Whimsy's owner, 2026-12-03: "we should not repeat the scene description every turn if there
        # hasn't been a significant change."
        parts.append("The place hasn't changed: don't describe the setting, the light or the air again. Begin "
                     "with what someone does or says, and mention the surroundings only when something in "
                     "them changes or matters to what happens.")
    if not core:
        names = sorted(state.cast[m].display_name for m in limits.invited if m in state.cast) + sorted(
            limits.newcomers)
        if names:
            parts.append(f"{', '.join(names)} may join, since {user} named them.")
        if limits.someone_arrives:
            parts.append("One new person may arrive.")
        elif cast.arrivals_open(state):
            parts.append("At most one other person may come in, and only if the story needs it.")
        else:
            parts.append(("Nobody else" if not names else "Apart from them, nobody else")
                         + " comes in: only the people in the scene speak or act.")
    return " ".join(parts)
