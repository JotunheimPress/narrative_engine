"""Habits a campaign character has fallen into, so the narrator can break them (WHIMSY_PARITY_PLAN.md
S-19; Whimsy #132, and #147's `narrator_habits`).

The repetition guard (`narrator.dry_window`) stops long exact copies. It doesn't stop a
formula: on the Haldon campaign (2026-11-18) Hermione opened five turns running with "has gone
very still" or "has gone completely still", and one changed word gets past it. This reads each
character's own paragraphs in their last few turns and names what has become a habit. Someone who is
only scenery (a raven who tilts its head in 44 turns of 63) is left out of a turn instead: `to_rest`.
"""
from __future__ import annotations

import re
from collections import defaultdict

from campaign import cast as cast_mod
from campaign.models import Event, WorldState

TURNS_READ = 6                # a character's latest turns that are compared
NARRATIONS_READ = 30          # how far back to look for them
MIN_TURNS = 2                 # in this many of them, it's a habit
PHRASES_EACH = 3
PEOPLE_MAX = 3
_FILLER = {"about", "after", "again", "before", "being", "could", "from", "have", "into", "just",
           "like", "more", "much", "only", "over", "some", "than", "that", "their", "them", "then",
           "there", "these", "they", "this", "through", "very", "were", "what", "when", "where",
           "which", "while", "with", "would", "your"}
_PRONOUNS = {"he", "she", "they", "his", "her", "their"}
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
_BREAKS = re.compile(r"[|.!?;:,\u2014\u2013\n]")
_WORD = re.compile(r"[a-z]+(?:['’][a-z]+)?")
_STAMMER = re.compile(r"\b([A-Za-z]+(?:['’][a-z]+)?)(?:\.\.\.|…)\s+\1\b", re.I)


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def _name_words(state: WorldState) -> set[str]:
    out = set()
    for m in state.cast.values():
        for name in [m.display_name, *m.aliases]:
            out.update(_words(name))
    return out


def _bare(word: str) -> str:
    return re.sub(r"['’]s$", "", word)


def _opening(text: str, own: set[str]) -> list[str]:
    """The first words of their narration, without their own name or a leading pronoun."""
    first = re.split(r"(?<=[.!?])\s+", _QUOTED.sub(" ", text).strip(), maxsplit=1)[0]
    words = _words(first)
    while words and (_bare(words[0]) in own or words[0] in _PRONOUNS):
        words.pop(0)
    return words


def _turns_of(events: list[Event], state: WorldState, member_id: str) -> list[str]:
    """Their paragraphs, one string per turn they appeared in, newest first."""
    ids = {member_id, *(old for old, new in state.merged.items() if new == member_id)}
    out = []
    narrations = [e for e in events if e.type == "narration"][-NARRATIONS_READ:]
    for e in reversed(narrations):
        text = "\n".join(s.get("text", "") for s in e.payload.get("segments") or []
                         if s.get("member_id") in ids)
        if text.strip():
            out.append(text)
            if len(out) == TURNS_READ:
                break
    return out


def _worn_phrases(turns: list[str], names: set[str]) -> list[str]:
    seen: dict[str, set] = defaultdict(set)
    for i, text in enumerate(turns):
        # Within one stretch of narration: a run must not jump over a line of dialogue.
        for piece in _BREAKS.split(_QUOTED.sub(" | ", text)):
            words = _words(piece)
            for n in range(4, 8):
                for j in range(len(words) - n + 1):
                    run = words[j:j + n]
                    if ({_bare(w) for w in run} & names
                            or not any(len(w) > 4 and w not in _FILLER for w in run)):
                        continue
                    seen[" ".join(run)].add(i)
    ranked = sorted(((len(v), len(k), k) for k, v in seen.items() if len(v) >= MIN_TURNS), reverse=True)
    out: list[str] = []
    for _, _, phrase in ranked:
        if not any(phrase in kept or kept in phrase for kept in out):
            out.append(phrase)
        if len(out) == PHRASES_EACH:
            break
    return out


