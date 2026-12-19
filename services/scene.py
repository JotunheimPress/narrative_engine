"""Who is in the scene: the NPCs whose relationship text and boundary notes go into
the prompt.

The first version (prompt_builder.active_npc_ids) substring-matched names over the
last 3 messages and fell back to the first NPC when nobody matched. Short names
matched inside words ("Al" in "also", "Ed" in "tired"), partial names were missed
("Gareth" for "Sir Gareth"), an NPC who had left still counted, and the fallback
put a named-nobody NPC into scenes the player was in alone.

Now, over the last WINDOW messages (plus the reply, when there is one):
  * names match as whole words, titles skipped, "the captain" for Captain Imra
    (muninn.names);
  * an NPC is present when their latest mention comes after any sentence that names
    them leaving ("Pell leaves to scout", "Varkas is long gone"); named again later,
    they are back;
  * with no one named: the only NPC of a one-NPC scenario, or the chat character in
    chat mode; otherwise nobody.
Stateless: computed from the messages each time, so edits and undo can't leave it
stale.
"""
from __future__ import annotations

import re

from muninn import names

WINDOW = 6     # messages looked back over; long enough for a pronoun-only stretch

# A sentence that names an NPC and one of these says they left. "left" and "leaves"
# only with what follows them ("left the inn", "leaves to scout") or as "has left",
# or right after the name ("Varkas left."), so "points left" and "autumn leaves"
# don't count.
_EXIT = re.compile(
    r"\b(?:"
    r"(?:leaves|left|leaving)\s+(?:the|for|to|town|without|them|us|you|him|her)\b"
    r"|(?:has|had|have|already|just)\s+left\b"
    r"|(?:head|heads|headed|heading|walk|walks|walked|walking|go|goes|went|going|ride|rides|rode"
    r"|riding|slip|slips|slipped|storm|storms|stormed|hurry|hurries|hurried|stalk|stalks|stalked"
    r"|stride|strides|strode|limp|limps|limped)\s+(?:out|off|away|back\s+to)\b"
    r"|depart(?:s|ed|ing)?\b|disappear(?:s|ed|ing)?\b|vanish(?:es|ed|ing)?\b"
    r"|melt(?:s|ed)?\s+(?:back|away|into)\b"
    r"|(?:is|was|has|had|'s)\s+(?:long\s+|already\s+|been\s+)?gone\b"
    r"|takes?\s+(?:his|her|their)\s+leave\b|took\s+(?:his|her|their)\s+leave\b"
    r")", re.I)
_SENT = re.compile(r"[^.!?\n]+(?:[.!?]+['\"’”]*|\n|$)")


def _exit_sentence(s: str, pat: re.Pattern) -> bool:
    if not pat.search(s):
        return False
    if _EXIT.search(s):
        return True
    # "Varkas left." / "Pell leaves." with the NPC as the one leaving.
    return bool(re.search(r"(?:" + pat.pattern + r")\s+(?:left|leaves)\b(?!\s+(?:hand|side|arm|eye|of))",
                          s, re.I))


def _exits(text: str, pat: re.Pattern) -> bool:
    """Does a sentence of `text` name this NPC and say they left?"""
    return any(_exit_sentence(m.group(0), pat) for m in _SENT.finditer(text))


def present(session, sc, extra_text: str = "") -> set[str]:
    """NPC ids in the scene now. `extra_text` is the reply, when deciding after one."""
    if not sc:
        return set()
    npcs = [c for c in sc.characters if not c.is_player and c.name]
    if not npcs:
        return set()
    turns = [m.content or "" for m in session.messages if m.role != "system"]
    if extra_text:
        turns.append(extra_text)
    turns = turns[-WINDOW:]
    here = set()
    for c in npcs:
        pat = names.pattern(c.name)
        last_in, last_out = -1, -1
        for i, t in enumerate(turns):
            if not pat.search(t):
                continue
            if _exits(t, pat):
                last_out = i
                # Named again later in the same message, without leaving: back.
                tail = t[[m.end() for m in _SENT.finditer(t)
                          if _exit_sentence(m.group(0), pat)][-1]:]
                if pat.search(tail):
                    last_in = i
            else:
                last_in = i
        if last_in > last_out or (last_in == last_out and last_in >= 0):
            here.add(c.id)
    if here:
        return here
    mode = getattr(session.mode, "value", session.mode)
    if mode == "chat" or len(npcs) == 1:
        return {npcs[0].id}
    return set()
