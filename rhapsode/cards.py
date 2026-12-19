"""Character-card placeholder substitution.

`{{user}}` and `{{char}}` are the convention every V2/V3 character card uses,
and this app names it — `Persona` is documented as "the `{{user}}` side of a
relationship" — without ever having implemented it. Nothing in `services/` or
the frontend substitutes anything.

That is fine while all text is typed into this app's own fields, and a bug the
moment a card is imported (`STORY_RELATIONSHIP_PLAN.md` has `card_io` queued) or
an author writes the convention they are used to. Text like "to see {{user}}
carry the commission" would reach the model verbatim.

Substitution happens at the content layer, before anything is rendered into a
prompt template, so `{{user}}` means the same thing everywhere: at this layer it
is resolved in authored text, and at the template layer it is the variable the
planner is handed. Both come out as the player's name.
"""

import re
from typing import Any, Iterable, Optional

# Case-insensitive, tolerant of inner spacing: {{user}}, {{ User }}, {{USER}}.
_PLACEHOLDER = re.compile(r"\{\{\s*(user|char)\s*\}\}", re.IGNORECASE)

# Angle-bracket variants some older cards use.
_ANGLE = re.compile(r"<\s*(user|char|bot)\s*>", re.IGNORECASE)


def substitute(text: Optional[str], user: str, char: str) -> str:
    """Resolve `{{user}}` / `{{char}}` in one string."""
    if not text:
        return text or ""

    def swap(match: re.Match) -> str:
        key = match.group(1).lower()
        return user if key == "user" else char

    return _ANGLE.sub(swap, _PLACEHOLDER.sub(swap, text))


def substitute_all(texts: Iterable[str], user: str, char: str) -> list[str]:
    return [substitute(t, user, char) for t in texts]


def has_placeholders(text: Optional[str]) -> bool:
    return bool(text) and bool(_PLACEHOLDER.search(text) or _ANGLE.search(text))


def scan(obj: Any, fields: Iterable[str]) -> list[str]:
    """Which of `fields` on `obj` still carry unresolved placeholders.

    For the UI: an author who writes `{{user}}` should be told it resolves,
    rather than left wondering.
    """
    found = []
    for field in fields:
        value = getattr(obj, field, None)
        if isinstance(value, str) and has_placeholders(value):
            found.append(field)
        elif isinstance(value, list) and any(
            isinstance(v, str) and has_placeholders(v) for v in value
        ):
            found.append(field)
    return found