def habits_of(events: list[Event], state: WorldState, member_id: str) -> list[str]:
    """What this character keeps doing, as short quotable descriptions, strongest first."""
    m = state.cast.get(member_id)
    if m is None:
        return []
    turns = _turns_of(events, state, member_id)
    if len(turns) < MIN_TURNS:
        return []
    own = {_bare(w) for name in [m.display_name, *m.aliases] for w in _words(name)}
    out = []
    openings = [_opening(t, own) for t in turns]
    keys = [" ".join(w[:2]) for w in openings if len(w) >= 2]
    common = max(keys, key=keys.count, default="")      # ties: the most recent
    if common and keys.count(common) >= MIN_TURNS:
        latest = next(w for w in openings if " ".join(w[:2]) == common)
        out.append(f'opening with "{" ".join(latest[:5])}"')
    names = _name_words(state)
    opened = out[0] if out else ""
    out += [f'"{p}"' for p in _worn_phrases(turns, names) if p not in opened]
    stammers = defaultdict(int)
    for t in turns:
        for w in {x.lower() for x in _STAMMER.findall(t)}:
            stammers[w] += 1
    for w, n in sorted(stammers.items(), key=lambda kv: -kv[1]):
        if n >= MIN_TURNS:
            out.append(f'stammering "{w}... {w}"')
            break
    return out


REST_WITHIN = 3               # shown in the last this many narrations: rest them; then they may come back
REST_SILENT = 2               # and silent in their last this many appearances
_EVERYONE = re.compile(r"\b(?:every(?:one|body)|all of (?:you|them)|you all|the (?:others|group|table))\b", re.I)
_THE = re.compile(r"^\W*the\s+([a-z]+)", re.I)
_SENT = re.compile(r"(?<=[.!?])\s+")


def _stands_for(events: list[Event], state: WorldState, member_id: str) -> str:
    """The word the story calls them by besides their name ("The raven on Brian's shoulder..."), read from how
    their own paragraphs open; "" if none does twice."""
    found = [m.group(1).lower() for t in _turns_of(events, state, member_id) for line in t.split("\n")
             if (m := _THE.match(line))]
    word = max(found, key=found.count, default="")
    return word if found.count(word) >= 2 else ""


def _shown(narration: Event, ids: set, word: str, named: re.Pattern) -> tuple[str, bool]:
    """(what one narration shows of a member: their paragraphs and the untagged sentences about them,
    whether they speak in it)."""
    out, speaks = [], False
    for s in narration.payload.get("segments") or []:
        text = s.get("text", "")
        if s.get("member_id") in ids:
            out.append(text)
            speaks = speaks or bool(_QUOTED.search(text))
        elif not s.get("member_id") and not s.get("speaker"):
            out += [x for x in _SENT.split(text) if named.search(_QUOTED.sub(" ", x))
                    or (word and re.match(rf"\W*the\s+{word}\b", x, re.I))]
    return "\n".join(out), speaks


def to_rest(events: list[Event], state: WorldState, asked: str, keep: str = "") -> list[str]:
    """Who the narrator should leave out this turn: members in the scene who have become scenery. They said
    nothing in their last REST_SILENT appearances, those repeat themselves, and one was in the last
    REST_WITHIN narrations (so a rested member may come back after that). Telling the model which phrases to
    avoid doesn't work for them: a raven who is in every turn has only its head to tilt. Nobody `asked` (the
    player's words and note) names, no one held or in conversation, not `keep` (the core AI), and always
    someone left to answer."""
    here = [mid for mid in state.present() if state.cast[mid].role != "player" and mid != keep]
    if _EVERYONE.search(asked or "") or len(here) < 2:
        return []
    named_now = set(cast_mod.mentioned(state, asked))
    narrations = [e for e in events if e.type == "narration"][-NARRATIONS_READ:]
    out = []
    for mid in here:
        m = state.cast[mid]
        if mid in named_now or m.held or m.pinned:
            continue
        word = _stands_for(events, state, mid)
        if word and re.search(rf"\b{word}\b", asked or "", re.I):
            continue
        ids = {mid, *(old for old, new in state.merged.items() if new == mid)}
        keys = [k for k, v in cast_mod.name_index(state).items() if v == mid]
        named = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, keys)) + r")(?!\w)", re.I) if keys else re.compile("(?!)")
        seen = [(i, *_shown(e, ids, word, named)) for i, e in enumerate(reversed(narrations))]
        seen = [(i, text, speaks) for i, text, speaks in seen if text.strip()][:TURNS_READ]
        if len(seen) < REST_SILENT or seen[0][0] >= REST_WITHIN or any(s for _, _, s in seen[:REST_SILENT]):
            continue
        if habits_of(events, state, mid) or _worn_phrases([t for _, t, _ in seen], _name_words(state)):
            out.append(mid)
    return out if len(out) < len(here) else []


_HEADING_LINE = re.compile(r"^\s*#.*$", re.M)


ASKED_MIN_WORDS = 4           # "Why?" and "You do?" may come again
ASKED_ALONE, ASKED_EACH = 6, 3      # questions quoted to a character's own writer, and for each of several to the narrator
ASKED_CHARS = 160
_SPOKEN_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def _speech(text: str) -> list[str]:
    return [q[1:-1].strip() for q in _QUOTED.findall(text or "")]


