"""Play an arc all the way through, persisting every step.

The end-to-end instrument for step 6: Stage A, then each beat expanded on
demand, outcomes recorded through the state machine, world deltas applied to a
relationship, everything saved to SQLite and reloaded from it.

    python3 -m rhapsode.harness.play
    python3 -m rhapsode.harness.play --fail 4 --replan 5
    python3 -m rhapsode.harness.play --db data/rhapsode/harness.db --keep

Unlike `arc_batch`, this exercises `arc.py` and `store.py` rather than just the
generation path — including the reload check, which is the only way to know the
persisted arc is the arc you had.
"""

import argparse
import asyncio
import os
import sys

from ..arc import (
    create_arc,
    ensure_beat,
    record_outcome,
    replan,
    world_state_slice,
)
from ..beats import ARC_LENGTH, beat
from ..llm import KoboldLLM
from ..models import QuestOutcome
from ..store import Store
from .walk import load_fixtures

DEFAULT_URL = os.environ.get("KOBOLD_URL", "http://localhost:5001")


class Relationship:
    """Stand-in for the app's session Relationship — same axes, same clamp."""

    def __init__(self):
        self.affection = self.trust = self.attraction = self.tension = 0.0
        self.emotional_intimacy = self.physical_willingness = 0.0

    def __str__(self):
        return (f"trust {self.trust:.0f}  affection {self.affection:.0f}  "
                f"tension {self.tension:.0f}")


async def run(args) -> int:
    catalog, dossiers = load_fixtures()
    dossier = (dossiers[int(args.dossier)] if args.dossier.isdigit()
               else next(d for d in dossiers if d.npc_id == args.dossier))

    llm = KoboldLLM(args.url)
    status = await llm.status()
    if not status.get("online"):
        print(f"KoboldCPP unreachable at {args.url}: {status.get('error')}",
              file=sys.stderr)
        await llm.aclose()
        return 3

    store = Store(args.db)
    store.save_catalog(catalog)
    relationship = Relationship()

    try:
        print(f"planning {dossier.name}'s arc …")
        arc, plan = await create_arc(llm, dossier, catalog, session_id=args.session,
                                     seed=args.seed, temperature=args.temperature,
                                     player_name=args.player)
        store.save_arc(arc)
        store.record_generations(plan.generations, arc.arc_id, 0)
        print(f"arc {arc.arc_id[:8]}  seed {arc.seed}\n")
        for s in arc.skeleton:
            print(f"  {s.beat}. {s.name:<7} {s.intent}")
        print()

        while arc.status.value == "active":
            index = arc.current_beat
            quests, result = await ensure_beat(
                llm, arc, dossier, catalog, relationship=relationship,
                temperature=args.temperature, player_name=args.player)
            if result:
                store.record_generations(result.generations, arc.arc_id, index)
            store.save_arc(arc)

            b = beat(index)
            print(f"{'─' * 74}\nBEAT {index} — {b.name}"
                  + (f"   ({len(quests)} siblings)" if b.is_fan_out else ""))
            print("─" * 74)

            for quest in quests:
                tag = "  [template]" if quest.generated_by == "template" else ""
                print(f"  « {quest.title} »{tag}")
                print(f"    {quest.hook}")
                for o in quest.objectives:
                    print(f"      - {o.verb.value:<7} {catalog.name_of(o.target)} "
                          f"x{o.count} @ {catalog.name_of(o.location)}")

                outcome = (QuestOutcome.FAILED if index in args.fail
                           else QuestOutcome.COMPLETED)
                advance = record_outcome(arc, quest.quest_id, outcome,
                                         relationship=relationship)
                store.save_arc(arc)
                moved = (", ".join(f"{k} {v:+g}" for k, v in advance.relationship_deltas.items())
                         or "—")
                print(f"    -> {outcome.value}   relationship: {moved}")
            print(f"    now: {relationship}")
            print(f"    beat is {arc.current_beat}, arc is {arc.status.value}\n")

            if args.replan and arc.current_beat == args.replan:
                print(f"{'═' * 74}\nREPLAN from beat {args.replan}\n{'═' * 74}")
                before = [s.intent for s in arc.skeleton]
                await replan(llm, arc, dossier, catalog, args.replan,
                             reason=args.replan_reason,
                             temperature=args.temperature,
                             player_name=args.player)
                store.save_arc(arc)
                for s in arc.skeleton:
                    marker = " " if s.intent in before else "*"
                    print(f" {marker}{s.beat}. {s.name:<7} {s.intent}")
                print()
                args.replan = None

        # The point of persisting is being able to come back to it.
        reloaded = store.load_arc(arc.arc_id)
        same = (reloaded.model_dump_json() == arc.model_dump_json())
        print("═" * 74)
        print(f"arc {arc.status.value} at beat {arc.current_beat}")
        print(f"reload from {store.path} identical: {same}")
        if not same:
            print("  !! persisted arc differs from the in-memory arc", file=sys.stderr)
        print(f"ledger: {len(reloaded.ledger)} entries, "
              f"{sum(1 for e in reloaded.ledger if e.outcome == QuestOutcome.COMPLETED)} completed")
        print(f"flags: {reloaded.flags or '{}'}")
        print(f"final relationship: {relationship}")
        for stage, row in sorted(store.generation_stats(arc.arc_id).items()):
            print(f"  {stage:<8} {row['calls']:>2} calls, {row['repairs']} repairs, "
                  f"{row['mean_ms']:.0f} ms mean")
        return 0 if same else 1
    finally:
        await llm.aclose()
        store.close()
        if not args.keep and args.db != ":memory:" and os.path.exists(args.db):
            os.remove(args.db)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Play one arc end to end.")
    ap.add_argument("--dossier", default="0")
    ap.add_argument("--seed", type=int, default=5000)
    ap.add_argument("--temperature", type=float, default=0.85)
    ap.add_argument("--session", default="harness-session")
    ap.add_argument("--fail", type=int, action="append", default=[], metavar="BEAT")
    ap.add_argument("--replan", type=int, default=None, metavar="BEAT",
                    help="replan beats N..8 when the arc reaches beat N")
    ap.add_argument("--replan-reason", default="The questgiver's ally was killed, "
                                               "and the original plan assumed their help.")
    ap.add_argument("--db", default="data/rhapsode/harness.db")
    ap.add_argument("--keep", action="store_true", help="do not delete the db afterwards")
    ap.add_argument("--player", default="the player",
                    help="what to call the person doing the quests")
    ap.add_argument("--url", default=DEFAULT_URL)
    return asyncio.run(run(ap.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
