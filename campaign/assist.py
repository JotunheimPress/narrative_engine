"""Help for the player outside a turn (#33, MYTHWARDEN_GM_PLAN.md S-7): "Write for me", suggested
next moves, and a recap. None of it is stored.

Every prompt here is built from the player's view only, so nothing in an answer can come from what
the player may not see:
- the player character as the player wrote them, without their secrets (those are the narrator's);
- the place, the date, and the names of who is here;
- the facts the player knows (`knowledge.player_knows`);
- the story as the player saw it (`export.PLAYER_EVENTS`).
Never the narrator's notes, NPC templates, memories, ties or secrets, or the story summary.
"""
from __future__ import annotations

import re
from collections import OrderedDict
from typing import List, Optional, Tuple

from campaign import calendar, knowledge
from campaign.export import PLAYER_EVENTS
from campaign.models import Event, LoreEntry, PlayerCharacter, WorldState
from campaign.player import about_user

KINDS = ("write", "suggest")
STORY_CHARS = 6000            # the most recent story the prompt carries
FACTS_MAX, FACT_CHARS = 12, 300
SUGGESTIONS, SUGGESTION_CHARS = 3, 120
WRITE_CHARS = 600
RECAP_WORDS = 300
RECAP_CACHE = 100
WRITE_OFF = ("Write for me is off for this character: their actions, words and thoughts are the "
             "player's alone. Turn some on under Guard my character.")

_QUOTE = re.compile(r'["“][^"“”]*["”]')
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)]|\(\d+\))\s*")
# What a chat model puts before its answer (the prompt goes as a ChatML user turn): "Here are three
# things Wren could do next:", "Sure!", "I'll now write …:", and labels such as "Recap:".
_PREAMBLE = re.compile(
    r"^\s*(?:(?:sure|okay|ok|certainly|of course)\s*[!.,]|(?:here(?:'s| is| are)|i'll|i will|below)\b[^\n:]{0,120}:"
    r"|(?:recap|summary|suggestions?|next moves?|[^\n:]{1,40}'s next move)\s*:)\s*",
    re.IGNORECASE)
_MARKUP = re.compile(r"\*\*|__|^\s*#+\s*", re.MULTILINE)
ONLY = "Reply with only that: no preamble, no list of what you did, no explanation, no markdown."


def _clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    if len(text) <= n:
        return text
    cut = text[:n].rsplit(" ", 1)[0]
    return (cut or text[:n]).rstrip(",;: ") + "…"


def story_lines(events: List[Event], player: PlayerCharacter, state: Optional[WorldState] = None) -> List[str]:
    """The story as the player saw it, one line per action or narration. An action by one of several players
    (#6) is under its own actor's name, from `state`."""
    name = player.name or "Player"
    out = []
    for e in events:
        if e.type not in PLAYER_EVENTS:
            continue
        text = " ".join(str(e.payload.get("text") or "").split())
        if not text:
            continue
        actor = e.payload.get("actor") or ""
        who = state.cast[actor].display_name if state is not None and actor in state.cast else name
        out.append(f"{who}: {text}" if e.type == "player_action" else text)
    return out


def unwrap(answer: str) -> str:
    """The answer without markdown, or a preamble or label before it."""
    text = _MARKUP.sub("", answer or "").strip()
    while True:
        cut = _PREAMBLE.sub("", text, count=1)
        if cut == text:
            return text
        text = cut


def _recent(lines: List[str], chars: int) -> str:
    kept, used = [], 0
    for line in reversed(lines):
        if used + len(line) > chars:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(reversed(kept))


def known_facts(lore: List[LoreEntry], state: WorldState, player: PlayerCharacter, templates,
                viewer: Optional[str] = None) -> List[str]:
    out = []
    for e in lore:
        if len(out) >= FACTS_MAX:
            break
        if e.enabled and e.content.strip() and (knowledge.knows(e, state, viewer, templates, player)
                                                if viewer is not None else
                                                knowledge.player_knows(e, state, player, templates)):
            out.append(f"- {e.name or e.id}: {_clip(e.content, FACT_CHARS)}")
    return out


def player_context(state: WorldState, player: PlayerCharacter, events: List[Event], lore: List[LoreEntry],
                   templates, viewer: Optional[str] = None) -> str:
    """What the player can see, as prompt text. `viewer`: the member `player` plays, with several players (#6):
    the others here are named, and the facts and events are theirs. `events` are already the viewer's."""
    user = player.name or "the player"
    here = [state.cast[m].display_name for m in state.present()
            if m in state.cast and (state.cast[m].role != "player" or (viewer is not None and m != viewer))]
    parts = [x for x in (about_user(player, "", user),
                         "\n".join(x for x in (f"Place: {state.location}" if state.location else "",
                                               f"Date: {calendar.when(state)}" if calendar.when(state) else "") if x),
                         f"Here with {user}: {', '.join(here)}" if here else f"{user} is alone here.") if x]
    facts = known_facts(lore, state, player, templates, viewer)
    if facts:
        parts.append(f"What {user} knows:\n" + "\n".join(facts))
    story = _recent(story_lines(events, player, state), STORY_CHARS)
    if story:
        parts.append(f"The story so far, as {user} saw it (most recent last):\n{story}")
    return "\n\n".join(parts)


