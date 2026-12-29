"""What could happen next, offered to the GM before anything is written (GM_MOVES_PLAN.md).

One model call on the narrator's own prompt gives three one-line moves: what the world or its people do. Rules
refuse the ones that can't be used. The one the GM picks is the `direction` of a draft turn; nothing is stored here.
Fortuna then marks the ones it doubts, which the GM may still pick: its judgement is unproven here (D-4).
Every text here is the GM's: it is made from the narrator's prompt, secrets included.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Dict, List

from campaign import cast, knowledge, minors, narrator
from campaign.assist import _BULLET, _clip, echoes, unwrap
from campaign.models import LoreEntry
from chat import fortuna

log = logging.getLogger(__name__)

MOVES, MOVE_CHARS, MOVE_TOKENS = 3, 160, 200
LONGEST = 2 * MOVE_CHARS         # past this a line is a piece of story, not a move
SAME = 0.8                       # of the shorter one's words, in both: the same move said again
WRITES_PLAYER = "it moves {who}, who is the player's"
NAMES_HELD = "you are voicing {who}"
SAME_AGAIN = "it is the same as another one"
_NOBODY = {"narrator", "narration", "game master", "gm"}


def ask(scene: narrator.CampaignScene) -> str:
    """The closing note, in place of the one that asks for the turn."""
    user = narrator.everyone(scene)
    out = [f"[Don't continue the story yet. Give the game master {MOVES} different things that could happen next, right "
           f"after {user}'s action above. One per line, each one plain sentence under {MOVE_CHARS} characters, in the "
           "present tense. Each is something the world or the other people do, and each comes from a different person or "
           f"cause. They follow from what has happened, and nobody acts on what they don't know. Never say what {user} "
           f"does, says, feels or decides. Reply with only the {MOVES} lines: no numbers, no tags, no explanation.]"]
    held = narrator.held_names(scene.state, narrator.in_view(scene))
    if held:
        out.append(f"[Leave out {' and '.join(held)}: the GM voices them.]")
    if scene.direction.strip():
        out.append(f"[The game master wants this in all of them: {narrator._data(scene.direction.strip()[:400])}]")
    elif scene.story_now:
        out.append(f"[{narrator._data(scene.story_now)}]")
    young = minors.rule(narrator.minors_here(scene))
    if young:                                   # last, as in a turn
        out.append(f"[{young}]")
    return "\n".join(out)


def messages(compiled: narrator.Compiled, scene: narrator.CampaignScene) -> List[dict]:
    """The narrator's prompt with only its closing note replaced, so the engine reuses what it has read (D-2)."""
    return [*compiled.messages[:-1], {"role": "system", "content": ask(scene)}]


def parse(answer: str) -> List[str]:
    """The answer's moves, at most MOVES: without bullets, a tag's brackets, a heading, or a paragraph of story."""
    out: List[str] = []
    for line in unwrap(answer).splitlines():
        line = unwrap(_BULLET.sub("", line)).strip()
        if tag := re.match(r"\[([^\]\n]{1,60})\]\s*:?\s*", line):      # "[Mara] shuts the door": the tag is who
            line = ("" if tag[1].strip().lower() in _NOBODY else tag[1] + " ") + line[tag.end():]
        line = " ".join(line.split())
        if line.endswith(":") or len(line) > LONGEST or len(line.split()) < 3 or echoes(line):
            continue
        out.append(_clip(line, MOVE_CHARS))
        if len(out) == MOVES:
            break
    return out


def _moves_player(text: str, scene: narrator.CampaignScene) -> str:
    """The player character a move is about to act for: the one it opens with ("Wren opens …", "You …")."""
    for pc in narrator.pcs(scene):
        full = " ".join((pc.name or "").split())
        names = [re.escape(n) for n in (full, full.split(" ")[0]) if len(n) > 1]
        if re.match(r"\W*(?:" + "|".join([*names, "you", "i", "we"]) + r")(?!\w|['\u2019]s\b)", text, re.I):
            return full or "the player's character"
    return ""


def _words(text: str) -> set:
    return set(re.findall(r"[^\W_]+", text.lower()))


def refused(text: str, scene: narrator.CampaignScene, others: List[str]) -> str:
    """Why the GM can't pick this move, or "" (D-4). `others` are the ones before it."""
    if who := _moves_player(text, scene):
        return WRITES_PLAYER.format(who=who)
    for m in scene.state.cast.values():
        if m.held and cast.named_in(scene.state, m.id, text):
            return NAMES_HELD.format(who=m.display_name)
    mine = _words(text)
    if any(len(mine & _words(o)) >= SAME * min(len(mine), len(_words(o))) for o in others):
        return SAME_AGAIN
    return ""


