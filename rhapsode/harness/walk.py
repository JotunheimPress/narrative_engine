"""Walk an arc 1 -> 8 and print every quest.

This is the instrument. Before the planner and expander exist it walks on
template quests, which is enough to prove the beat table, the models, the
fan-out and the advancement rules all hold together. Once `expander.py` lands,
`--source llm` becomes the interesting mode and everything else here stays put.

    python3 -m rhapsode.harness.walk                    # first dossier, all beats
    python3 -m rhapsode.harness.walk --dossier all      # every dossier
    python3 -m rhapsode.harness.walk --fail 4 --fail 6  # diverge: fail those beats
    python3 -m rhapsode.harness.walk --json             # machine-readable dump
"""

import argparse
import asyncio
import json
import pathlib
import sys

from ..beats import ARC_LENGTH, BEATS, beat
from ..fallbacks.templates import template_quest
from ..models import (
    Arc,
    Dossier,
    LedgerEntry,
    Quest,
    QuestOutcome,
    SkeletonBeat,
    WorldCatalog,
)

HERE = pathlib.Path(__file__).parent


def load_fixtures() -> tuple[WorldCatalog, list[Dossier]]:
    catalog = WorldCatalog.model_validate_json((HERE / "fake_catalog.json").read_text())
    dossiers = [
        Dossier.model_validate(d)
        for d in json.loads((HERE / "fake_dossiers.json").read_text())
    ]
    return catalog, dossiers


def placeholder_skeleton(dossier: Dossier) -> list[SkeletonBeat]:
    """Stand-in for Stage A until `planner.py` exists.

    Deliberately flat — if a walk reads well on THIS skeleton, that is the beat
    table and the templates doing the work, not the planner. Replace wholesale.
    """
    lines = {
        1: f"The player sees {dossier.name} going about the ordinary business of "
           f"their position.",
        2: f"{dossier.name} admits what they want: {dossier.want}.",
        3: f"{dossier.name} sends the player past the edge of what they can control.",
        4: f"The player's search costs {dossier.name} more than they had budgeted for.",
        5: f"The player brings {dossier.name} what they wanted.",
        6: f"Having it exposes {dossier.wound or 'the old wound'}.",
        7: f"The player comes back, and {dossier.name} sees the place differently.",
        8: f"{dossier.name} reaches what they actually needed: {dossier.need}.",
    }
    return [SkeletonBeat(beat=b.index, name=b.name, intent=lines[b.index]) for b in BEATS]


# ---------------------------------------------------------------------------
# Reference-integrity check — a stand-in for validator.py's Stage C step 3.
# ---------------------------------------------------------------------------
def check_references(quest: Quest, catalog: WorldCatalog) -> list[str]:
    errors = []
    ids, locs = catalog.ids(), catalog.location_ids()
    allowed = beat(quest.beat).verb_values
    if not quest.objectives:
        errors.append(f"beat {quest.beat}: quest has no objectives")
    for i, obj in enumerate(quest.objectives):
        if obj.verb.value not in allowed:
            errors.append(f"objectives[{i}].verb {obj.verb.value!r} illegal at beat {quest.beat}")
        if obj.target not in ids:
            errors.append(f"objectives[{i}].target {obj.target!r} is not in the catalog")
        if obj.location not in locs:
            errors.append(f"objectives[{i}].location {obj.location!r} is not a catalog location")
    for i, rw in enumerate(quest.rewards):
        if rw.type == "item" and rw.id not in ids:
            errors.append(f"rewards[{i}].id {rw.id!r} is not in the catalog")
    return errors


def expand(arc: Arc, dossier: Dossier, catalog: WorldCatalog, index: int) -> list[Quest]:
    """Stage B stand-in: template quests, with beat 4's fan-out honoured."""
    b = beat(index)
    n = b.min_quests  # config-driven fan-out (§15 q2: config, not the model)
    return [
        template_quest(index, dossier, catalog, seed=arc.seed, arc_id=arc.arc_id, sibling=s)
        for s in range(n)
    ]


