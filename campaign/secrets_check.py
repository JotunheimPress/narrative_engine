"""Whether what is written gives a shared secret away (SHARED_SECRETS_PLAN.md D-7, D-9).

`hints` reads one writer's part before it is shown, `states` the player's own action. Both are one short model
call, and both fall to the safe side: a part that can't be judged counts as giving it away, and an action that
can't be judged tells nobody anything.
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Set

from campaign import guard
from campaign.knowledge import Guarded
from campaign.ports import Model

log = logging.getLogger(__name__)
PARAMS = {"max_length": 32, "temperature": 0.1, "top_p": 0.9, "rep_pen": 1.0}
REWRITE = ("Your last version gave something away that must stay hidden, or hinted there was something to hide: "
           "{lines} Write it again without that. No hints, no loaded pauses, no talk of secrets, truths left unsaid or "
           "agreed stories.")


def sentences(segments: List[dict]) -> List[str]:
    """Every sentence of a part, in order; a number in `hints`' answer is a place in it, from 1."""
    return [x for s in segments for para in guard.split_sentences(s["text"]) for x in para]


def _named(ids: List[str], names: Dict[str, str]) -> str:
    out = [names.get(i, "") for i in ids if names.get(i)]
    return out[0] if len(out) == 1 else ", ".join(out[:-1]) + " and " + out[-1] if out else "the others"


def hint_prompt(segments: List[dict], g: Guarded, writer: str, names: Dict[str, str]) -> str:
    lines = "\n".join(f"[{i}] {x}" for i, x in enumerate(sentences(segments), 1))
    cover = f"What those who know it say instead: {g.entry.cover}\n" if g.entry.cover else ""
    return (f"Some people in a story keep a secret. {_named(g.unaware, names)} must not learn it, or suspect there is "
            f"anything to learn.\nThe secret: {' '.join(g.entry.content.split())}\n{cover}\n"
            f"The next passage of the story, about {writer or 'the scene'}, one sentence per line:\n{lines}\n\n"
            f"Which lines tell any part of the secret, hint at it, or suggest that something is being hidden, left "
            f"unsaid or agreed on beforehand? Saying the other version as plain fact is not a hint, and neither is "
            f"anything unrelated. Answer with only the numbers of those lines, or NONE.")


def parse_hints(answer: str, count: int) -> Set[int]:
    """The lines named; every line when the answer can't be read."""
    text = (answer or "").strip()
    if re.match(r"\W*none\b", text, re.I):
        return set()
    found = {int(n) for n in re.findall(r"\d+", text)}
    return found if found and all(1 <= n <= count for n in found) else set(range(1, count + 1))


async def hints(model: Model, segments: List[dict], guarded: List[Guarded], writer: str, names: Dict[str, str]) -> Set[int]:
    """The sentences of this part that tell or hint at one of the secrets, by number."""
    count, out = len(sentences(segments)), set()
    for g in guarded if count else []:
        try:
            answer = await model.generate_answer(hint_prompt(segments, g, writer, names), dict(PARAMS))
        except Exception as exc:                     # noqa: BLE001 - not checked is not shown
            log.warning("a part couldn't be checked for a shared secret: %s", exc)
            answer = ""
        out |= parse_hints(answer, count)
    return out


def cut(segments: List[dict], drop: Set[int]) -> List[dict]:
    """The part without those sentences; a paragraph left with nothing goes."""
    out, at = [], 0
    for s in segments:
        n = len(sentences([s]))
        text = guard.remove_sentences(s["text"], {i - at for i in drop if at < i <= at + n})
        at += n
        if text.strip():
            out.append({**s, "text": text})
    return out


def state_prompt(action: str, g: Guarded, player: str, hearers: List[str], names: Dict[str, str]) -> str:
    who = _named(hearers, names)
    return (f"A secret in a story, which {who} must not learn unless {player} tells it: "
            f"{' '.join(g.entry.content.split())}\n\nWhat {player} does and says now:\n{action.strip()}\n\n"
            f"Does {player} plainly tell this secret, out loud, so that {who} can hear it? Hinting at it, thinking it, "
            f"whispering it to someone else, giving another version, or only promising to tell it later is NO. "
            f"Answer YES or NO.")


async def states(model: Model, action: str, g: Guarded, player: str, hearers: List[str], names: Dict[str, str]) -> bool:
    """Whether the player's own action plainly tells the secret. Unsure is no."""
    if not action.strip() or not hearers:
        return False
    try:
        answer = await model.generate_answer(state_prompt(action, g, player, hearers, names), dict(PARAMS))
    except Exception as exc:                         # noqa: BLE001
        log.warning("an action couldn't be checked for a shared secret: %s", exc)
        return False
    return bool(re.match(r"\W*yes\b", answer or "", re.I)) and not re.search(r"\bno\b", answer, re.I)
