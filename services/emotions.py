"""Emotion classification + valence — the read the relationship engine evolves on.

Ported from the companion app (`services/expressions.py`, sprite-generation parts
dropped). `classify()` reads a passage and returns one emotion label via KoboldCPP;
`valence_of()` maps that label to a [-1, 1] valence the relationship engine uses.
"""
from __future__ import annotations

import re

# The label sets and valence are Muninn's, shared with Pantheon.
from muninn import names
from muninn.emotion import (CORE_EMOTIONS, EMOTION_VALENCE,  # noqa: F401
                            FULL_EMOTIONS, normalize, valence_of)


async def classify(kobold, reply: str, labels: list[str] | None = None,
                   toward: tuple[str, str] | None = None) -> str:
    """One emotion label for `reply`, chosen from `labels`.

    `toward=(npc, player)` asks how that NPC feels toward the player in the passage,
    rather than the passage's overall mood: in a scene where an ally comforts the
    player while a villain gloats, each gets their own read."""
    labels = labels or CORE_EMOTIONS
    default = "neutral" if "neutral" in labels else labels[0]
    if not reply.strip():
        return default
    options = ", ".join(labels)
    if toward:
        npc, player = toward
        ask = (f"Read the passage and choose the single emotion that best describes how {npc} "
               f"feels toward {player} in it, from this list: {options}.\n"
               f"If {npc} shows no particular feeling toward {player}, answer neutral.\n")
    else:
        ask = ("Read the passage and choose the single emotion that best fits it from this "
               f"list: {options}.\n")
    prompt = (
        "You are an emotion classifier. " + ask
        + "Respond with ONLY that one word, nothing else.\n\n"
        f"Passage:\n{reply[:2500]}\n\nEmotion:"
    )
    try:
        out = await kobold.generate_answer(prompt, {
            "max_length": 16, "temperature": 0.0, "top_p": 1.0, "rep_pen": 1.0})
    except Exception:
        return default
    # A synonym ("contempt", "affection") maps to its nearest label instead of
    # becoming neutral and moving nothing (muninn.emotion.normalize).
    return normalize(out, labels, default)


# ---------------------------------------------------------------------------
# Per-NPC reads
# ---------------------------------------------------------------------------
# One read of the whole reply used to move every NPC in the scene the same way, so
# an ally and a villain could never diverge, and NPCs named a few turns back but
# absent from the reply moved too. Now only NPCs the reply is about are read, each
# for how they feel toward the player.
MAX_READS = 3          # classifier calls per turn; the first-mentioned NPCs win
def reacting_npcs(session, text: str) -> list[str]:
    """NPC ids the reply is about, in order of first mention (at most MAX_READS).

    Chat mode: the chat character always (the reply is them speaking). A scene with
    one NPC: that NPC, named or not. Otherwise only NPCs named in the reply move."""
    sc = session.scenario
    if not sc:
        return []
    npcs = [c for c in sc.characters if not c.is_player and c.name]
    if not npcs:
        return []
    # Whole words, titles skipped: "Gareth" finds "Sir Gareth", "Al" isn't in "also".
    order = names.mentioned(text, [(c.id, c.name) for c in npcs])
    mode = getattr(session.mode, "value", session.mode)
    if mode == "chat" and npcs[0].id not in order:
        order.insert(0, npcs[0].id)
    elif not order and len(npcs) == 1:
        order = [npcs[0].id]
    return order[:MAX_READS]


async def read_npcs(kobold, session, text: str) -> dict[str, str]:
    """{npc_id: emotion toward the player} for the NPCs this reply is about."""
    sc = session.scenario
    if not sc:
        return {}
    names = {c.id: c.name for c in sc.characters}
    player = next((c.name for c in sc.characters if c.is_player), None)
    if session.persona and session.persona.name:
        player = session.persona.name
    player = player or "the player"
    reads = {}
    for cid in reacting_npcs(session, text):
        if cid in session.relationships:
            reads[cid] = await classify(kobold, text, labels=FULL_EMOTIONS,
                                        toward=(names[cid], player))
    return reads
