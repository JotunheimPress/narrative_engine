"""Relationship system — multi-axis, per (character, persona).

Axes (0-100): affection, trust, attraction, tension. Updated each reply from the
classified emotion + valence. Grows and can drop from interactions; no idle decay.

Whimsy's own engine. It lived in Muninn (muninn.relationship) until 2026-11-07, and
was moved here unchanged (from muninn 0b61f3d) because these are Whimsy's product
rules (the intimacy ladder, consent wording, what power and social acceptance mean),
not memory mechanics. Muninn still keeps its copy for the apps that use it. The two
are now independent: change this one freely. tests/test_relationship_engine.py pins
its behaviour against a snapshot; regenerate the snapshot when a change is intended.
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime

from muninn.emotion import valence_of
from chat.models import Relationship
from chat import fortuna

RATE = 5.0   # max points a single strong turn can move an axis (tuning knob)
ESC_RATE = 4.0  # willingness gained per turn from actually engaging in physical acts (escalation)

# Emotions that build attraction / trust specifically (beyond generic valence).
_ATTRACTION = {"love": 1.0, "desire": 1.0, "admiration": 0.5, "excitement": 0.3}
_TRUST_POS = {"gratitude": 0.8, "caring": 0.7, "approval": 0.7, "relief": 0.6,
              "admiration": 0.4, "love": 0.5}


# Physical-intimacy ladder (clinical, cumulative; weighted toward the explicit end). No hard cap.
PHYSICAL_TIERS = [
    "none", "proximity & affectionate touch", "kissing & making out",
    "sensual touch over clothing", "manual stimulation", "oral intimacy",
    "intercourse", "uninhibited intimacy",
]
_TIER_THRESHOLDS = [8, 22, 36, 50, 64, 78, 90]  # willingness at which tiers 1..7 unlock

EMOTIONAL_LEVELS = [(75, "deeply bonded"), (55, "vulnerable"), (35, "open"),
                    (15, "reserved"), (0, "guarded")]


def _clamp(x: float) -> float:
    return round(max(0.0, min(100.0, x)), 2)


def _tier_from_willingness(w: float) -> int:
    t = 0
    for i, thr in enumerate(_TIER_THRESHOLDS, start=1):
        if w >= thr:
            t = i
    return t


def _tension_cap(tension: float) -> int:
    if tension >= 80:
        return 0
    if tension >= 60:
        return 2
    if tension >= 40:
        return 4
    return 7


def physical_tier(rel: Relationship) -> tuple[int, str]:
    """Comfortable rung right now: willingness gates it, high tension caps it down."""
    idx = min(_tier_from_willingness(rel.physical_willingness), _tension_cap(rel.tension))
    return idx, PHYSICAL_TIERS[idx]


def emotional_level(rel: Relationship) -> str:
    for thr, label in EMOTIONAL_LEVELS:
        if rel.emotional_intimacy >= thr:
            return label
    return "guarded"


def update(rel: Relationship, emotion: str, power: float = 0.0, social: float = 50.0,
           valence: float | None = None) -> Relationship:
    """Apply one reply's emotional read to the relationship axes (mutates + returns rel).

    `power` (-100..100) and `social` (0..100) are the resolved context (card default or
    per-relationship override). They dampen physical willingness and add caution — never compliance.
    """
    e = emotion or "neutral"
    v = valence_of(e) if valence is None else valence   # -1..1

    # --- core axes ---
    rel.affection = _clamp(rel.affection + v * RATE)
    if e in _ATTRACTION:
        rel.attraction = _clamp(rel.attraction + _ATTRACTION[e] * RATE)
    # Trust: base from any positive interaction + a bonus for trust-building emotions; negatives erode.
    if v >= 0:
        rel.trust = _clamp(rel.trust + v * RATE * 0.5 + _TRUST_POS.get(e, 0.0) * RATE * 0.6)
    else:
        rel.trust = _clamp(rel.trust + v * RATE * 0.7)
    if v < 0:
        rel.tension = _clamp(rel.tension + (-v) * RATE)
    else:
        rel.tension = _clamp(rel.tension - v * RATE * 0.8)

    # --- emotional intimacy: grows with positive valence, capped by trust (vulnerability needs trust) ---
    rel.emotional_intimacy = _clamp(min(rel.emotional_intimacy + v * RATE * 0.9, rel.trust + 20))

    # --- physical willingness: needs a trust floor + attraction; scaled by acceptance,
    #     dampened by power imbalance; suppressed by tension. The character's OWN openness. ---
    social_factor = 0.4 + 0.6 * (social / 100.0)      # taboo pairings crawl
    power_stress = abs(power) / 100.0
    WRATE = 6.0
    if v > 0 and rel.trust >= 15:
        # Combined trust x attraction gate: accelerates as both build (slow start, faster once bonded).
        gate = max(0.0, min(1.0, (rel.trust / 100.0) * (rel.attraction / 100.0) * 2.2))
        rel.physical_willingness = _clamp(
            rel.physical_willingness + v * WRATE * gate * social_factor / (1 + power_stress))
    elif v < 0:
        rel.physical_willingness = _clamp(rel.physical_willingness + v * RATE * 0.5)
    if rel.tension >= 50:                             # discomfort pulls her back
        rel.physical_willingness = _clamp(rel.physical_willingness - (rel.tension - 50) / 10.0)

    rel.updated_at = datetime.now().isoformat()
    return rel


# Fortuna (2026-11-17): two questions in one request. Is there affectionate or intimate
# touch at all, then the most explicit rung of 1-7. Asked as one 0-7 choice, it put 4 of 16
# plainly non-physical passages ("pours them both more tea") on rung 1, which would let
# escalation build willingness from nothing; with the yes/no first, 18 of 18 were right
# about any touch (no-contact passages all <= 0.05), the rung was exact on 15 of 18, and
# every miss was an underestimate (4 -> 1, and vague "lost all restraint" 7 -> 1), which in
# escalate() only slows the gain. KoboldCPP: 14 of 16 exact, one overestimate (5 -> 6).
# ~0.3 s against ~0.65 s on short passages; more on a long reply.
TOUCH_MIN_P = 0.5


async def activity_fortuna(client, reply: str) -> tuple[int, dict]:
    """(tier 0-7, what Fortuna said). Raises fortuna.FortunaError."""
    answers = await client.decide(reply[:4000], {
        "touch": {"type": "noul",
                  "instructions": "Do the characters touch each other with affection or desire in this passage?",
                  "criteria": {"true": "they hug, kiss, caress or are physically intimate",
                               "false": "no affectionate or intimate touch: talking, working, "
                                        "arguing, or a handover"}},
        "tier": {"type": "choice",
                 "instructions": "What is the MOST explicit physical intimacy actually depicted "
                                 "in this passage?",
                 "criteria": {str(i): label for i, label in enumerate(PHYSICAL_TIERS) if i}}})
    try:
        p_touch = float(answers["touch"]["noul"])
        tier = int(answers["tier"]["choice"])
    except (KeyError, TypeError, ValueError) as e:
        raise fortuna.FortunaError(f"Fortuna's answer is malformed: {e}") from e
    if not 1 <= tier <= 7:
        raise fortuna.FortunaError(f"Fortuna chose tier {tier!r}")
    return (tier if p_touch >= TOUCH_MIN_P else 0), {
        "touch_p": round(p_touch, 4), "tier": tier,
        "tier_confidence": round(float(answers["tier"].get("confidence") or 0.0), 4)}


async def classify_activity(kobold, reply: str) -> int:
    """Estimate the most explicit physical-intimacy tier (0-7) depicted in the reply.

    Fortuna first, KoboldCPP when it can't answer. INTIMACY_ENGINE fortuna|kobold|compare
    (as EMOTION_ENGINE); compare logs to data/diagnostics/intimacy-compare.jsonl the tiers,
    probabilities and timings only, never the reply."""
    if not reply.strip():
        return 0
    mode = fortuna.engine("INTIMACY_ENGINE")
    client = fortuna.client()
    if mode == "kobold" or not client.available():
        return await _activity_kobold(kobold, reply)
    if mode == "compare":
        (f, f_err, f_ms), (k, _, k_ms) = await asyncio.gather(
            fortuna.timed(activity_fortuna(client, reply)),
            fortuna.timed(_activity_kobold(kobold, reply)))
        k = k if k is not None else 0
        await fortuna.log_compare("intimacy", {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "fortuna": f[0] if f else None,
            "kobold": k, "agree": bool(f) and f[0] == k, "fortuna_ms": f_ms, "kobold_ms": k_ms,
            "fortuna_error": str(f_err)[:200] if f_err else None, **(f[1] if f else {})})
        return f[0] if f else k
    try:
        return (await activity_fortuna(client, reply))[0]
    except fortuna.FortunaError as e:
        print(f"[relationship] Fortuna unavailable, using KoboldCPP: {e}", flush=True)
        return await _activity_kobold(kobold, reply)


async def _activity_kobold(kobold, reply: str) -> int:
    """The tier KoboldCPP names when asked for one number; any failure: 0."""
    options = "; ".join(f"{i}={l}" for i, l in enumerate(PHYSICAL_TIERS))
    prompt = (
        "Read the passage and identify the MOST explicit physical intimacy actually depicted. "
        f"Pick the single number: {options}. Respond with ONLY that number.\n\n"
        f"Passage:\n{reply[:1500]}\n\nNumber:"
    )
    try:
        out = await kobold.generate_answer(prompt, {"max_length": 8, "temperature": 0.0, "top_p": 1.0})
    except Exception:
        return 0
    m = re.search(r"[0-7]", out or "")
    return int(m.group()) if m else 0


def escalate(rel: Relationship, act_tier: int, social: float) -> None:
    """Engaging in physical acts builds willingness toward the next rung (escalation).

    Only when she's comfortable and not tense; taboo/low social acceptance adds hesitancy
    (smaller gain). Acts at/above her current comfort edge build the most.
    """
    if act_tier < 1 or rel.tension >= 50:
        return
    social_factor = 0.4 + 0.6 * (social / 100.0)          # taboo -> slower, more hesitant
    cur = _tier_from_willingness(rel.physical_willingness)
    proximity = 1.0 if act_tier >= cur else 0.4           # at her edge builds most
    rel.physical_willingness = _clamp(rel.physical_willingness + ESC_RATE * social_factor * proximity)


def stage_of(rel: Relationship) -> str:
    a, t, at = rel.affection, rel.trust, rel.attraction
    bond = (a + t) / 2
    if at >= 70 and a >= 70 and t >= 60:
        base = "Intimate"
    elif at >= 40 and a >= 50 and bond >= 55:
        base = "Romantic"
    elif bond >= 65:
        base = "Close"
    elif bond >= 40:
        base = "Friend"
    elif bond >= 15:
        base = "Acquaintance"
    else:
        base = "Stranger"
    if rel.tension >= 60:
        base += " (Strained)"
    return base


_HINT = {
    "Stranger": "reserved and polite, still sizing {user} up",
    "Acquaintance": "friendly but a little guarded",
    "Friend": "warm, comfortable, and casual",
    "Close": "openly fond, trusting, and emotionally close",
    "Romantic": "flirtatious and romantically affectionate toward {user}",
    "Intimate": "deeply intimate, loving, and physically at ease with {user}",
}


def _level(x: float) -> str:
    return ("very high" if x >= 80 else "high" if x >= 60 else "moderate" if x >= 35
            else "low" if x >= 15 else "minimal")


# Concrete acts named per rung, so the boundary is never stated only as an abstract
# label. A 9B model given `willing up to "none"` has nothing to act on; given "no
# kissing, no sexual touch" it does. Index matches PHYSICAL_TIERS.
_TIER_ACTS = [
    "no kissing and no sexual touch",
    "standing close, hugging, hand-holding, affectionate touch",
    "kissing and making out",
    "sensual touch over clothing",
    "manual stimulation",
    "oral intimacy",
    "intercourse",
    "uninhibited intimacy",
]


# ---------------------------------------------------------------------------
# Pronouns
# ---------------------------------------------------------------------------
# The consent and boundary text below is written ABOUT the character, so it needs
# pronouns — and until now they were hardcoded she/her in nineteen places. A male
# butler card whose own personality line reads "He is formal and polite" was being
# described to the model as "she deflects ... Her consent is genuine", in the most
# heavily weighted block of the prompt. Wrong for the character, and confusing for
# a small model trying to hold one identity.
#
# `plural` drives verb agreement, which is the whole reason this is a class and not
# three strings: "they deflects" is worse than the bug it replaces.
class Pronouns:
    __slots__ = ("subject", "object", "possessive", "plural")

    _KNOWN = {
        "she/her":   ("she", "her", "her", False),
        "he/him":    ("he", "him", "his", False),
        "they/them": ("they", "them", "their", True),
        "it/its":    ("it", "it", "its", False),
    }

    def __init__(self, subject="she", object="her", possessive="her", plural=False):
        self.subject, self.object, self.possessive, self.plural = (
            subject, object, possessive, plural)

    @classmethod
    def parse(cls, spec: str | None) -> "Pronouns":
        """"she/her" | "he/him" | "they/them" | "xe/xem/xyr" | "" -> she/her.

        Blank is deliberately she/her rather than they/them: every card that
        predates this field was written and read against she/her, and defaulting
        to anything else would silently reword every existing character."""
        spec = (spec or "").strip().lower()
        if not spec:
            return cls()
        if spec in cls._KNOWN:
            return cls(*cls._KNOWN[spec])
        parts = [p.strip() for p in spec.split("/") if p.strip()]
        if len(parts) >= 3:
            return cls(parts[0], parts[1], parts[2], plural=parts[0] == "they")
        if len(parts) == 2:                       # "xe/xem" — reuse the object form
            return cls(parts[0], parts[1], parts[1], plural=parts[0] == "they")
        return cls()

    # Subject / object / possessive, lower and sentence case.
    @property
    def s(self) -> str: return self.subject
    @property
    def S(self) -> str: return self.subject.capitalize()
    @property
    def o(self) -> str: return self.object
    @property
    def p(self) -> str: return self.possessive
    @property
    def P(self) -> str: return self.possessive.capitalize()

    # Agreement. `v` handles regular verbs; the irregulars we actually use are named.
    def v(self, verb: str) -> str:
        if self.plural:
            return verb
        if verb.endswith(("s", "sh", "ch", "x", "z", "o")):
            return verb + "es"
        return verb + "s"

    @property
    def is_(self) -> str: return "are" if self.plural else "is"
    @property
    def does(self) -> str: return "do" if self.plural else "does"
    @property
    def has(self) -> str: return "have" if self.plural else "has"


def _label_with_acts(idx: int) -> str:
    '''Rung as `"label" (concrete acts)`, dropping the parenthetical where it would just
    restate the label (only rungs 0 and 1 carry extra detail).'''
    label, acts = PHYSICAL_TIERS[idx], _TIER_ACTS[idx]
    norm = lambda s: s.lower().replace(" & ", " and ")
    return f'"{label}"' if norm(label) == norm(acts) else f'"{label}" ({acts})'


def _physical_clause(rel: Relationship, char: str, user: str, pr: Pronouns) -> str:
    """State the physical boundary concretely: what the character is open to, and the
    FIRST rung they refuse. The old wording (`willing up to "none" … at or below this`)
    was a null instruction at tier 0 and never named the act being declined."""
    idx, _ = physical_tier(rel)

    if idx == 0:
        return (f"Physical boundary right now: {char} is NOT physically intimate with {user} at "
                f"all — {_TIER_ACTS[0]}. If {user} initiates or asks for any of that, {char} does "
                f"not go along with it: {pr.s} {pr.v('deflect')}, {pr.v('redirect')}, or "
                f"{pr.v('turn')} it down in {pr.p} own voice and in character.")

    clause = (f"Physical comfort right now: {char} is willing up to and including "
              f"{_label_with_acts(idx)}, and engages warmly with that or anything less than it.")
    if idx + 1 < len(PHYSICAL_TIERS):
        clause += (f" {pr.S} {pr.is_} NOT willing to go further: anything beyond that rung — "
                   f"starting with {_label_with_acts(idx + 1)} — {pr.s} {pr.v('turn')} down or "
                   f"{pr.v('slow')}, in character.")
    else:
        clause += f" {pr.S} {pr.has} no remaining physical limits with {user}."
    return clause


def boundary_note(rel: Relationship, char: str, user: str,
                  pronouns: Pronouns | None = None) -> str:
    """Compact restatement of the physical boundary, injected AFTER the chat history.

    The full descriptor sits in the system message, which small models weight far less
    than recent tokens once a conversation has some length. This is the same limit,
    placed where it competes on equal footing with the last user turn."""
    pr = pronouns or Pronouns()
    idx, _ = physical_tier(rel)
    if idx == 0:
        limit = (f"{char} is not physically intimate with {user} right now ({_TIER_ACTS[0]}). If "
                 f"{user} initiates kissing or sexual touch, {pr.s} {pr.does} NOT reciprocate — "
                 f"{pr.s} {pr.v('decline')} or {pr.v('redirect')}, in character.")
    else:
        limit = (f"{char}'s physical limit right now is {_label_with_acts(idx)}. {pr.S} "
                 f"{pr.does} not go beyond it")
        limit += (f' — anything from "{PHYSICAL_TIERS[idx + 1]}" upward {pr.s} {pr.v("decline")} '
                  f"or {pr.v('slow')}, in character."
                  if idx + 1 < len(PHYSICAL_TIERS) else ".")
    return ("[Boundary reminder] " + limit +
            " Turning something down, hesitating, or changing the subject IS a valid way to move "
            "the scene forward — it does not count as repeating yourself or stalling.")


def descriptor(rel: Relationship, char: str, user: str,
               power: float = 0.0, social: float = 50.0,
               pronouns: Pronouns | None = None) -> str:
    """Relationship summary + behavior/consent guidance, for the system prompt."""
    pr = pronouns or Pronouns()
    stage = stage_of(rel)
    base_stage = stage.replace(" (Strained)", "")
    hint = _HINT.get(base_stage, "").replace("{user}", user)
    parts = [f"Affection {_level(rel.affection)}", f"trust {_level(rel.trust)}",
             f"attraction {_level(rel.attraction)}"]
    if rel.tension >= 25:
        parts.append(f"tension {_level(rel.tension)}")
    strained = " There is real friction between you right now." if "(Strained)" in stage else ""

    intimacy = (f" Emotional openness: {emotional_level(rel)}. "
                + _physical_clause(rel, char, user, pr)
                + f" {pr.P} consent is genuine, enthusiastic, and revocable at any time; "
                  f"{pr.p} boundaries reflect {pr.p} real feelings, never obligation.")
    ctx = ""
    if social < 40:
        ctx += (f" This relationship carries social stigma and {pr.s} {pr.is_} aware of it — "
                f"{pr.s} {pr.v('stay')} more guarded, discreet, and conflicted about it.")
    if abs(power) >= 40:
        if power < 0:
            ctx += (f" {user} holds real power or authority over {char}; this makes {pr.o} more "
                    "careful and deliberate about intimacy, never more compliant.")
        else:
            ctx += (f" {char} holds real power or authority over {user}; {pr.s} {pr.v('stay')} "
                    f"firmly in control of {pr.p} own boundaries.")

    return (f"Relationship between {char} and {user}: {stage}. "
            + ", ".join(parts) + ". "
            + f"{char} behaves accordingly — {hint}.{strained}"
            + intimacy + ctx
            + " Let the relationship evolve gradually and naturally; do not skip ahead of this level.")


# ---------------------------------------------------------------------------
# Milestones — one-time beats fired the first time a tier/stage is crossed.
# {char}/{user} are substituted by the caller. Order = display order.
# ---------------------------------------------------------------------------
_STAGE_ORDER = ["Stranger", "Acquaintance", "Friend", "Close", "Romantic", "Intimate"]


def _stage_rank(rel: Relationship) -> int:
    s = stage_of(rel).replace(" (Strained)", "")
    return _STAGE_ORDER.index(s) if s in _STAGE_ORDER else 0


MILESTONES = [
    {"id": "friends", "test": lambda r: _stage_rank(r) >= 2,
     "toast": "{char} considers you a real friend now.",
     "beat": "{char} and {user} have just become genuine, comfortable friends — let that settled warmth show."},
    {"id": "close", "test": lambda r: _stage_rank(r) >= 3,
     "toast": "You and {char} have grown close.",
     "beat": "{char} feels genuinely close to and trusting of {user} now — let a moment of that emotional closeness surface."},
    {"id": "romantic", "test": lambda r: _stage_rank(r) >= 4,
     "toast": "❤️ Things with {char} have turned romantic.",
     "beat": "The bond between {char} and {user} has just crossed into romance — if the moment is right, let that shift into mutual romantic feeling happen naturally."},
    {"id": "intimate", "test": lambda r: _stage_rank(r) >= 5,
     "toast": "You and {char} share a deep intimacy now.",
     "beat": "{char} and {user} share deep intimacy and trust now — let that closeness color the reply."},
    {"id": "first_kiss", "test": lambda r: physical_tier(r)[0] >= 2,
     "toast": "{char} is ready for a first kiss.",
     "beat": "{char} is comfortable kissing {user} for the first time — if the moment feels right, let a tender first kiss happen naturally and mutually."},
    {"id": "first_intimacy", "test": lambda r: physical_tier(r)[0] >= 6,
     "toast": "{char} is ready to be fully intimate with you.",
     "beat": "{char} is now comfortable being fully physically intimate with {user} for the first time — let it unfold naturally and consensually, only if the moment is right."},
]


def from_preset(preset, character_id: str, persona_id: str) -> Relationship:
    """Build a session-scoped Relationship seeded from a RelationshipPreset."""
    return Relationship(
        character_id=character_id, persona_id=persona_id,
        affection=preset.affection, trust=preset.trust, attraction=preset.attraction,
        tension=preset.tension, emotional_intimacy=preset.emotional_intimacy,
        physical_willingness=preset.physical_willingness,
        power_dynamic=preset.power_dynamic, social_acceptance=preset.social_acceptance,
    )


def newly_reached(rel: Relationship) -> list[dict]:
    """Milestones whose condition is now met but not yet recorded in rel.milestones."""
    return [m for m in MILESTONES if m["id"] not in rel.milestones and m["test"](rel)]


def begun(rel: Relationship) -> Relationship:
    """`rel` as a start: what these values are already past counts as reached, so a couple isn't told of a first
    kiss, nor an old friend that they have just become friends."""
    rel.milestones = [m["id"] for m in newly_reached(rel)]
    return rel


def summary(rel: Relationship) -> dict:
    idx, tier = physical_tier(rel)
    return {"affection": rel.affection, "trust": rel.trust, "attraction": rel.attraction,
            "tension": rel.tension, "stage": stage_of(rel),
            "emotional_intimacy": rel.emotional_intimacy, "emotional_level": emotional_level(rel),
            "physical_willingness": rel.physical_willingness,
            "physical_tier": idx, "physical_tier_label": tier}
