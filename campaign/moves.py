"""What could happen next, offered to the GM before anything is written (GM_MOVES_PLAN.md).

One model call on the narrator's own prompt gives three one-line moves: what the world or its people do. Rules
refuse the ones that can't be used. The one the GM picks is the `direction` of a draft turn; nothing is stored here.
Every text here is the GM's: it is made from the narrator's prompt, secrets included.
"""
from __future__ import annotations

import re
from typing import List

from campaign import cast, minors, narrator
from campaign.assist import _BULLET, _clip, echoes, unwrap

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
