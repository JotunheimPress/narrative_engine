"""What the narrator is told about the player character. Ported from Whimsy's
services/prompt_builder.py (about_user, control_note, secrets_note).

The secrets reach the narrator only: never a character's prompt, a draft or anything the
player reads.
"""
from __future__ import annotations

import re
from typing import List

from campaign.models import PlayerCharacter

APPEARANCE_CHARS = 200
PERSONA_SHORT_CHARS = 100     # age, origin, family
PERSONA_TRAIT_CHARS = 300     # personality, limitations
PERSONA_ABILITY_CHARS = 400
PERSONA_SECRET_MAX = 10
PERSONA_SECRET_CHARS = 400


def _one_line(text, cap: int) -> str:
    return " ".join((text or "").split())[:cap].rstrip(".")


def substitute_macros(text: str, char_name: str, user_name: str) -> str:
    """{{char}} and {{user}} in imported text."""
    if not text:
        return ""
    text = re.sub(r"\{\{char\}\}", char_name, text, flags=re.IGNORECASE)
    return re.sub(r"\{\{user\}\}", user_name, text, flags=re.IGNORECASE)


def about_user(persona: PlayerCharacter, char: str, user: str) -> str:
    """The "About {user}" line: role, age, origin, family, description, background,
    personality, abilities, limitations, appearance, and pronouns when set, so the narrator refers to {user} and describe {user} the same way every time. Never
    the secrets (secrets_note, the narrator's alone)."""
    def labelled(label: str, field: str, cap: int) -> str:
        v = _one_line(getattr(persona, field, ""), cap)
        return f"{label}: {v}" if v else ""

    traits = [labelled("Personality", "personality", PERSONA_TRAIT_CHARS),
              labelled("Abilities", "abilities", PERSONA_ABILITY_CHARS),
              labelled("Limitations", "limitations", PERSONA_TRAIT_CHARS)]
    bits = [b for b in (getattr(persona, "title", ""),
                        labelled("Age", "age", PERSONA_SHORT_CHARS),
                        labelled("From", "origin", PERSONA_SHORT_CHARS),
                        labelled("Family", "family", PERSONA_SHORT_CHARS),
                        persona.description, getattr(persona, "background", ""),
                        *traits,
                        labelled("Appearance", "appearance", APPEARANCE_CHARS))
            if b and b.strip()]
    pronouns = " ".join((getattr(persona, "pronouns", "") or "").split())
    if not bits and not pronouns:
        return ""
    head = f"About {user}" + (f" (pronouns: {pronouns})" if pronouns else "") + ":"
    out = (head + " " + substitute_macros(". ".join(bits), char, user)).rstrip(" :") + \
        ("" if bits else ".")
    if any(traits):
        # A trait list read as orders: "protective" had the writer make {user} step in.
        out += (f". These describe who {user} is; what {user} says, does and chooses is "
                f"always up to {user}'s player.")
    return out


def control_note(persona: PlayerCharacter, user: str) -> str:
    """What the player lets the story write for {user} (PlayerCharacter.control). Nothing
    when all are off: the rules already say never to write {user}."""
    c = getattr(persona, "control", None)
    if c is None:
        return ""
    allowed = [w for on, w in ((c.actions, "small actions"), (c.dialogue, "spoken lines"),
                               (c.thoughts, "thoughts and feelings")) if on]
    if not allowed:
        return ""
    kept = [w for on, w in ((c.actions, "actions"), (c.dialogue, "words"),
                            (c.thoughts, "thoughts")) if not on]
    what = ", ".join(allowed[:-1]) + (" and " if len(allowed) > 1 else "") + allowed[-1]
    return (f"{user}'s player allows this: you may write {user}'s {what} when the scene needs "
            f"them, briefly and in keeping with who {user} is, but never a choice that changes "
            f"the story." + (f" {user}'s {' and '.join(kept)} stay the player's alone."
                             if kept else ""))


def persona_secrets(persona: PlayerCharacter) -> List[str]:
    return [t for t in (_one_line(getattr(s, "text", ""), PERSONA_SECRET_CHARS)
                        for s in (getattr(persona, "secrets", None) or [])[:PERSONA_SECRET_MAX])
            if t]


def secrets_note(persona: PlayerCharacter, user: str) -> str:
    """The player character's secrets, for the narrator only: it may foreshadow them, never
    reveal them. Nothing the player reads carries them."""
    items = persona_secrets(persona)
    if not items:
        return ""
    return (f"Hidden truths about {user}, for you alone as the game master:\n"
            + "\n".join(f"- {t}" for t in items) + "\n"
            f"Nobody in the scene knows these, and {user} may not either. Never state, explain "
            f"or have anyone reveal them; at most let them show as small, unexplained signs.")
