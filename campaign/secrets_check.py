"""The yes/no questions a guarded turn asks about a shared secret (SHARED_SECRETS_PLAN.md D-24 to D-28).

Fortuna answers them, as the chats' reads (chat/fortuna.py): a probability over yes and no, about 0.3 s each. Each
threshold was measured on 2026-12-29 on a real campaign and 80 replies read by a person. Without Fortuna the secret's
own words (`keys`) decide, and the text model for what the player says aloud.
"""
from __future__ import annotations

import hashlib
import logging
import re
from collections import OrderedDict
from typing import Dict, List, Optional

from campaign.knowledge import Guarded, holds
from campaign.ports import Model
from chat import fortuna

log = logging.getLogger(__name__)
PARAMS = {"max_length": 8, "temperature": 0.1, "top_p": 0.9, "rep_pen": 1.0}
TOLD = 0.65          # plainly said aloud: 0.84-0.94; anything else, 0.45 at most
TOUCHES = 0.6        # an earlier exchange about the secret; the ordinary ones reached 0.53
TOUCHES_LINE = 0.4   # one line of the summary: short, so less sure of itself
ASIDE = 0.75         # whispered or only thought: 0.91 and 0.95; shown openly, 0.65
GIVES_AWAY = 0.3     # a whole part: 8 of 18 found, 2 of 34 clean ones too. A net under the others, no more
TEXT_CHARS = 6000
_seen: "OrderedDict[str, float]" = OrderedDict()       # earlier turns don't change: each is asked about once
SEEN_MAX = 5000


def named(ids: List[str], names: Dict[str, str]) -> str:
    out = [names.get(i, "") for i in ids if names.get(i)]
    return out[0] if len(out) == 1 else ", ".join(out[:-1]) + " and " + out[-1] if out else "the others"


def _about(g: Guarded, who: str) -> str:
    cover = f"\nWhat {who} is told, and believes: {' '.join(g.entry.cover.split())}" if g.entry.cover else ""
    return f"A secret in a story: {' '.join(g.entry.content.split())}\n{who} doesn't know it.{cover}\n\n"


async def _ask(state: str, question: str, yes: str, no: str) -> Optional[float]:
    """P(yes), or None when Fortuna is off or can't answer."""
    client = fortuna.client()
    if not client.available():
        return None
    try:
        return (await client.noul(state, {"q": (question, {"true": yes, "false": no})}))["q"]
    except fortuna.FortunaError as exc:
        log.warning("Fortuna couldn't answer about a shared secret: %s", exc)
        return None


async def touches(text: str, g: Guarded, who: str, least: float = TOUCHES) -> bool:
    """Whether something from earlier, that `who` wasn't there for, is about the secret."""
    if holds(text, [g.entry]):
        return True
    state = _about(g, who) + f"Something from earlier in the story, when {who} was not there:\n{text[:TEXT_CHARS]}"
    key = hashlib.sha1(state.encode("utf-8")).hexdigest()
    p = _seen.get(key)
    if p is None:
        title = f" ({' '.join(g.entry.name.split())})" if g.entry.name.strip() else ""
        p = await _ask(state, f"Does this touch on the secret{title}: what it really is, or that any of what others are told "
                       "was made up?", "it says or shows any of it, or plans, rehearses or discusses what to tell people about it",
                       "it is about other things, or only says what others believe anyway")
        if p is None:
            return False
        _seen[key] = p
        while len(_seen) > SEEN_MAX:
            _seen.popitem(last=False)
    return p >= least


async def aside(action: str, g: Guarded, player: str, who: str) -> bool:
    """Whether the player's action, which holds the secret's words, raises it where `who` can't hear."""
    if not holds(action, [g.entry]):
        return False
    p = await _ask(_about(g, who) + f"{who} is here. What {player} does, says or thinks now:\n{action.strip()[:TEXT_CHARS]}",
                   f"Does this hold any of the secret in a way {who} can't hear or see?",
                   f"{player} thinks it, whispers it to someone else, or keeps it back from {who}",
                   f"nothing of the secret is in it, or {who} hears and sees all of it")
    return p is None or p >= ASIDE


async def gives_away(text: str, g: Guarded, who: str) -> float:
    """How likely a part just written shows `who` there is a secret; 0.0 when nobody can say."""
    return await _ask(_about(g, who) + f"A passage of the story, with {who} present:\n{text[:TEXT_CHARS]}",
                      f"Would {who}, hearing what is said aloud here, realise that they are being told a made-up story?",
                      "someone says aloud that it is a story they made, prepared or must sell, or says something that only "
                      "fits the secret",
                      f"what is said aloud fits what {who} believes, whatever anyone thinks privately") or 0.0


def state_prompt(action: str, g: Guarded, player: str, who: str) -> str:
    return (f"A secret in a story, which {who} must not learn unless {player} tells it: "
            f"{' '.join(g.entry.content.split())}\n\nWhat {player} does and says now:\n{action.strip()}\n\n"
            f"Does {player} plainly tell this secret, out loud, so that {who} can hear it? Hinting at it, thinking it, "
            f"whispering it to someone else, giving another version, or only promising to tell it later is NO. "
            f"Answer YES or NO.")


async def states(model: Model, action: str, g: Guarded, player: str, hearers: List[str], names: Dict[str, str]) -> bool:
    """Whether the player's own action plainly tells the secret. Unsure is no."""
    if not action.strip() or not hearers:
        return False
    who = named(hearers, names)
    p = await _ask(f"A secret in a story: {' '.join(g.entry.content.split())}\n{who} doesn't know it. {who} is here, and hears "
                   f"what is said aloud. {player} is the player's character.\n\nWhat {player} does and says now:\n{action.strip()}",
                   f"Does {player} plainly tell {who} the secret, out loud, in this action?",
                   f"{player} says it aloud to {who} as a fact, or the action says that they tell {who} the truth of it",
                   f"{player} only thinks it, hints at it, almost says it, whispers it to someone else, promises it for later, "
                   f"gives the other version, or talks about something else")
    if p is not None:
        return p >= TOLD
    try:
        answer = await model.generate_answer(state_prompt(action, g, player, who), dict(PARAMS))
    except Exception as exc:                         # noqa: BLE001
        log.warning("an action couldn't be checked for a shared secret: %s", exc)
        return False
    return bool(re.match(r"\W*yes\b", answer or "", re.I)) and not re.search(r"\bno\b", answer, re.I)
