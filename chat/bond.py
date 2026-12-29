"""The relationship a chat turn reads and moves (WHIMSY_CHAT_PLAN.md S-6): companion's `chat()` at 77cb735
between the prompt and the save, with the physical side behind the project's `intimacy` switch (D-14).

The rules are relationship.py's and emotion.py's, copied unchanged (D-2); this module only decides which
of them run. With `intimacy` off:
- the descriptor leaves out the physical clause and the consent sentence that goes with it;
- there is no boundary note (it is only the physical limit);
- `physical_willingness` doesn't move, no intimacy read is made and no physical milestone fires;
- summaries leave out the physical keys.
The emotional axes, the stages, mood and moments work as with it on.

With `minor` (the character or the player's is under 18, or looks it: campaign/minors.py), `intimacy` is off
whatever the project says, and there is no attraction either: `plain` takes it out, so the romantic stages are
never reached, and the notes don't mention it.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from muninn import episodic

from campaign.models import Template
from campaign import ratings
from chat import emotion, prompt
from chat import relationship as R
from chat.models import MoodState, Relationship

MOOD_RATE = 0.35                         # companion's EMA weight of a non-neutral feeling
PHYSICAL_MILESTONES = ("first_kiss", "first_intimacy")
PHYSICAL_KEYS = ("physical_willingness", "physical_tier", "physical_tier_label")
DEFAULT_POWER, DEFAULT_SOCIAL = 0.0, 50.0


def _number(v, lo: float, hi: float) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(max(lo, min(hi, v)))


def card_context(template: Template) -> Tuple[float, float]:
    """The card's own power dynamic and social acceptance. A companion card keeps them at its top level,
    which NE's import puts in `extra["card"]["unmapped"]`; a card without them gets companion's defaults."""
    c = prompt.card(template)
    unmapped = c.get("unmapped") if isinstance(c.get("unmapped"), dict) else {}

    def read(key, lo, hi, default):
        for src in (c, unmapped):
            v = _number(src.get(key), lo, hi)
            if v is not None:
                return v
        return default
    return read("power_dynamic", -100, 100, DEFAULT_POWER), read("social_acceptance", 0, 100, DEFAULT_SOCIAL)


def context(rel: Relationship, template: Template) -> Tuple[float, float]:
    """(power, social): the relationship's override, else the card's."""
    power, social = card_context(template)
    return (rel.power_dynamic if rel.power_dynamic is not None else power,
            rel.social_acceptance if rel.social_acceptance is not None else social)


def pronouns(template: Template) -> R.Pronouns:
    return R.Pronouns.parse(template.pronouns)


def _consent(pr: R.Pronouns) -> str:
    """relationship.descriptor's consent sentence, which only follows the physical clause."""
    return (f" {pr.P} consent is genuine, enthusiastic, and revocable at any time; "
            f"{pr.p} boundaries reflect {pr.p} real feelings, never obligation.")


def plain(rel: Relationship) -> Relationship:
    """A minor's relationship: no attraction and nothing physical, whatever was stored or preset."""
    return rel.model_copy(update={"attraction": 0.0, "physical_willingness": 0.0})


def ceiling(rating: str) -> float:
    """The most physical willingness a content rating leaves (campaign/ratings.py): just short of the next rung."""
    tier = ratings.TIERS[ratings.clean(rating)]
    return R._TIER_THRESHOLDS[tier] - 0.01 if tier < len(R._TIER_THRESHOLDS) else 100.0


def capped(rel: Relationship, rating: str) -> Relationship:
    """The relationship as a rating lets it show. A copy: what is stored stays, for when the rating is lifted."""
    top = ceiling(rating)
    return rel if rel.physical_willingness <= top else rel.model_copy(update={"physical_willingness": top})


def notes(rel: Relationship, char: str, user: str, power: float, social: float, pr: R.Pronouns,
          intimacy: bool, minor: bool = False) -> Tuple[str, str]:
    """(the relationship descriptor for the system block, the boundary note after the history)."""
    if minor:                                # no stigma or power line either: both are about intimacy
        desc = notes(plain(rel), char, user, DEFAULT_POWER, DEFAULT_SOCIAL, pr, False)[0]
        word = ", attraction minimal"
        if word not in desc:
            raise RuntimeError("relationship.descriptor no longer names attraction the way it did")
        return desc.replace(word, "", 1), ""
    desc = R.descriptor(rel, char, user, power, social, pronouns=pr)
    if intimacy:
        return desc, R.boundary_note(rel, char, user, pronouns=pr)
    physical = ". " + R._physical_clause(rel, char, user, pr) + _consent(pr)
    if physical not in desc:                 # relationship.py's wording changed: never send it half-cut
        raise RuntimeError("relationship.descriptor no longer ends its openness with the physical clause")
    return desc.replace(physical, ".", 1), ""


def summary(rel: Relationship, intimacy: bool, minor: bool = False) -> dict:
    s = R.summary(plain(rel) if minor else rel)
    if not intimacy or minor:
        for k in PHYSICAL_KEYS:
            s.pop(k, None)
    return s


async def feel_of(model, reply: str) -> str:
    """The feeling of a reply, from the full emotion set (emotion.classify: Fortuna, else the model)."""
    try:
        return await emotion.classify(model, reply, labels=emotion.FULL_EMOTIONS)
    except Exception:  # noqa: BLE001 — a failed read is a neutral one, as in companion
        return "neutral"


def move_mood(mood: MoodState, feel: str) -> None:
    """Neutral holds; a clear feeling becomes the mood and pulls valence toward its own."""
    if not feel or feel == "neutral":
        return
    v = emotion.valence_of(feel)
    mood.valence = round(max(-1.0, min(1.0, mood.valence * (1 - MOOD_RATE) + v * MOOD_RATE)), 3)
    mood.mood = feel


async def advance(model, rel: Relationship, feel: str, reply: str, power: float, social: float,
                  intimacy: bool, minor: bool = False, rating: str = "") -> List[dict]:
    """Move `rel` for one reply; the milestones it reached, recorded in `rel.milestones`. Under a content rating
    physical willingness doesn't grow past its ceiling, and no milestone above it fires."""
    willing = rel.physical_willingness
    R.update(rel, feel, power, social)
    if minor:
        intimacy, rel.attraction, rel.physical_willingness = False, 0.0, 0.0
    elif not intimacy:
        rel.physical_willingness = willing
    elif R.physical_tier(rel)[0] >= 1 and emotion.valence_of(feel) >= 0:
        # Once physical intimacy has begun and the reply is warm, acts it depicts build willingness.
        try:
            act = await R.classify_activity(model, reply)
        except Exception:  # noqa: BLE001
            act = 0
        R.escalate(rel, act, social)
    rel.physical_willingness = min(rel.physical_willingness, max(willing, ceiling(rating)))
    fired = [m for m in R.newly_reached(capped(rel, rating)) if intimacy or m["id"] not in PHYSICAL_MILESTONES]
    rel.milestones += [m["id"] for m in fired]
    return fired


def fill(text: str, char: str, user: str) -> str:
    return text.replace("{char}", char).replace("{user}", user)


def moment_note(moments: list, char: str, user: str) -> str:
    """Why the character feels this way: the latest moment that moved the relationship."""
    if not moments:
        return ""
    return episodic.render(episodic.PersonMemory(moments=moments[-1:]), char, user)