def asked_before(events: list[Event], state: WorldState, member_id: str) -> list[str]:
    """The questions this character has put in their latest turns, newest first, each once however it is worded around
    ("So when do you mean to sell the boat?", "When do you mean to sell the boat?") (#78)."""
    out: list[str] = []
    keys: list[str] = []
    for turn in _turns_of(events, state, member_id):
        for said in reversed(_speech(turn)):
            for q in reversed(_SPOKEN_SENTENCE.split(said)):
                words = _words(q)
                key = f" {' '.join(words)} "
                if not q.rstrip().endswith("?") or len(words) < ASKED_MIN_WORDS or len(q) > ASKED_CHARS \
                        or any(key in k or k in key for k in keys):
                    continue
                keys.append(key)
                out.append(" ".join(q.split()))
    return out


def set_phrases(events: list[Event], state: WorldState, member_id: str) -> list[str]:
    """Runs of words they have said aloud in more than one of their latest turns. Not what is inside a question:
    `asked_before` has those."""
    spoken = [" ".join(f'{s} |' for said in _speech(t) for s in _SPOKEN_SENTENCE.split(said) if not s.rstrip().endswith("?"))
              for t in _turns_of(events, state, member_id)]
    return _worn_phrases(spoken, _name_words(state))


def already_line(events: list[Event], state: WorldState, here: list[str], each: int) -> str:
    """What those who may speak have asked and said before, as used up (#78: asked for advice, a
    character put the question of the turn before again instead)."""
    parts = []
    for mid in here:
        name, bits = state.cast[mid].display_name, []
        if asked := asked_before(events, state, mid)[:each]:
            bits.append("asked " + " ".join(f'"{q}"' for q in asked))
        if said := set_phrases(events, state, mid):
            bits.append("said " + ", ".join(f'"{p}"' for p in said))
        if bits:
            parts.append(f"{name} has already {' and '.join(bits)}.")
        if len(parts) == PEOPLE_MAX:
            break
    if not parts:
        return ""
    return " ".join(parts) + (" All of that is used up: don't ask or say it again, in these words or others. Go by the "
                              "answers already given; where there was none, make none up. Say something new.")


_ADVICE = r"(?:advice|counsel|council|guidance|opinion|thoughts|view|take|input|suggestions?|recommendations?)"
_PLAIN_ADVICE = r"(?:advice|counsel|guidance)"                        # asked for without "your" or "some"
_WHOSE = r"(?:your|some|any|his|her|their|a bit of|a little)"
_ASKS_ADVICE = re.compile(
    rf"\b(?:want(?:ed)?|need(?:ed)?|(?:would|['’]d) (?:like|love|value|appreciate)|seek(?:ing)?|came for|come for|(?:could|can) use|"
    rf"hop(?:ed|ing) for|(?:give|offer) (?:me|us)|asks?\b(?:(?!\bme\b)[^.!?\n]){{0,40}}? for|asking\b(?:(?!\bme\b)[^.!?\n]){{0,40}}? for)"
    rf"\s+(?:to (?:hear|have|get) )?(?:{_WHOSE}\s+(?:\w+\s+)?{_ADVICE}|{_PLAIN_ADVICE})\b"
    rf"|\bany\s+(?:{_ADVICE}|ideas?)\b[^.!\n]*\?|\byour\s+(?:{_ADVICE}|ideas?)\s*\?"
    rf"|\bwhat(?:['’]s| is| are)\s+your\s+(?:\w+\s+)?{_ADVICE}\b"
    r"|\bwhat (?:do|would) you (?:suggest|advise|recommend|think(?:\s+(?:i|we) (?:should|ought|could)\b"
    r"|(?!\s+(?:you|i|he|she|they|we|it|this|that)\b)))"
    r"|\bwhat would you do\b[^.!\n]*\?"
    r"|\bwhat (?:should|shall|do) (?:i|we) (?:do|say|tell)\b"
    r"|\b(?:tell (?:me|us)|(?:don['’]?t|do not) know|not sure|unsure) what (?:to (?:do|say)|(?:i|we) should (?:do|say))\b"
    r"|\bhow (?:should|shall) (?:i|we) (?:handle|approach|go about|deal|play|tell|do)\b"
    r"|\bhow would you (?:handle|approach|go about|deal|play)\b"
    r"|(?<!why )(?<!how )\bshould i\b(?!\s+(?:know|recogni[sz]e|care|believe|have|be (?:worried|afraid|sorry|scared|flattered|offended)))"
    r"[^.!\n]*\?"
    r"|\b(?:advise|counsel) (?:me|us)\b|\bhelp (?:me|us) (?:decide|choose)\b", re.I)
