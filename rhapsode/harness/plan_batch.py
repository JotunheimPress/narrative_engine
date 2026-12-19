"""Generate N skeletons and print them all.

Build step 3's instrument. Read the output — if the want/need gap is not
producing arcs worth playing, the fix belongs in `prompts/plan.v1.md` and it
belongs there NOW, before grammar, expansion or persistence are built on top of
a planner that does not work.

    python3 -m rhapsode.harness.plan_batch --count 20
    python3 -m rhapsode.harness.plan_batch --dossier all --count 7
    python3 -m rhapsode.harness.plan_batch --count 5 --temperature 1.0

Needs KoboldCPP reachable (`stack up`). Defaults to localhost:5001 because the
harness runs on the host, not in the app container.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys

from ..llm import KoboldLLM, LLMError
from ..planner import PROMPT_VERSION, plan_arc
from .walk import load_fixtures

DEFAULT_URL = os.environ.get("KOBOLD_URL", "http://localhost:5001")


async def run(args: argparse.Namespace) -> int:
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
        print(f"KoboldCPP unreachable at {args.url}: {status.get('error')}\n"
              f"Start the backends with `stack up`, or pass --url.", file=sys.stderr)
        await llm.aclose()
        return 3
    print(f"model: {status['model']}   prompt: {PROMPT_VERSION}   "
          f"temp: {args.temperature}\n")

    latencies: list[int] = []
    repairs = 0
    warned = 0
    failed = 0
    produced = 0

    try:
        for dossier in chosen:
            for i in range(args.count):
                seed = args.seed + i
                label = f"{dossier.name}  #{i + 1}/{args.count}  seed={seed}"
                try:
                    result = await plan_arc(
                        llm, dossier, catalog,
                        seed=seed, temperature=args.temperature,
                        player_name=args.player,
                    )
                except LLMError as e:
                    failed += 1
                    print(f"--- {label}\n  FAILED: {e}\n", file=sys.stderr)
                    continue

                produced += 1
                repairs += result.repairs
                latencies += [g.latency_ms for g in result.generations]
                if result.warnings:
                    warned += 1

                if args.json:
                    print(json.dumps({
                        "npc_id": dossier.npc_id, "seed": seed,
                        "skeleton": [json.loads(s.model_dump_json()) for s in result.skeleton],
                        "warnings": result.warnings,
                    }))
                    continue

                print("-" * 78)
                print(label + (f"   ({result.repairs} repair)" if result.repairs else ""))
                print(f"  want: {dossier.want}")
                print(f"  need: {dossier.need}")
                print("-" * 78)
                for sk in result.skeleton:
                    print(f"  {sk.beat}. {sk.name:<7} {sk.intent}")
                for w in result.warnings:
                    print(f"  ! {w}")
                print()
    finally:
        await llm.aclose()

    print("=" * 78)
    print(f"skeletons: {produced} ok, {failed} failed")
    if latencies:
        print(f"latency:   {statistics.mean(latencies):.0f} ms mean, "
              f"{max(latencies)} ms worst  ({len(latencies)} calls)")
    if produced:
        print(f"repairs:   {repairs} across {produced} skeletons "
              f"({repairs / produced:.2f} per skeleton)")
        print(f"invented proper nouns: {warned}/{produced} skeletons")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate and print N arc skeletons.")
    ap.add_argument("--dossier", default="0", help="index, npc_id, or 'all'")
    ap.add_argument("--count", type=int, default=20, help="skeletons per dossier")
    ap.add_argument("--seed", type=int, default=1000)
    ap.add_argument("--temperature", type=float, default=0.85)
    ap.add_argument("--player", default="the player",
                    help="what to call the person doing the quests")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--json", action="store_true", help="one JSON object per line")
    return asyncio.run(run(ap.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