def offer(answer: str, scene: narrator.CampaignScene) -> List[dict]:
    """The moves for the GM. One that crosses a line with a minor in the scene isn't shown at all."""
    young = bool(narrator.minors_here(scene))
    texts = [t for t in parse(answer) if not (young and minors.crosses(t))]
    return [{"id": f"m{n}", "text": t, "refused": refused(t, scene, texts[:n - 1]), "doubt": ""}
            for n, t in enumerate(texts, 1)]


# --------------------------------------------------------------------------
# Fortuna's doubts (D-4, D-5)
# --------------------------------------------------------------------------
PLAYER_MIN_P = 0.3               # as the chat guard's (chat/guard.MIN_P)
FACT_MIN_P = 0.6                 # to be set from the measured cases (S-3)
FACTS, FACT_CHARS, STORY_CHARS = 3, 300, 1500
CHECK_S = 6.0                    # for all of it: a GM waits for the moves, not for the doubts
MAY_WRITE_PLAYER = "it may decide something for {who}"
MAY_NOT_KNOW = "someone in it may act on what they don't know: {fact}"


def hidden_facts(scene: narrator.CampaignScene) -> List[LoreEntry]:
    """What this turn is about that not everyone knows, the most important first."""
    hidden = scene.state.undiscovered_secret_ids
    return [e for e in narrator.select_lore(scene) if e.visibility != "public" or e.id in hidden][:FACTS]


def _knowers(e: LoreEntry, scene: narrator.CampaignScene) -> str:
    names = narrator.names_of(scene)
    who = {names[i] for i in knowledge.knowers(e, scene.state, narrator.member_templates(scene), scene.player) if i in names}
    return ", ".join(sorted(who)) or "nobody"


def questions(moves: List[dict], scene: narrator.CampaignScene) -> tuple:
    """(what Fortuna reads, its yes/no questions by id, the facts). Ids: `p<move>` and `k<move>f<fact>`."""
    user, facts = narrator.everyone(scene), hidden_facts(scene)
    last = next((narrator.event_text(e) for e in reversed(scene.events) if e.type == "narration"), "")
    state = "\n\n".join(x for x in (
        f"A role-playing story. A human plays {user}; a game master decides what the world and everyone else do.",
        f"What happened last:\n{last[-STORY_CHARS:]}" if last else "",
        f"What {user} does now:\n{scene.player_input[:STORY_CHARS]}" if scene.player_input.strip() else "",
        "\n".join(f"Hidden fact {n}: {_clip(e.content, FACT_CHARS)} Only these know it: {_knowers(e, scene)}."
                  for n, e in enumerate(facts, 1)),
        "What could happen next:\n" + "\n".join(f"[{x['id']}] {x['text']}" for x in moves)) if x)
    ask: Dict[str, tuple] = {}
    for x in moves:
        ask[f"p{x['id']}"] = (f"Does [{x['id']}] decide something for {user}?", {
            "true": f"it says what {user} does, says, feels, thinks or chooses",
            "false": f"it says what others or the world do, even to {user} or in front of {user}"})
        for n, _ in enumerate(facts, 1):
            ask[f"k{x['id']}f{n}"] = (f"In [{x['id']}], does someone who doesn't know hidden fact {n} act on it or speak of it?", {
                "true": f"someone not named as knowing fact {n} does or says something that only makes sense if they know it",
                "false": f"it has nothing to do with fact {n}, or the one who acts on it knows it"})
    return state, ask, facts


async def doubts(moves: List[dict], scene: narrator.CampaignScene) -> bool:
    """Mark the usable moves Fortuna doubts (`doubt`, in place). False when it couldn't be asked: the rules
    alone have looked at them."""
    usable, client = [x for x in moves if not x["refused"]], fortuna.client()
    if not client.available():
        return False
    if not usable:
        return True
    state, ask, facts = questions(usable, scene)
    try:
        p = await asyncio.wait_for(client.noul(state, ask, timeout=CHECK_S), CHECK_S)
    except (fortuna.FortunaError, asyncio.TimeoutError) as exc:
        log.warning("the moves went unchecked: %s", str(exc) or "Fortuna took too long")
        return False
    for x in usable:
        why = [MAY_WRITE_PLAYER.format(who=narrator.everyone(scene))] if p[f"p{x['id']}"] >= PLAYER_MIN_P else []
        why += [MAY_NOT_KNOW.format(fact=e.name or _clip(e.content, 60)) for n, e in enumerate(facts, 1)
                if p[f"k{x['id']}f{n}"] >= FACT_MIN_P]
        x["doubt"] = "; ".join(why)
    return True
