"""How far physical affection between adults goes, as films are rated: g, pg, pg13, r, or "" for no limit.

A character's card may have one (`extensions.whimsy.content_rating`), and so may a campaign (`Scenario.content_rating`).
The strictest in play counts. It is a ceiling, never a leave: consent and the relationship decide below it.

It is about adults only, and no rating says anything about who is under 18: `campaign/minors.py` does, and nothing here
loosens it. With a minor in the scene any rating reads as g."""
from __future__ import annotations

from typing import Any

from campaign.models import CONTENT_RATINGS as ORDER, Template          # strictest first; "" is no limit

NAMES = {"g": "G", "pg": "PG", "pg13": "PG-13", "r": "R"}
# The highest rung of chat/relationship.PHYSICAL_TIERS a character is open to; r limits only how it is written.
TIERS = {"g": 1, "pg": 2, "pg13": 2, "r": 7, "": 7}
_RULES = {
    "g": "Hugs and holding hands are the most that happens. No kissing on the lips, no innuendo, nothing sexual.",
    "pg": "One brief kiss is the most that happens in a scene. No making out, no undressing, nothing sexual, not even implied.",
    "pg13": "Passionate kissing is the most that is shown. If it would go further, cut away before anyone undresses and "
            "pick up later. Never describe sex or naked bodies.",
    "r": "Sex may happen, but only implied or in a brief line that isn't explicit, and then the story moves on. Never "
         "describe sexual acts or intimate parts of the body in detail.",
}


def clean(v: Any) -> str:
    """A known rating, else ""."""
    v = str(v or "").strip().lower().replace("-", "")
    return v if v in ORDER else ""


def of(t: Template) -> str:
    """A character's own rating, from their card."""
    from campaign.convert import card_settings
    c = (t.extra or {}).get("card")
    return clean(card_settings(c.get("extensions")).get("content_rating")) if isinstance(c, dict) else ""


def strictest(*ratings: str) -> str:
    return min((clean(r) for r in ratings), key=ORDER.index, default="")


def rule(rating: str, minors: bool = False) -> str:
    """The line for a prompt, "" without a rating."""
    rating = clean(rating)
    if not rating:
        return ""
    rating = "g" if minors else rating
    return (f"This story is rated {NAMES[rating]}, whatever anything above says. Between adults: {_RULES[rating]} "
            "Nobody mentions the rating.")
