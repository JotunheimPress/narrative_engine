"""Play a few scene shifts against a live KoboldCPP and record where each turn's place and time came
from (WHIMSY_PARITY_PLAN.md phase 5; companion #144's check, on an example world instead of a real
campaign).

    KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/shift.py \\
        --pack examples/worlds/lantern_harbor --script eval/campaign/shift_lantern_harbor.json

A script is `{"scenario": seed id, "turns": [{"input", "beat"?, "expect"}]}`: `beat` is a built-in
scene button's id (`scene_limits.SCENE_BEATS`), `expect` is what the turn should do to the scene:
"stay", "move" (a new place) or "time" (time moves on). For each turn it records the place and time
before and after, where each came from ("where-and-when" call, "extraction", or unchanged), and any
drift warning. Results go to eval/campaign/results/shift-<pack>-<time>.json and .md (git-ignored).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from campaign import scene_limits, seedpack, service  # noqa: E402
from campaign.files import open_tenant  # noqa: E402
from campaign.jobs import MemoryJobs  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402

BEATS = {b["id"]: b["direction"] for b in scene_limits.SCENE_BEATS}


def source(changed: bool, shift_value: str) -> str:
    if not changed:
        return "unchanged"
    return "where-and-when" if shift_value else "extraction"


async def run(pack: Path, script: dict, context_tokens: int) -> dict:
    tenant = open_tenant(Path(tempfile.mkdtemp(prefix="campaign-shift-")), "eval")
    report = seedpack.import_pack(seedpack.read_pack(pack), tenant)
    scenario = next(s for s in tenant.catalog.scenarios.list() if s.seed_id == script["scenario"])
    player = scenario.player_id or tenant.catalog.players.list()[0].id
    cid = service.start(tenant, report["world_id"], player, scenario.id).campaign.id
    kobold = KoboldClient(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001"))
    model = (await kobold.check_status()).get("model", "?")
    window = min(await kobold.context_limit() or context_tokens, context_tokens)
    jobs = MemoryJobs()
    turns = []
    for n, step in enumerate(script["turns"], 1):
        before = tenant.campaigns.load_state(cid)
        start, done, error = time.monotonic(), None, ""
        async for ev in service.turn(tenant, kobold, cid, step["input"], direction=BEATS.get(step.get("beat", ""), ""),
                                     context_tokens=window, jobs=jobs):
            if "done" in ev:
                done = ev
            elif "error" in ev:
                error = ev["error"]
        after = tenant.campaigns.load_state(cid)
        update = next((e for e in reversed(tenant.campaigns.read_events(cid)) if e.type == "state_update"), None)
        payload = update.payload if update else {}
        shift = payload.get("shift") or {}
        moved, timed = after.location != before.location, after.date != before.date
        got = "move" if moved else "time" if timed else "stay"
        turns.append({
            "n": n, "input": step["input"], "beat": step.get("beat", ""), "expect": step["expect"], "got": got,
            "ok": got == step["expect"] or (step["expect"] == "time" and moved and timed), "error": error,
            "seconds": round(time.monotonic() - start, 1),
            "place": [before.location, after.location], "place_from": source(moved, shift.get("place", "")),
            "time": [before.date, after.date], "time_from": source(timed, shift.get("time", "")),
            "shift": shift, "drift": payload.get("drift"), "text": (done or {}).get("text", ""),
        })
        t = turns[-1]
        print(f"turn {n}: expect {t['expect']}, got {t['got']} ({'ok' if t['ok'] else 'MISS'}); "
              f"place {t['place'][1]!r} from {t['place_from']}, time {t['time'][1]!r} from {t['time_from']}"
              f"{', drift ' + t['drift']['kind'] if t['drift'] else ''}{' ERROR ' + error if error else ''}", flush=True)
    await asyncio.gather(*jobs.tasks)
    await kobold.close()
    return {"pack": pack.name, "model": model, "context": window, "at": datetime.now().isoformat(),
            "summary": {"turns": len(turns), "as_expected": sum(t["ok"] for t in turns),
                        "errors": sum(bool(t["error"]) for t in turns),
                        "drift_warnings": sum(bool(t["drift"]) for t in turns)},
            "turns": turns}


def markdown(r: dict) -> str:
    lines = [f"# Scene shifts: {r['pack']} — {r['at'][:16]}", f"Model: {r['model']} · context {r['context']}", "",
             json.dumps(r["summary"]), "", "| # | input | expect | got | place (from) | time (from) | drift |",
             "|---|---|---|---|---|---|---|"]
    for t in r["turns"]:
        lines.append(f"| {t['n']} | {t['input']}{' [' + t['beat'] + ']' if t['beat'] else ''} | {t['expect']} | "
                     f"{t['got']}{'' if t['ok'] else ' ✗'} | {t['place'][1]} ({t['place_from']}) | "
                     f"{t['time'][1]} ({t['time_from']}) | {t['drift'] or ''} |")
    for t in r["turns"]:
        lines += ["", f"### {t['n']}. {t['input']}", "", t["text"] or f"(error: {t['error']})"]
    return "\n".join(lines) + "\n"


def main_cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--script", required=True, type=Path)
    ap.add_argument("--context", type=int, default=16384, help="largest context window to use")
    args = ap.parse_args()
    result = asyncio.run(run(args.pack.resolve(), json.loads(args.script.read_text()), args.context))
    out = ROOT / "eval" / "campaign" / "results"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"shift-{result['pack']}-{datetime.now().strftime('%Y%m%d-%H%M')}"
    (out / f"{stem}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    (out / f"{stem}.md").write_text(markdown(result))
    print(json.dumps(result["summary"]))
    print(f"results: {out / stem}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