# A "no" earlier in the same clause: "I don't think I need your advice". Not "I don't know" or "Don't you have any advice?".
_REFUSES = re.compile(r"\b(?:don['’]?t|do not|didn['’]?t|did not|won['’]?t|never|no longer|hardly|not|without)\b"
                      r"(?!\s+(?:you|know|sure|certain|understand|see)\b)[^.!?;,\n]*$", re.I)


def asks_advice(action: str) -> bool:
    """Whether the player's action asks somebody what to do or what they think of it. Not "I don't need your advice",
    "Tom asked me for advice" or a question about them ("What did you do?")."""
    return any(not _REFUSES.search((action or "")[:m.start()]) for m in _ASKS_ADVICE.finditer(action or ""))


def advice_line(action: str, user: str, name: str = "") -> str:
    """For a turn that asks for advice: give some (#78). `name` is the one who writes alone; "" for the narrator."""
    if not asks_advice(action):
        return ""
    who = name or "Whoever is asked"
    return (f"{user} is asking for advice. {who} gives it now: the first thing they say aloud is what {user} should do, as a "
            "plain piece of advice that could be followed, and then why, as only they would put it. Agreeing, praising, "
            "promising support, weighing how hard it is or asking something back is not advice. Don't end on a question.")


def narrator_habits(events: list[Event], state: WorldState) -> list[str]:
    """The narrator's own habits, from the untagged paragraphs of its last turns (2026-12-03: six turns in
    a row opened "The Great Hall remains bathed in … morning light" and closed on "The morning light
    continues to shift…"). The opening is read from each turn's first untagged paragraph."""
    narrations = [e for e in events if e.type == "narration" and e.source == "model"][-NARRATIONS_READ:]
    turns, openings = [], []
    for e in reversed(narrations):
        own = [_HEADING_LINE.sub("", s.get("text", "")).strip() for s in e.payload.get("segments") or []
               if not s.get("member_id") and not s.get("speaker")]
        own = [t for t in own if t]
        if not own:
            continue
        turns.append("\n".join(own))
        openings.append(_opening(own[0], set()))
        if len(turns) == TURNS_READ:
            break
    if len(turns) < MIN_TURNS:
        return []
    out = []
    keys = [" ".join(w[:3]) for w in openings if len(w) >= 3]
    common = max(keys, key=keys.count, default="")
    if common and keys.count(common) >= MIN_TURNS:
        latest = next(w for w in openings if " ".join(w[:3]) == common)
        out.append(f'opening with "{" ".join(latest[:6])}"')
    opened = out[0] if out else ""
    out += [f'"{p}"' for p in _worn_phrases(turns, _name_words(state)) if p not in opened]
    return out


def prompt_line(events: list[Event], state: WorldState, voice: str = "", resting=(), first=(), not_ours=()) -> str:
    """The note for this turn; "" when there's nothing to say. `voice` is the core AI, who
    writes only for themselves. `resting` (`to_rest`) are left out of the turn, so their phrases aren't
    quoted: that would only show the model the line again. `first` are those the player speaks to, and `not_ours` those
    somebody else writes (the GM, or a writer of their own): for what has been asked already."""
    here = [voice] if voice else [mid for mid in state.present() if state.cast[mid].role != "player" and mid not in resting]
    worn = [(state.cast[mid].display_name, h) for mid in here if (h := habits_of(events, state, mid))]
    worn.sort(key=lambda x: -len(x[1]))
    parts = []
    if not voice and (mine := narrator_habits(events, state)):
        parts.append(f"The narration has fallen into habits: {', '.join(mine)}. Don't write these this turn.")
    if worn:
        said = "; ".join(f"{name}: {', '.join(h)}" for name, h in worn[:PEOPLE_MAX])
        parts.append(f"Recent turns have fallen into habits. {said}. Don't use these this turn. Give "
                     "them a different kind of response: they might disagree, change the subject, "
                     "get on with something else, or say nothing.")
    if already := already_line(events, state, sorted((m for m in here if m not in not_ours), key=lambda m: m not in first),
                               ASKED_ALONE if voice else ASKED_EACH):
        parts.append(already)
    names = [state.cast[mid].display_name for mid in state.present() if mid in resting]
    if names and not voice:
        parts.append(f"Leave {' and '.join(names)} out of this turn: they are still there, but don't describe "
                     "or mention them unless the player's action involves them.")
    if not voice and len(here) >= 2:
        parts.append("Not everyone has to react to everything; let some people stay quiet.")
    return " ".join(parts)