def allowed(player: PlayerCharacter) -> List[str]:
    c = player.control
    return [w for on, w in ((c.actions, "actions"), (c.dialogue, "spoken words"), (c.thoughts, "thoughts")) if on]


def _system(context: str, player: PlayerCharacter, task: str) -> str:
    """What the player can see first and the task last, so Write for me and suggestions share
    their prompt up to the task and KoboldCPP reuses it (Whimsy #126)."""
    user = player.name or "the player"
    return (f"You help the player of {user} in a role-playing campaign. Here is everything "
            f"{user}'s player can see:\n\n{context}\n\n{task}")


def write_messages(context: str, player: PlayerCharacter, hint: str) -> List[dict]:
    """Chat messages, as the narrator's are: the model this was checked on (S-8) followed a system
    message well, and echoed the rules back when they came as one user prompt."""
    user = player.name or "the player"
    may = allowed(player)
    never = [w for w in ("actions", "spoken words", "thoughts") if w not in may]
    style = f" Write in {user}'s own style: {player.writing_style}." if player.writing_style.strip() else ""
    task = (f"When asked, you write {user}'s next move as the player would type it: one short paragraph, "
            f"first person. Include only {user}'s {' and '.join(may)}"
            + (f"; no {' and no '.join(never)}" if never else "") + ". "
            f"Never decide anything that changes the story, never write what anyone else says or does, "
            f"and never mention anything the player can't see.{style} {ONLY}")
    ask = f"Write {user}'s next move." + (f" My idea for it: {_clip(hint, 400)}" if hint.strip() else "")
    return [{"role": "system", "content": _system(context, player, task)}, {"role": "user", "content": ask}]


def suggest_messages(context: str, player: PlayerCharacter) -> List[dict]:
    user = player.name or "the player"
    task = (f"When asked, you suggest {SUGGESTIONS} different things {user} could do next, one per line, "
            f"each a short sentence in the second person, under {SUGGESTION_CHARS} characters, using only "
            f"what the player can see. {ONLY}")
    return [{"role": "system", "content": _system(context, player, task)},
            {"role": "user", "content": f"What could {user} do next? Just the {SUGGESTIONS} lines."}]


# Words of the instructions, not of a story: an answer with one of them echoed the rules back.
_ECHO = re.compile(r"\b(?:preamble|markdown|first[- ]person|pov|my reply|in character|the player's idea|"
                   r"second person|one short paragraph|(?:don't|do not|never) (?:decide|write|mention))\b",
                   re.IGNORECASE)


def echoes(text: str) -> bool:
    return bool(_ECHO.search(text or ""))


def recap_prompt(lines: List[str], player: PlayerCharacter) -> str:
    user = player.name or "the player"
    pronouns = " ".join((getattr(player, "pronouns", "") or "").split())
    who = f" ({user}'s pronouns: {pronouns})" if pronouns else ""
    return (f"Here is a role-playing campaign as {user} saw it{who}, in order:\n\n" + "\n".join(lines) + "\n\n"
            f"Write a recap of it for {user}'s player in at most {RECAP_WORDS} words, in the past tense. "
            f"Use only what is written above; add nothing. One or two plain paragraphs. {ONLY}")


def tidy_write(answer: str, player: PlayerCharacter) -> str:
    """The answer kept to what `control` allows. Spoken words go when dialogue is off; when only
    dialogue is on, only the quoted words stay."""
    text = " ".join(unwrap(answer).split())
    c = player.control
    if not c.dialogue:
        text = " ".join(_QUOTE.sub(" ", text).split())
    elif not (c.actions or c.thoughts):
        text = " ".join(_QUOTE.findall(text))
    return _clip(text, WRITE_CHARS)


def parse_suggestions(answer: str) -> List[str]:
    out = []
    for line in unwrap(answer).splitlines():
        line = unwrap(_BULLET.sub("", line)).strip().strip('"')
        if line.endswith(":") or echoes(line):        # a heading, or the rules said back
            continue
        if line and line not in out:
            out.append(_clip(line, SUGGESTION_CHARS))
        if len(out) == SUGGESTIONS:
            break
    return out


def words(text: str, n: int = RECAP_WORDS) -> str:
    w = (text or "").split()
    return " ".join(w[:n]) + ("…" if len(w) > n else "")


class RecapCache:
    """The last RECAP_CACHE recaps, by what they were made from."""

    def __init__(self, size: int = RECAP_CACHE):
        self.size, self.items = size, OrderedDict()

    def get(self, key: Tuple) -> Optional[str]:
        if key in self.items:
            self.items.move_to_end(key)
            return self.items[key]
        return None

    def put(self, key: Tuple, text: str) -> None:
        self.items[key] = text
        self.items.move_to_end(key)
        while len(self.items) > self.size:
            self.items.popitem(last=False)
