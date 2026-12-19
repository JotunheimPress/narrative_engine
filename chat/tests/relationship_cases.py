"""Snapshot cases for the chat relationship engine (chat/relationship.py), companion's at 77cb735
(tests/relationship_cases.py), with its snapshot unchanged (WHIMSY_CHAT_PLAN.md D-2, S-6).

The engine moved out of Muninn on 2026-11-07. snapshots/relationship_golden.json was
captured from muninn.relationship at that moment, so the first test run proves the
move changed nothing. After that it pins Whimsy's own behaviour. The cases are taken
from Muninn's golden test (its relationship section) with their own seed.

A diff means the engine's numbers or its prompt text changed. When that is the point
of a change (a design change to the rules), regenerate the snapshot from Whimsy's
engine and commit it with the change:

    .venv/bin/python -m chat.tests.relationship_cases --write

Never regenerate it just to make a failing test pass.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path

DATA = Path(__file__).parent / "snapshots" / "relationship_golden.json"

PRONOUN_SPECS = ["", "she/her", "he/him", "they/them", "it/its", "xe/xem/xyr", "xe/xem",
                 "They/Them", "nonsense"]


class FakeKobold:
    def __init__(self, answers):
        self.answers = list(answers)

    async def generate_answer(self, prompt, params):
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def _dump(rel) -> dict:
    return rel.model_dump(exclude={"created_at", "updated_at"})


def run(R, Relationship, RelationshipPreset, emotions) -> dict:
    """Every public behaviour of the engine, on a seeded set of inputs.

    `R` is the engine module; the models and the emotion vocabulary are passed in so
    the same cases can run against Muninn's copy and Whimsy's."""
    rng = random.Random(20261107)
    emotions = sorted(emotions) + ["", "not-an-emotion"]
    out: dict = {"pronouns": {}}
    for spec in PRONOUN_SPECS:
        p = R.Pronouns.parse(spec)
        out["pronouns"][spec] = [p.s, p.S, p.o, p.p, p.P, p.is_, p.does, p.has,
                                 p.v("deflect"), p.v("go"), p.v("push")]

    out["relationships"] = []
    for i in range(60):
        rel = Relationship(
            character_id=f"c{i}", persona_id="p",
            affection=rng.choice([0, rng.uniform(0, 100), 100]),
            trust=rng.uniform(0, 100), attraction=rng.uniform(0, 100),
            tension=rng.choice([0, rng.uniform(0, 100), 85]),
            emotional_intimacy=rng.uniform(0, 100),
            physical_willingness=rng.choice([0, rng.uniform(0, 100), 95]),
            milestones=rng.sample(["friends", "close", "romantic", "first_kiss"], rng.randint(0, 2)),
        )
        trace = [_dump(rel)]
        for _ in range(12):
            e = rng.choice(emotions)
            power = rng.choice([0.0, -100.0, -70.0, -40.0, 40.0, 70.0, 100.0, rng.uniform(-100, 100)])
            social = rng.choice([0.0, 10.0, 39.9, 40.0, 50.0, 90.0, 100.0, rng.uniform(0, 100)])
            valence = rng.choice([None, None, None, rng.uniform(-1, 1)])
            R.update(rel, e, power, social, valence=valence)
            trace.append(_dump(rel))
            if rng.random() < 0.4:
                R.escalate(rel, rng.randint(0, 7), social)
                trace.append(_dump(rel))
        pr = R.Pronouns.parse(PRONOUN_SPECS[i % len(PRONOUN_SPECS)])
        power = [-100.0, -80.0, -40.0, -39.0, 0.0, 39.0, 40.0, 90.0, 100.0][i % 9]
        social = [0.0, 10.0, 39.9, 40.0, 75.0, 100.0][i % 6]
        out["relationships"].append({
            "trace": trace,
            "stage": R.stage_of(rel), "rank": R._stage_rank(rel),
            "tier": list(R.physical_tier(rel)), "emotional_level": R.emotional_level(rel),
            "summary": R.summary(rel),
            "newly_reached": [m["id"] for m in R.newly_reached(rel)],
            "descriptor": R.descriptor(rel, "Mira", "Eli", power, social, pronouns=pr),
            "descriptor_default": R.descriptor(rel, "Mira", "Eli"),
            "boundary": R.boundary_note(rel, "Mira", "Eli", pronouns=pr),
            "boundary_default": R.boundary_note(rel, "Mira", "Eli"),
        })

    # Every tier and tension band, explicitly, for the boundary text.
    out["tiers"] = []
    for w in (0, 7.9, 8, 21.9, 22, 36, 50, 64, 78, 89.9, 90, 100):
        for t in (0, 39.9, 40, 59.9, 60, 79.9, 80):
            rel = Relationship(physical_willingness=w, tension=t, trust=50, affection=50)
            out["tiers"].append([w, t, R.physical_tier(rel)[0], R.boundary_note(rel, "A", "B"),
                                 R.descriptor(rel, "A", "B", 0, 50, R.Pronouns.parse("they/them"))])

    out["milestones"] = [{k: m[k] for k in ("id", "toast", "beat")} for m in R.MILESTONES]
    out["constants"] = {"RATE": R.RATE, "ESC_RATE": R.ESC_RATE, "PHYSICAL_TIERS": R.PHYSICAL_TIERS,
                        "_TIER_THRESHOLDS": R._TIER_THRESHOLDS, "_STAGE_ORDER": R._STAGE_ORDER}

    preset = RelationshipPreset(power_dynamic=-30, social_acceptance=20, affection=40,
                                trust=35, attraction=10, tension=70,
                                emotional_intimacy=5, physical_willingness=3)
    out["from_preset"] = _dump(R.from_preset(preset, "cid", "pid"))

    async def acts():
        res = []
        for ans in ["3", " 7 ", "none", "The answer is 5.", "9", "", ValueError("down")]:
            res.append(await R.classify_activity(FakeKobold([ans]), "they kissed"))
        res.append(await R.classify_activity(FakeKobold([]), "   "))
        return res
    out["classify_activity"] = asyncio.run(acts())
    return json.loads(json.dumps(out, sort_keys=True))


def whimsy() -> dict:
    from types import SimpleNamespace
    from muninn.emotion import EMOTION_VALENCE
    from chat.models import Relationship
    from chat import relationship
    # NE has no RelationshipPreset: a scenario keeps those fields in Scenario.extra["preset"].
    # from_preset reads attributes only, so a namespace with companion's defaults stands in.
    defaults = dict(power_dynamic=0.0, social_acceptance=50.0, affection=0.0, trust=0.0, attraction=0.0,
                    tension=0.0, emotional_intimacy=0.0, physical_willingness=0.0)

    def preset(**kw):
        return SimpleNamespace(**{**defaults, **kw})
    return run(relationship, Relationship, preset, EMOTION_VALENCE)


if __name__ == "__main__":
    if "--write" not in sys.argv:
        sys.exit("usage: python -m chat.tests.relationship_cases --write   (regenerates the snapshot)")
    DATA.parent.mkdir(exist_ok=True)
    DATA.write_text(json.dumps(whimsy(), separators=(",", ":"), sort_keys=True) + "\n")
    print(f"wrote {DATA}")
