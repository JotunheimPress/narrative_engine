"""Generate whole arcs — plan, then expand all eight beats — and print them.

Build step 5's instrument. `plan_batch` tells you whether the skeletons are
worth playing; this tells you whether the quests hanging off them are, and it is
the last chance to fix the beat table or the prompts before persistence and an
API make them expensive to change.

    python3 -m rhapsode.harness.arc_batch --count 1
    python3 -m rhapsode.harness.arc_batch --dossier all --count 2
    python3 -m rhapsode.harness.arc_batch --count 1 --fail 4

One arc is ~10 model calls (one plan, nine quests), so budget about a minute each.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys

from ..beats import ARC_LENGTH, beat
from ..expander import expand_beat
from ..llm import KoboldLLM, LLMError
from ..models import Arc, LedgerEntry, QuestOutcome
from ..planner import plan_arc
from ..validator import parse_constraints
from .walk import load_fixtures, placeholder_skeleton

DEFAULT_URL = os.environ.get("KOBOLD_URL", "http://localhost:5001")


async def build_arc(llm, dossier, catalog, seed, fail_beats, use_planner,
                    temperature, player='the player'):
    """Plan an arc, then expand every beat, recording outcomes as it goes."""
    stats = {"repairs": 0, "fallbacks": 0, "latencies": [], "warnings": [], "plan_warnings": []}

    if use_planner:
        plan = await plan_arc(llm, dossier, catalog, seed=seed,
                              temperature=temperature, player_name=player)
        skeleton = plan.skeleton
        stats["repairs"] += plan.repairs
        stats["latencies"] += [g.latency_ms for g in plan.generations]
        stats["plan_warnings"] = plan.warnings
    else:
        skeleton = placeholder_skeleton(dossier)

    arc = Arc(npc_id=dossier.npc_id, character_id=dossier.character_id,
              catalog_id=catalog.catalog_id, seed=seed, skeleton=skeleton)

    for index in range(1, ARC_LENGTH + 1):
        arc.current_beat = index
        result = await expand_beat(llm, arc, dossier, catalog, index,
                                   temperature=temperature, player_name=player)
        arc.quests[str(index)] = result.quests
        stats["repairs"] += result.repairs
        stats["fallbacks"] += 1 if result.fell_back else 0
        stats["latencies"] += [g.latency_ms for g in result.generations]
        stats["warnings"] += [f"b{index}: {w}" for w in result.warnings]
        if result.errors:
            stats["warnings"] += [f"b{index} REJECTED: {e}" for e in result.errors]

        outcome = QuestOutcome.FAILED if index in fail_beats else QuestOutcome.COMPLETED
        for q in result.quests:
            arc.ledger.append(LedgerEntry(beat=index, quest_id=q.quest_id,
                                          outcome=outcome, summary=q.title))
        for q in result.quests:
            if outcome != QuestOutcome.COMPLETED:
                continue
            for d in q.world_deltas:
                if not d.is_relationship:
                    arc.flags[d.key] = (arc.flags.get(d.key, 0.0) + d.value
                                        if d.op == "add" else d.value)
    return arc, stats


def render(arc, dossier, catalog, stats) -> str:
    checks, unenforced = parse_constraints(dossier, catalog)
    out = [
        "=" * 78,
        f"{dossier.name}   seed={arc.seed}",
        f"  wants: {dossier.want}",
        f"  needs: {dossier.need}",
        f"  voice: {dossier.voice}",
        f"  bound: {'; '.join(f'{c.kind} {catalog.name_of(c.entity_id)}' for c in checks) or 'nothing'}"
        + (f"   [unenforced: {len(unenforced)}]" if unenforced else ""),
        "=" * 78,
    ]
    for s in arc.skeleton:
        out.append(f"  {s.beat}. {s.name:<7} {s.intent}")
    out.append("")

    for index in range(1, ARC_LENGTH + 1):
        b = beat(index)
        quests = arc.quests_at(index)
        out.append(f"{'-' * 78}\nBEAT {index} — {b.name}"
                   + (f"   ({len(quests)} siblings)" if b.is_fan_out else ""))
        out.append("-" * 78)
        for q in quests:
            tag = "  [TEMPLATE FALLBACK]" if q.generated_by == "template" else ""
            outcome = next((e.outcome.value for e in arc.ledger
                            if e.quest_id == q.quest_id), "?")
            out.append(f"  « {q.title} »   [{outcome}]{tag}")
            out.append(f"    HOOK: {q.hook}")
            for o in q.objectives:
                out.append(f"      - {o.verb.value:<7} {catalog.name_of(o.target)} "
                           f"x{o.count} @ {catalog.name_of(o.location)}")
            out.append(f"    DONE: {q.completion}")
            out.append(f"    FAIL: {q.failure}")
            out.append("")
    return "\n".join(out)


async def run(args) -> int:
    catalog, dossiers = load_fixtures()
    if args.dossier == "all":
        chosen = dossiers
    elif args.dossier.isdigit():
        chosen = [dossiers[int(args.dossier)]]
    else:
        chosen = [d for d in dossiers if d.npc_id == args.dossier]
        if not chosen:
            print(f"no dossier {args.dossier!r}", file=sys.stderr)
            return 2

    llm = KoboldLLM(args.url)
    status = await llm.status()
    if not status.get("online"):
        print(f"KoboldCPP unreachable at {args.url}: {status.get('error')}", file=sys.stderr)
        await llm.aclose()
        return 3
    print(f"model: {status['model']}   temp: {args.temperature}\n")

    totals = {"arcs": 0, "repairs": 0, "fallbacks": 0, "latencies": [], "warnings": 0}
    try:
        for dossier in chosen:
            for i in range(args.count):
                seed = args.seed + i
                try:
                    arc, stats = await build_arc(
                        llm, dossier, catalog, seed, set(args.fail),
                        not args.placeholder_plan, args.temperature, args.player)
                except LLMError as e:
                    print(f"{dossier.name} seed={seed} FAILED: {e}", file=sys.stderr)
                    continue
                totals["arcs"] += 1
                totals["repairs"] += stats["repairs"]
                totals["fallbacks"] += stats["fallbacks"]
                totals["latencies"] += stats["latencies"]
                totals["warnings"] += len(stats["warnings"])

                if args.json:
                    print(json.dumps(json.loads(arc.model_dump_json())))
                else:
                    print(render(arc, dossier, catalog, stats))
                    for w in stats["plan_warnings"] + stats["warnings"]:
                        print(f"  ! {w}")
                    print()
    finally:
        await llm.aclose()

    print("=" * 78)
    n = totals["arcs"]
    print(f"arcs: {n}")
    if totals["latencies"]:
        print(f"calls: {len(totals['latencies'])}, "
              f"{statistics.mean(totals['latencies']):.0f} ms mean, "
              f"{sum(totals['latencies']) / 1000 / max(n, 1):.0f} s per arc")
    if n:
        print(f"repairs:   {totals['repairs']} ({totals['repairs'] / n:.2f} per arc)")
        print(f"fallbacks: {totals['fallbacks']} ({totals['fallbacks'] / n:.2f} per arc)")
        print(f"warnings:  {totals['warnings']}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Generate whole arcs and print them.")
    ap.add_argument("--dossier", default="0", help="index, npc_id, or 'all'")
    ap.add_argument("--count", type=int, default=1, help="arcs per dossier")
    ap.add_argument("--seed", type=int, default=3000)
    ap.add_argument("--temperature", type=float, default=0.85)
    ap.add_argument("--fail", type=int, action="append", default=[], metavar="BEAT")
    ap.add_argument("--placeholder-plan", action="store_true",
                    help="skip Stage A; use the flat stand-in skeleton")
    ap.add_argument("--player", default="the player",
                    help="what to call the person doing the quests")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--json", action="store_true")
    return asyncio.run(run(ap.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
