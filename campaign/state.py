"""What a turn changed: one extraction call proposes, code decides. Ported from Whimsy's
services/campaign_state.py (companion `5ecfd6c`, with the phase 8 live-run fixes to place
changes).

After the narration, the model reads the turn and proposes changes as JSON:

    {"time": "...", "place": "...", "arrived": [names], "left": [names],
     "found_out": [fact ids], "told": [{"who", "fact"}],
     "feelings": [{"from", "to", "note"}], "promote": [{"name", "why"}]}

`apply` checks every item against the cast, the facts in play and the turn's own words, and
applies only what passes. Everything else is rejected with a reason, and both lists go into
the turn's `state_update` event for the debug view. Nothing here writes canon (world, templates,
lore): only the campaign's state.

The checks, in short:
- names must be cast members; the player's character never arrives, leaves or feels
- a fact must be one of this turn's candidates
- the player finds out a hidden fact only if the turn's own text names it (a key or the
  title)
- an NPC is told a fact only if they're in the scene and someone in the scene already
  knows it (a path, not a retrieval)
- a feeling belongs to someone who was in the scene or spoke
- promotion is a suggestion for the player, never a change
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from campaign import cast as cast_mod
from campaign import calendar, knowledge, scene_limits
from campaign.models import (CharacterKnowledge, LoreEntry, PlayerCharacter, PromotionSuggestion,
                             RelationshipEdge, Template, WorldState)

log = logging.getLogger(__name__)

FEELING_CHARS = 160
WHY_CHARS = 160
PLACE_CHARS = 120
TIME_CHARS = 80
MAX_ITEMS = 8                 # per list: more is a model running on, not a turn
EXTRACT_MAX_TOKENS = 300


@dataclass
class Report:
    accepted: List[str] = field(default_factory=list)
    rejected: List[dict] = field(default_factory=list)
    scene_changed: bool = False
    disposed: List[str] = field(default_factory=list)
    drift: Optional[dict] = None         # the story and the scene disagree (scene_limits.drift; Whimsy #147)

    def no(self, item, reason: str) -> None:
        self.rejected.append({"item": item, "reason": reason})

    def dump(self) -> dict:
        return {"accepted": self.accepted, "rejected": self.rejected,
                "scene_changed": self.scene_changed, "disposable": self.disposed}


# --------------------------------------------------------------------------
# Where and when (Whimsy #147): a short call after a turn that should have moved the scene, for what
# the narrator's heading left out. The extraction's own place and time are the last resort.
# --------------------------------------------------------------------------
WHERE_WHEN_TOKENS = 80


def where_when_prompt(state: WorldState, persona: PlayerCharacter, turn_lines: List[str], last_narration: str) -> str:
    name = persona.name or "the player"
    before = f"Before this turn: {state.location or 'somewhere'}, {calendar.when(state) or 'some time'}."
    earlier = f"The turn before:\n{last_narration.strip()[-1500:]}\n\n" if last_narration.strip() else ""
    return ("You track where and when a story is. " + before + "\n\n" + earlier +
            "This turn:\n" + "\n".join(turn_lines)[-3000:] + "\n\n"
            f"Where is {name} at the end of this turn, and what time is it? Answer with one line of JSON: "
            '{"place": "...", "time": "..."}. Use "" for anything that hasn\'t changed. Name a place only '
            "if the text names it.")


async def where_when(model, state: WorldState, persona: PlayerCharacter, turn_lines: List[str],
                     last_narration: str = "") -> Optional[dict]:
    """{"place", "time"} ("" = unchanged) after a turn that should have moved the scene, or None
    when the call failed."""
    try:
        raw = await model.generate_answer(
            where_when_prompt(state, persona, turn_lines, last_narration),
            {"max_length": WHERE_WHEN_TOKENS, "temperature": 0.1, "top_p": 0.9, "rep_pen": 1.0})
    except Exception as exc:  # noqa: BLE001 — the extraction may still say
        log.warning("where-and-when failed: %s", exc)
        return None
    got = parse(raw)
    if not isinstance(got, dict):
        return None
    return {k: (got.get(k) if isinstance(got.get(k), str) else "").strip()[:120] for k in ("place", "time")}


# --------------------------------------------------------------------------
# The extraction prompt
# --------------------------------------------------------------------------
ONLY_THE_PLAYER = "a shared secret: only the player lets it out"


def build_prompt(state: WorldState, persona: PlayerCharacter, turn_lines: List[str],
                 candidates: List[LoreEntry], promote: Optional[List[str]] = None) -> str:
    """The extraction prompt. `promote` is the names a promotion may be suggested for
    (`promotion_candidates`); with none, the key is left out: promotions were 46% of what the
    model wrote here, and most were dropped (Whimsy #120). None asks about anyone, as before."""
    user = persona.name or "the player"
    people = []
    for m in state.cast.values():
        if m.role == "player" or m.status == "archived":
            continue
        where = {"present": "in the scene", "nearby": "nearby"}.get(m.presence, "not in the scene")
        people.append(f"{m.display_name} ({where}{', new this scene' if m.tier == 'ephemeral' else ''})")
    known = set(state.discovered_secret_ids) | {k.fact_id for k in state.knowledge
                                                if state.player() and k.character_id == state.player().id}
    here = [m.id for m in state.players() if m.presence == "present"]
    if len(state.players()) > 1:            # #7: new to any player character here is new
        known = {e.id for e in candidates
                 if all(knowledge.knows(e, state, mid) for mid in here)} if here else set()
    new_facts = [f"{e.id}: {e.name or e.id}" for e in candidates
                 if e.id not in known and e.visibility != "public"]
    facts = [f"{e.id}: {e.name or e.id}" for e in candidates]
    # Someone away whom the narration names: the model, which saw them in the last turns, takes them as
    # already here and never lists them (#166), so it is asked about them by name.
    away = [state.cast[mid].display_name for mid in away_named(state, persona, turn_lines)]
    return (
        "You keep the records for a role-playing campaign. Read the turn below and report only "
        "what CHANGED in it, as JSON. Use only names and fact ids from the lists. Leave out "
        "anything that did not clearly happen in this turn.\n\n"
        f"Player character: {user}\n"
        f"Place now: {state.location or 'unknown'}\nTime now: {calendar.when(state) or 'unknown'}\n"
        f"Characters: {'; '.join(people) or 'none'}\n"
        f"Facts {user} doesn't know yet (id: title): {'; '.join(new_facts) or 'none'}\n"
        f"Facts in play (id: title): {'; '.join(facts) or 'none'}\n\n"
        "The turn:\n" + "\n".join(turn_lines) + "\n\n"
        + (f"The records have {'; '.join(away)} not in the scene, but the turn names them. If it shows any of "
           "them here now (doing something, watching, spoken to), list them in \"arrived\".\n\n" if away else "")
        + "Answer with one JSON object on a single line, with no code fence and no line breaks. "
        "Every key is optional:\n"
        '{"time": "the new in-world time, only if time clearly passed",\n'
        f' "place": "the new place, only if {user} went somewhere else (another room counts)",\n'
        ' "arrived": ["names who came into the scene"], "left": ["names who left it"],\n'
        f' "found_out": ["ids from the facts {user} doesn\'t know yet, only if {user} clearly learned it in this turn"],\n'
        ' "told": [{"who": "name", "fact": "fact id"}] for someone who clearly learned a fact they didn\'t know,\n'

        ' "feelings": [{"from": "name", "to": "name", "note": "how from now feels about to, a few words"}]'
        + (',\n "promote": [{"name": "someone new this scene who now matters", "why": "a few words"}]}\n'
           if promote is None else
           ',\n "promote": [{"name": "one of: ' + "; ".join(promote) + ', only if they now matter", '
           '"why": "a few words"}]}\n' if promote else '}\n')
        + f"Never describe what {user} feels or decides. If nothing changed, answer {{}}."
    )


def parse(answer: str) -> Optional[dict]:
    """The first JSON object in the answer, or None."""
    text = (answer or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                esc = (ch == "\\") and not esc
                if ch == '"' and not esc:
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        out = json.loads(text[start:i + 1])
                    except ValueError:
                        break
                    return out if isinstance(out, dict) else None
        start = text.find("{", start + 1)
    return None


# --------------------------------------------------------------------------
# Validation and applying
# --------------------------------------------------------------------------
def _list(proposal: dict, key: str) -> list:
    v = proposal.get(key)
    return v[:MAX_ITEMS] if isinstance(v, list) else []


def _text(v, cap: int) -> str:
    return " ".join(str(v or "").split())[:cap] if isinstance(v, (str, int, float)) else ""


def _fact(v, by_id: Dict[str, LoreEntry]) -> Optional[LoreEntry]:
    """The fact a proposal names. The prompt lists facts as "id: title", and models copy
    the whole line back ("debt: The debt", measured on the port's live check, 2026-11-12),
    so the part before the colon counts too."""
    if not isinstance(v, str):
        return None
    v = v.strip()
    return by_id.get(v) or (by_id.get(v.split(":", 1)[0].strip()) if ":" in v else None)


def _norm(place: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", (place or "").lower().replace("the ", " ")))


def _same_place(new: str, old: str) -> bool:
    """"The pier" and "The pier/harbor area" are one place: a scene change there would send
    the passing cast away for nothing (measured on a live run, phase 8)."""
    a, b = _norm(new), _norm(old)
    # Starts-with only: "The archives in Caer Wenallt" is a move from "Caer Wenallt" (a
    # containment rule blocked two real moves on the second live run).
    return bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))


# Words too common to show which fact a turn is about.
_COMMON = {"about", "after", "again", "always", "another", "around", "because", "before", "being", "below",
           "between", "could", "every", "never", "other", "others", "people", "should", "since", "something",
           "someone", "their", "there", "these", "thing", "things", "those", "through", "under", "until",
           "where", "which", "while", "would", "years", "still", "first", "great", "little", "might"}


def _words(text: str) -> List[str]:
    return re.findall(r"[a-z]{5,}", re.sub(r"['\u2019]s\b", "", (text or "").lower()))


def _said(term: str, low: str) -> bool:
    """The term as a whole word or phrase, plural or past ("debts", "owed") included."""
    return bool(re.search(rf"(?<!\w){re.escape(term)}(?:s|es|d|ed)?(?!\w)", low))


def _secret_evidence(entry: LoreEntry, turn_text: str) -> bool:
    """Stronger proof for the player finding out a hidden fact (Whimsy, 2026-11-12: "Wren found
    out: The lantern debt" was accepted after Mara only said "some debts take longer", because a
    word of the fact's title, "lantern", was in the turn). Needs a key of the fact, and either
    a specific key (a phrase: "forty-first", "dark lantern") or a word only its content has
    ("bargain", "brother"): not a common word, and not a word of its own title or keys."""
    low = turn_text.lower()
    keys = [k.lower().strip() for k in entry.keys if len(k.strip()) >= 3]
    said = [k for k in keys if _said(k, low)]
    if not said:
        return False
    if any(" " in k or "-" in k for k in said):
        return True
    own = set(_words(entry.name or "")) | {w for k in keys for w in _words(k)}
    content = {w for w in _words(entry.content) if w not in _COMMON and w not in own}
    in_turn = {w[:6] for w in _words(turn_text)}
    return any(w[:6] in in_turn for w in content)


def _evidence(entry: LoreEntry, turn_text: str) -> bool:
    """The turn's own words name the fact: one of its keys, or a long word of its title."""
    low = turn_text.lower()
    keys = [k.lower() for k in entry.keys if len(k.strip()) >= 3]
    words = [w for w in re.findall(r"[a-z']{4,}", (entry.name or "").lower())
             if w not in {"the", "this", "that", "with", "from"}]
    return any(re.search(rf"(?<!\w){re.escape(k)}(?!\w)", low) for k in keys + words)


# Speech, one line at a time: an unclosed quote runs to the end of its line, so one stray mark can't
# shift every later pair.
_SPEECH = re.compile(r'["\u201c][^"\u201c\u201d\n]*(?:["\u201d]|$)', re.M)
NARRATOR_LABEL = "Narrator"                # service._turn_lines' label for untagged text


def _narrated(state: WorldState, turn_lines: List[str], persona: PlayerCharacter) -> str:
    """The turn's narration outside the speech, without the player's own line or the "Speaker: "
    label service._turn_lines puts before each segment (a speaker comes in by speaking; naming them
    there would ask about them again). Only a label that is a cast member's name or the narrator's
    is taken off: a later line of a segment can hold a colon of its own."""
    if turn_lines and turn_lines[0].startswith(f"{persona.name or 'Player'}:"):
        turn_lines = turn_lines[1:]                       # all of it: an action can have several lines
    lines = "\n".join(turn_lines).split("\n")
    labels = {NARRATOR_LABEL} | {m.display_name for m in state.cast.values()}
    out = []
    for line in lines:
        head, sep, rest = line.partition(": ")
        out.append(rest if sep and head in labels else line)
    return _SPEECH.sub(" ", "\n".join(out))


def away_named(state: WorldState, persona: PlayerCharacter, turn_lines: List[str]) -> List[str]:
    """Members the records have away (absent or nearby) whom the turn's narration names outside the
    speech, in cast order (#166)."""
    narrated = _narrated(state, turn_lines, persona)
    return [m.id for m in state.cast.values()
            if m.role != "player" and m.status != "archived" and m.presence != "present"
            and cast_mod.named_in(state, m.id, narrated)]


MAX_HERE_ASKS = 3                          # here-or-mentioned questions a turn, at most, for each of `ask_here`'s two lists


def build_here_prompt(persona: PlayerCharacter, turn_lines: List[str], name: str) -> str:
    user = persona.name or "the player"
    return ("Here is one turn of a role-playing story.\n\n" + "\n".join(turn_lines) + "\n\n"
            f"At the end of this turn, is {name} in the scene with {user}: there, doing something, watching, "
            "or being spoken to? Or only mentioned, remembered or talked about? "
            "Answer with one word: here or mentioned.")


async def ask_here(model, state: WorldState, persona: PlayerCharacter, turn_lines: List[str],
                   proposal: dict) -> List[str]:
    """Names of members away whom the turn names, not already listed as arrived, that a short
    question finds in the scene; added to `proposal["arrived"]` (mutated), to go through the arrival
    checks like any other. The extraction, which saw them in earlier turns, took them as already
    there and never listed them, even asked by name (#166: Morrow, perched on the player's
    shoulder). Someone the extraction gives a feeling comes first, since it took them as here; a
    feeling alone doesn't bring anyone in (they may only be remembered). A failed question is a no.

    Someone listed as arrived who doesn't speak may only be talked about ("Aunt Fiona will sense your power", #77). They
    are asked about too, as many again, and moved to `proposal["only_named"]` if the answer isn't here. If the question
    fails, the narration naming them is enough, and the player or a line of speech naming them isn't."""
    proposal.pop("only_named", None)                                   # ours to write, not the model's
    listed = {cast_mod.match(state, _text(n, 60)) for n in _list(proposal, "arrived") if isinstance(n, str)}
    felt = {cast_mod.match(state, _text(f.get("from"), 60)) for f in _list(proposal, "feelings")
            if isinstance(f, dict) and isinstance(f.get("from"), str)}
    shown = away_named(state, persona, turn_lines)
    turn_text = "\n".join(turn_lines)
    doubted = [m.id for m in state.cast.values()
               if m.id in listed and m.role != "player" and m.status != "archived"
               and m.presence != "present" and cast_mod.named_in(state, m.id, turn_text)]
    away = sorted((m for m in shown if m not in listed), key=lambda m: m not in felt)
    here, out = set(), []
    for mid in doubted[:MAX_HERE_ASKS] + away[:MAX_HERE_ASKS]:
        try:
            answer = await model.generate_answer(build_here_prompt(persona, turn_lines, state.cast[mid].display_name),
                                                 {"max_length": 4, "temperature": 0.0, "top_p": 1.0, "rep_pen": 1.0})
        except Exception:                  # noqa: BLE001 - no answer: they stay where the records have them
            if mid in doubted and mid not in shown:
                out.append(mid)
            continue
        if re.match(r"\W*here\b", answer or "", re.I):
            here.add(mid)
        elif mid in doubted:
            out.append(mid)
    if out:
        proposal["arrived"] = [n for n in _list(proposal, "arrived")
                               if not (isinstance(n, str) and cast_mod.match(state, _text(n, 60)) in out)]
        proposal["only_named"] = [state.cast[m].display_name for m in out]
    found = [state.cast[m].display_name for m in away if m in here]
    if found:
        proposal["arrived"] = _list(proposal, "arrived") + found
    return found


def apply(state: WorldState, proposal: Optional[dict], *, persona: PlayerCharacter,
          templates: Dict[str, Template], candidates: List[LoreEntry],
          speakers: List[str], turn_text: str, event_id: str,
          limits: Optional[scene_limits.TurnLimits] = None, shift: Optional[dict] = None,
          said: str = "") -> Report:
    """Apply what passes the checks to `state` (mutated). Returns what was accepted and
    what was rejected, with why. `limits` are the turn's scene limits (campaign/scene_limits.py);
    `said` is the player's action, which may ask for a long jump in time."""
    r = Report()
    # Minor characters who took no part in this turn fade, whatever the extraction says (Whimsy #125).
    took_part = set(speakers) | set(cast_mod.mentioned(state, turn_text))
    if limits is not None and limits.one_voice:
        took_part |= set(state.present())           # nobody fades for a turn they couldn't be in
    if limits is not None:
        took_part |= limits.rested                 # nor for one the narrator was told to leave out
    for mid, now in cast_mod.fade_quiet(state, took_part):
        name = state.cast[mid].display_name
        r.accepted.append(f"{name} stepped back (nearby)" if now == "nearby" else f"{name} left (quiet)")
    for mid in cast_mod.thin_room(state, took_part):
        r.accepted.append(f"{state.cast[mid].display_name} stepped back (nearby)")
    if not isinstance(proposal, dict):
        if proposal is not None:
            r.no(proposal, "not a JSON object")
        if not shift:
            return r
        proposal = {}                     # the heading or the where-and-when call still moves the scene
    player = state.player()
    pid = player.id if player else persona.id
    pids = {m.id for m in state.cast.values() if m.role == "player"} | {pid}     # every player character (#6)
    member_templates = {mid: templates[m.template_id] for mid, m in state.cast.items()
                        if m.template_id in templates}

    def who(name, item, *, allow_player=False) -> Optional[str]:
        mid = cast_mod.match(state, _text(name, 60)) if isinstance(name, str) else ""
        if not mid:
            r.no(item, f"{name!r} isn't in the cast")
            return None
        if mid in pids and not allow_player:
            r.no(item, "the player's character is the player's to move and feel")
            return None
        if state.cast[mid].status == "archived":
            r.no(item, f"{state.cast[mid].display_name} is archived")
            return None
        return mid

    # Who is here at the end of the turn: arrivals and departures first. An arrival has to be
    # in the turn (Whimsy #128): the model listed people the scene had just left behind. So does a
    # departure (#80): the model marked people as gone who walked on beside the player.
    # And a fuller room takes fewer newcomers (Whimsy #131): someone the player named, or who is
    # already here or speaking, comes in; anyone else only through the one open slot.
    # Someone the room turned away comes in if a turn soon after still shows them (#166); once
    # here, or after TURNED_AWAY_TURNS turns, they are a newcomer again.
    state.turned_away = {m: t for m, t in state.turned_away.items() if m in state.cast
                         and state.cast[m].presence != "present" and cast_mod.turned_away(state, m)}
    for n in _list(proposal, "only_named"):                  # `ask_here` found them only talked about (#77)
        r.no({"arrived": n}, "the turn only talks about them")
    arrived = []
    slot = limits is None or cast_mod.arrivals_open(state) or (
        limits.someone_arrives and state.last_arrival != state.scene_turn)
    for n in _list(proposal, "arrived"):
        if mid := who(n, {"arrived": n}):
            if not (mid in speakers or cast_mod.named_in(state, mid, turn_text)):
                r.no({"arrived": n}, "the turn doesn't name them")
            elif (limits is None or mid in speakers or state.cast[mid].presence == "present"
                  or mid in limits.invited or cast_mod.turned_away(state, mid)):
                arrived.append(mid)
            elif slot:
                slot = False
                arrived.append(mid)
            else:
                r.no({"arrived": n}, "the scene has no room for anyone new yet")
                state.turned_away.setdefault(mid, state.scene_turn)
    left = [m for n in _list(proposal, "left") if (m := who(n, {"left": n}))]
    both = set(arrived) & set(left)
    for mid in both:
        r.no({"arrived/left": state.cast[mid].display_name}, "both arrived and left in one turn")
    for mid in arrived:
        if mid not in both and cast_mod.arrive(state, mid):
            state.turned_away.pop(mid, None)
            state.last_arrival = state.scene_turn
            r.accepted.append(f"{state.cast[mid].display_name} arrived")
    for mid in left:
        if mid in both:
            continue
        if state.cast[mid].presence == "absent":
            r.no({"left": state.cast[mid].display_name}, "wasn't in the scene")
            continue
        if not cast_mod.shows_leaving(state, mid, turn_text):
            r.no({"left": state.cast[mid].display_name}, "the turn doesn't show them leaving")
            continue
        state.cast[mid].presence = "absent"
        r.accepted.append(f"{state.cast[mid].display_name} left")

    place = _text(proposal.get("place"), PLACE_CHARS)
    time = _text(proposal.get("time"), TIME_CHARS)
    # An expected shift's own place and time (the heading, else the where-and-when call) come before
    # the extraction's (Whimsy #147).
    place = _text((shift or {}).get("place"), PLACE_CHARS) or place
    time = _text((shift or {}).get("time"), TIME_CHARS) or time
    if place and _same_place(place, state.location):
        if place.lower() != (state.location or "").lower():
            r.no({"place": place}, "the same place, said differently")      # not a new scene
        place = ""
    if place and not scene_limits.place_allowed(limits, place):
        r.no({"place": place}, "the player didn't go anywhere")
        place = ""
    if place:
        # Who comes along: those who spoke or arrived this turn. Everyone else stays behind
        # (on the second live run nobody was ever reported leaving, so the whole cast
        # followed the player everywhere).
        along = [m for m in state.present() if m not in pids and (m in speakers or m in arrived
                                                             or (limits is not None and m in limits.plan_by))]
        r.disposed = cast_mod.change_scene(state, place, time or None, along, said)
        r.scene_changed = True
        r.accepted.append(f"the scene moved to {place}" + (f" ({time})" if time else ""))
    elif time and time != state.date:
        was = calendar.when(state)
        calendar.tell(state, time, said)
        if calendar.when(state) != was:
            r.accepted.append(f"time is now {calendar.when(state)}")

    by_id = {e.id: e for e in candidates}
    here = set(state.present()) | set(speakers)
    # Who finds out what the turn shows: the player character, or every one of them in the scene (#7).
    finders = [m.id for m in state.players() if m.presence == "present"] if len(state.players()) > 1 else [pid]

    for fid in _list(proposal, "found_out"):
        e = _fact(fid, by_id)
        if e is None:
            r.no({"found_out": fid}, "not one of this turn's facts")
        elif e.guarded:                       # a slip tells nobody (SHARED_SECRETS_PLAN.md D-9)
            r.no({"found_out": fid}, ONLY_THE_PLAYER)
        elif all(knowledge.knows(e, state, x, member_templates, persona if x == pid else None) for x in finders):
            r.no({"found_out": fid}, "the player already knows it")
        elif not (_secret_evidence(e, turn_text) if e.visibility != "public" else _evidence(e, turn_text)):
            r.no({"found_out": fid}, "the turn doesn't show it")
        else:
            # Each player character here finds it out, and nobody else (#7, D-9).
            new = [x for x in finders
                   if not knowledge.knows(e, state, x, member_templates, persona if x == pid else None)]
            if fid not in state.discovered_secret_ids:
                state.discovered_secret_ids.append(fid)
            state.undiscovered_secret_ids = [x for x in state.undiscovered_secret_ids if x != fid]
            for x in new:
                state.knowledge.append(CharacterKnowledge(character_id=x, fact_id=fid, event_id=event_id))
            who_found = (persona.name or "the player") if new == [pid] else \
                knowledge._joined([state.cast[x].display_name for x in new])
            r.accepted.append(f"{who_found} found out: {e.name or fid}")

    for item in _list(proposal, "told"):
        if not isinstance(item, dict):
            r.no(item, "not an object")
            continue
        mid = who(item.get("who"), item)
        e = _fact(item.get("fact"), by_id)
        if mid is None:
            continue
        if e is None:
            r.no(item, "not one of this turn's facts")
            continue
        if e.guarded:
            r.no(item, ONLY_THE_PLAYER)
            continue
        if mid not in here:
            r.no(item, f"{state.cast[mid].display_name} wasn't in the scene")
            continue
        knowers = knowledge.knowers(e, state, member_templates, persona)
        if mid in knowers or knowledge.EVERYONE in knowers:
            r.no(item, f"{state.cast[mid].display_name} already knows it")
            continue
        path = (knowers & (here | {pid})) - {mid}
        if pid in path and not knowledge.player_knows(e, state, persona, member_templates):
            path.discard(pid)
        path |= {x for x in finders if x != mid and knowledge.knows(e, state, x, member_templates)}   # #7
        if not path:
            r.no(item, "nobody in the scene knew it to tell")
            continue
        if not _evidence(e, turn_text):
            r.no(item, "the turn doesn't mention it")
            continue
        state.knowledge.append(CharacterKnowledge(character_id=mid, fact_id=e.id, event_id=event_id))
        r.accepted.append(f"{state.cast[mid].display_name} learned: {e.name or e.id}")

    for item in _list(proposal, "feelings"):
        if not isinstance(item, dict):
            r.no(item, "not an object")
            continue
        src = who(item.get("from"), item)
        dst = who(item.get("to"), item, allow_player=True)
        note = _text(item.get("note"), FEELING_CHARS)
        if src is None or dst is None:
            continue
        if src == dst or not note:
            r.no(item, "a feeling needs someone else and a note")
            continue
        if src not in here:
            r.no(item, f"{state.cast[src].display_name} wasn't in the scene")
            continue
        e = state.edge(src, dst)
        if e is None:
            e = RelationshipEdge(source=src, target=dst)
            state.edges.append(e)
        e.note = note
        if dst in pids:
            e.has_met = True
        e.event_ids = (e.event_ids + [event_id])[-12:]
        r.accepted.append(f"{state.cast[src].display_name} → {state.cast[dst].display_name}: {note}")

    for item in _list(proposal, "promote"):
        if not isinstance(item, dict):
            r.no(item, "not an object")
            continue
        mid = who(item.get("name"), item)
        if mid is None:
            continue
        if suggest(state, mid, _text(item.get("why"), WHY_CHARS) or "matters to the story", event_id):
            r.accepted.append(f"suggested: promote {state.cast[mid].display_name}")
        else:
            r.no(item, f"{state.cast[mid].display_name} can't go higher or is already suggested")
    return r


NEXT_TIER = {"ephemeral": "associate", "associate": "side"}


def promotion_candidates(state: WorldState, speakers: List[str], turn_text: str) -> List[str]:
    """Members a promotion could be suggested for after this turn (Whimsy #120): one step below
    side, not archived, not the player, in the turn (they spoke or are named in it), and not
    already suggested or dismissed for that step. At most MAX_ITEMS, speakers first."""
    named = cast_mod.mentioned(state, turn_text)
    out = []
    for mid in list(dict.fromkeys(list(speakers) + named)):
        m = state.cast.get(mid)
        if m is None or m.role == "player" or m.status == "archived" or m.tier not in NEXT_TIER:
            continue
        to = NEXT_TIER[m.tier]
        if to in state.declined.get(mid, []):
            continue
        if any(x.member_id == mid and x.to_tier == to for x in state.suggestions):
            continue
        out.append(mid)
    return out[:MAX_ITEMS]


def suggest(state: WorldState, member_id: str, why: str, event_id: str = "") -> bool:
    """Suggest promoting a member one step (the player decides). False when there's no step up,
    the same suggestion is already waiting, or the player already dismissed it: a dismissed
    suggestion used to come back the next turn (Whimsy #112). The player can still promote from
    the cast."""
    m = state.cast.get(member_id)
    if m is None or m.tier not in NEXT_TIER or m.status == "archived":
        return False
    to = NEXT_TIER[m.tier]
    if to in state.declined.get(member_id, []):
        return False
    if any(s.member_id == member_id and s.to_tier == to for s in state.suggestions):
        return False
    state.suggestions.append(PromotionSuggestion(member_id=member_id, to_tier=to, why=why,
                                                 event_id=event_id))
    return True