def walk(
    dossier: Dossier,
    catalog: WorldCatalog,
    fail_beats: set[int],
    seed: int,
    skeleton: list[SkeletonBeat] | None = None,
) -> tuple[Arc, list[str]]:
    arc = Arc(
        npc_id=dossier.npc_id,
        character_id=dossier.character_id,
        catalog_id=catalog.catalog_id,
        seed=seed,
        skeleton=skeleton or placeholder_skeleton(dossier),
    )
    problems: list[str] = []

    for index in range(1, ARC_LENGTH + 1):
        arc.current_beat = index
        quests = expand(arc, dossier, catalog, index)
        arc.quests[str(index)] = quests
        for q in quests:
            problems += [f"[{dossier.name} b{index}] {e}" for e in check_references(q, catalog)]

        outcome = QuestOutcome.FAILED if index in fail_beats else QuestOutcome.COMPLETED
        for q in quests:
            arc.ledger.append(LedgerEntry(
                beat=index, quest_id=q.quest_id, outcome=outcome,
                summary=f"{q.title} — {outcome.value}",
            ))
        # world deltas: `rel.*` would drive the session Relationship; the rest are flags
        for q in quests:
            if outcome != QuestOutcome.COMPLETED:
                continue
            for d in q.world_deltas:
                if not d.is_relationship:
                    arc.flags[d.key] = (arc.flags.get(d.key, 0.0) + d.value
                                        if d.op == "add" else d.value)

        if not arc.can_advance(index):
            problems.append(f"[{dossier.name}] arc stalled at beat {index}")
            break

    arc.status = arc.status if problems else arc.status
    return arc, problems


def render(arc: Arc, dossier: Dossier, catalog: WorldCatalog) -> str:
    out = [
        "=" * 74,
        f"{dossier.name}  ({dossier.npc_id})   seed={arc.seed}",
        f"  WANT: {dossier.want}",
        f"  NEED: {dossier.need}",
        f"  VOICE: {dossier.voice}",
        "=" * 74,
    ]
    for sk in arc.skeleton:
        out.append(f"  {sk.beat}. {sk.name:<7} {sk.intent}")
    out.append("")

    for index in range(1, ARC_LENGTH + 1):
        quests = arc.quests_at(index)
        if not quests:
            continue
        b = beat(index)
        out.append("-" * 74)
        out.append(f"BEAT {index} — {b.name}   verbs={list(b.verb_values)}"
                   + (f"   fan-out x{len(quests)} (need {b.min_completions})" if b.is_fan_out else ""))
        out.append("-" * 74)
        for q in quests:
            outcome = next((e.outcome.value for e in arc.ledger if e.quest_id == q.quest_id), "?")
            out.append(f"  « {q.title} »   [{outcome}]")
            out.append(f"    HOOK: {q.hook}")
            for obj in q.objectives:
                out.append(f"      - {obj.verb.value:<7} {catalog.name_of(obj.target)} "
                           f"x{obj.count} @ {catalog.name_of(obj.location)}")
            if q.rewards:
                out.append("      reward: " + ", ".join(
                    f"{catalog.name_of(r.id) if r.type == 'item' else r.type} x{r.count}"
                    for r in q.rewards))
            if q.world_deltas:
                out.append("      deltas: " + ", ".join(
                    f"{d.key} {d.op} {d.value:+g}" for d in q.world_deltas))
            out.append(f"    DONE: {q.completion}")
            out.append("")
    if arc.flags:
        out.append(f"world flags: {arc.flags}")
    return "\n".join(out)


def _plan(dossier: Dossier, catalog: WorldCatalog, seed: int, url: str | None):
    """Run Stage A for real. Imported lazily so the template walk needs no LLM."""
    from ..llm import KoboldLLM
    from ..planner import plan_arc

    async def go():
        llm = KoboldLLM(url) if url else KoboldLLM()
        try:
            result = await plan_arc(llm, dossier, catalog, seed=seed)
            return result.skeleton, result.warnings
        finally:
            await llm.aclose()

    return asyncio.run(go())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Walk a narrative arc 1->8 and print it.")
    ap.add_argument("--dossier", default="0",
                    help="index into fake_dossiers.json, an npc_id, or 'all'")
    ap.add_argument("--fail", type=int, action="append", default=[], metavar="BEAT",
                    help="mark this beat's quests failed (repeatable)")
    ap.add_argument("--seed", type=int, default=918273)
    ap.add_argument("--json", action="store_true", help="dump arcs as JSON instead")
    ap.add_argument("--plan", choices=("placeholder", "llm"), default="placeholder",
                    help="skeleton source: the flat stand-in, or a real Stage A call")
    ap.add_argument("--url", default=None, help="KoboldCPP base url (with --plan llm)")
    args = ap.parse_args(argv)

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

    all_problems: list[str] = []
    arcs = []
    for d in chosen:
        skeleton = None
        if args.plan == "llm":
            skeleton, warnings = _plan(d, catalog, args.seed, args.url)
            all_problems += [f"[{d.name}] {w}" for w in warnings]
        arc, problems = walk(d, catalog, set(args.fail), args.seed, skeleton)
        arcs.append(arc)
        all_problems += problems
        if not args.json:
            print(render(arc, d, catalog))

    if args.json:
        print(json.dumps([json.loads(a.model_dump_json()) for a in arcs], indent=2))

    if all_problems:
        print("\nPROBLEMS", file=sys.stderr)
        for p in all_problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    if not args.json:
        print(f"\nOK — {len(arcs)} arc(s), no validation problems.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
