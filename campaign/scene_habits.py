"""Habits a campaign character has fallen into, so the narrator can break them (WHIMSY_PARITY_PLAN.md
S-19; Whimsy #132, and #147's `narrator_habits`).

The repetition guard (`narrator.dry_window`) stops long exact copies. It doesn't stop a
formula: on the Haldon campaign (2026-11-18) Hermione opened five turns running with "has gone
very still" or "has gone completely still", and one changed word gets past it. This reads each
character's own paragraphs in their last few turns and names what has become a habit.
"""
from __future__ import annotations

import re
from collections import defaultdict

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


_HEADING_LINE = re.compile(r"^\s*#.*$", re.M)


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


def prompt_line(events: list[Event], state: WorldState, voice: str = "") -> str:
    """The note for this turn; "" when there's nothing to say. `voice` is the core AI, who
    writes only for themselves."""
    here = [voice] if voice else [mid for mid in state.present() if state.cast[mid].role != "player"]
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
    if not voice and len(here) >= 2:
        parts.append("Not everyone has to react to everything; let some people stay quiet.")
    return " ".join(parts)
