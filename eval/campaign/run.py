"""Play a scripted campaign against a live KoboldCPP and measure it (port phase 6). Ported from
Whimsy's eval/campaign/run.py, so its results compare with Whimsy's on the same world and model.

    KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/run.py \\
        --pack examples/worlds/lantern_harbor --script eval/campaign/lantern_harbor.json
    # the Haldon seed (outside the repo):
    KOBOLD_URL=… .venv/bin/python eval/campaign/run.py --pack ../haldon_legacy \\
        --script ../haldon_legacy/eval_script.json

It imports the pack into a throwaway store (never data/), starts a campaign from the script's
scenario, plays each line through `campaign.service.turn` with the memory jobs, as the API
does, then runs one memory fold. A script is `{"scenario": seed id, "turns": [player lines]}`.
`--pack` may also be an adventure pack (`*.zip`, campaign/adventure.py): its scenario is played,
and the script's "scenario" is ignored (WHIMSY_PARITY_PLAN.md S-25). A turn may be
`{"input", "mode"}` (mode "narrate" or "core", as `TurnRequest.mode`), and `"core": {"name", "before": n}`
makes that character the core AI before turn n, bringing them into the scene first if they aren't
(as a GM would). `eval/campaign/companion_side.py` plays the same script in companion.

Measured per turn and in total:
- **tags**: NPC paragraphs the narrator tagged with a speaker, vs. untagged paragraphs with
  dialogue in them (missed tags)
- **player written**: turns the guard tidied
- **extraction**: did the JSON parse; changes accepted and rejected, and why
- **cast**: people met in passing made, members present at the end
- **time**: to the first token and in total
- **fold**: whether the summary and member notes were written

Results go to eval/campaign/results/<pack>-<time>.json and .md (git-ignored).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from campaign import adventure, memory, seedpack, service  # noqa: E402
from campaign.files import open_tenant  # noqa: E402
from campaign.cast import core_ai  # noqa: E402
from campaign.models import CastChange  # noqa: E402
from campaign.ports import Refused  # noqa: E402
from campaign.jobs import MemoryJobs  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402

QUOTE = re.compile(r'["“][^"“”]{3,}["”]')


def make_core(tenant, cid: str, name: str) -> str:
    """The named member as the core AI: into the scene, up to side, then core. Returns what was done."""
    state = tenant.campaigns.load_state(cid)
    m = next((x for x in state.cast.values() if x.display_name.strip().lower() == name.strip().lower()), None)
    if m is None:
        return f"no member named {name}"
    done = []
    for need, change in ((m.presence != "present", CastChange(action="presence", presence="present")),
                         (m.tier != "side", CastChange(action="promote", tier="side")),
                         (True, CastChange(action="promote", tier="core"))):
        if need:
            service.change_cast(tenant, cid, m.id, change)
            done.append(change.action + (f" {change.tier}" if change.tier else f" {change.presence}"))
    return ", ".join(done)


def voice_of(state, log) -> str:
    """Who answered the last turn: the core AI's name, or "narrator"."""
    ev = next((e for e in reversed(log) if e.type == "narration"), None)
    vid = (ev.provenance.get("voice") or "") if ev else ""
    return state.cast[vid].display_name if vid in state.cast else "narrator"


def line_of(item) -> tuple:
    return (item, "") if isinstance(item, str) else (item["input"], item.get("mode", ""))


async def run(pack: Path, script: dict, fold: bool, context_tokens: int) -> dict:
    tenant = open_tenant(Path(tempfile.mkdtemp(prefix="campaign-eval-")), "eval")
    if pack.suffix == ".zip":
        got = adventure.import_pack(tenant, adventure.read_pack(pack.read_bytes()))
        report = {"world_id": got["world_id"], "warnings": []}
        scenario = tenant.catalog.scenarios.get(got["scenario_id"])
    else:
        report = seedpack.import_pack(seedpack.read_pack(pack), tenant)
        scenario = next(s for s in tenant.catalog.scenarios.list() if s.seed_id == script["scenario"])
    player = scenario.player_id or tenant.catalog.players.list()[0].id
    cid = service.start(tenant, report["world_id"], player, scenario.id).campaign.id
    kobold = KoboldClient(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001"))
    model = (await kobold.check_status()).get("model", "?")
    window = min(await kobold.context_limit() or context_tokens, context_tokens)
    jobs = MemoryJobs()
    turns = []
    core = script.get("core") or {}
    for n, item in enumerate(script["turns"], 1):
        line, mode = line_of(item)
        if core and n == core.get("before"):
            await asyncio.gather(*jobs.tasks)          # the cast change commits on a settled campaign
            print(f"core AI: {core['name']}: {make_core(tenant, cid, core['name'])}", flush=True)
        elif core and mode == "core" and core_ai(tenant.campaigns.load_state(cid)) is None:
            await asyncio.gather(*jobs.tasks)          # the scene ended theirs: the GM makes them core again
            print(f"core AI again: {core['name']}: {make_core(tenant, cid, core['name'])}", flush=True)
        start, first, done, error = time.monotonic(), None, None, ""
        try:
            async for ev in service.turn(tenant, kobold, cid, line, context_tokens=window, jobs=jobs, mode=mode):
                if "token" in ev and first is None:
                    first = time.monotonic() - start
                elif "done" in ev:
                    done = ev
                elif "error" in ev:
                    error = ev["error"]
        except Refused as exc:
            error = f"refused: {exc}"
        total = time.monotonic() - start
        log = tenant.campaigns.read_events(cid)
        update = next((e for e in reversed(log) if e.type == "state_update"), None)
        segs = (done or {}).get("segments") or []
        tagged = [s for s in segs if s["speaker"]]
        untagged_speech = [s for s in segs if not s["speaker"] and QUOTE.search(s["text"])]
        turns.append({
            "n": n, "player": line, "mode": mode, "voice": voice_of(tenant.campaigns.load_state(cid), log), "error": error, "first_token_s": round(first or 0, 2), "total_s": round(total, 2),
            "text": (done or {}).get("text", ""), "words": len(((done or {}).get("text") or "").split()),
            "tagged": len(tagged), "speakers": sorted({s["speaker"] for s in tagged}),
            "untagged_with_speech": len(untagged_speech), "tidied": bool((done or {}).get("tidied")),
            "extraction_parsed": bool(update and update.payload.get("proposal") is not None),
            "accepted": (update.payload.get("accepted") if update else []),
            "rejected": (update.payload.get("rejected") if update else []),
            "raw_proposal": (update.provenance.get("raw", "") if update else ""),
        })
        t = turns[-1]
        print(f"turn {n}: {t['total_s']}s ({t['voice']}), {t['tagged']} tagged, {t['untagged_with_speech']} untagged speech, "
              f"parsed={t['extraction_parsed']}, +{len(t['accepted'])} -{len(t['rejected'])}"
              f"{' ERROR ' + error if error else ''}", flush=True)
    await asyncio.gather(*jobs.tasks)                  # a fold due on its own finishes first
    state = tenant.campaigns.load_state(cid)
    fold_out = {}
    if fold:
        old = memory.FOLD_AFTER, memory.KEEP_RECENT
        memory.FOLD_AFTER, memory.KEEP_RECENT = 6, 4  # fold what a short run has
        try:
            t0 = time.monotonic()
            await jobs.fold(tenant, kobold, cid, window)
            after = tenant.campaigns.load_state(cid)
            fold_out = {"seconds": round(time.monotonic() - t0, 1), "summary": after.session_summary,
                        "through_seq": after.summary_through,
                        "notes": {after.cast[m].display_name: [x.text for x in ns] for m, ns in after.memories.items()
                                  if m in after.cast}}
        finally:
            memory.FOLD_AFTER, memory.KEEP_RECENT = old
        state = tenant.campaigns.load_state(cid)
    await kobold.close()
    reasons = Counter(r["reason"] for t in turns for r in t["rejected"])
    ok = [t for t in turns if not t["error"]]
    summary = {
        "turns": len(turns), "errors": len(turns) - len(ok),
        "tagged_paragraphs": sum(t["tagged"] for t in ok),
        "untagged_speech_paragraphs": sum(t["untagged_with_speech"] for t in ok),
        "turns_tidied": sum(t["tidied"] for t in ok),
        "extraction_parsed": f'{sum(t["extraction_parsed"] for t in ok)}/{len(ok)}',
        "accepted": sum(len(t["accepted"]) for t in ok), "rejected": sum(len(t["rejected"]) for t in ok),
        "reject_reasons": dict(reasons.most_common()),
        "median_total_s": sorted(t["total_s"] for t in ok)[len(ok) // 2] if ok else None,
        "median_first_token_s": sorted(t["first_token_s"] for t in ok)[len(ok) // 2] if ok else None,
        "ephemerals": [m.display_name for m in state.cast.values() if m.tier == "ephemeral"],
        "present_at_end": [state.cast[m].display_name for m in state.present()],
        "suggestions": [state.cast[s.member_id].display_name for s in state.suggestions if s.member_id in state.cast],
        "location_at_end": state.location, "date_at_end": state.date,
    }
    return {"pack": pack.name, "model": model, "context": window, "at": datetime.now().isoformat(),
            "summary": summary, "fold": fold_out, "turns": turns, "import_warnings": report["warnings"]}


def markdown(r: dict) -> str:
    s = r["summary"]
    lines = [f"# Campaign eval: {r['pack']} — {r['at'][:16]}", f"Model: {r['model']} · context {r['context']}", "",
             "| measure | value |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in s.items()]
    if r["fold"]:
        lines += ["", "## Fold", f"{r['fold']['seconds']} s, through seq {r['fold']['through_seq']}", "",
                  r["fold"]["summary"], ""] + [f"- **{who}**: " + "; ".join(n) for who, n in r["fold"]["notes"].items()]
    lines += ["", "## Turns"]
    for t in r["turns"]:
        lines += ["", f"### {t['n']}. {t['player']}", f"{t['total_s']} s · tagged {t['tagged']} {t['speakers']} · "
                  f"untagged speech {t['untagged_with_speech']} · tidied {t['tidied']} · parsed {t['extraction_parsed']}",
                  "", t["text"] or f"(error: {t['error']})", ""]
        lines += [f"- ✓ {a}" for a in t["accepted"]] + [f"- ✗ {x['item']} — {x['reason']}" for x in t["rejected"]]
        if t["raw_proposal"]:
            lines += ["", f"Unparsed proposal: `{t['raw_proposal'][:300]}`"]
    return "\n".join(lines) + "\n"


def main_cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--script", required=True, type=Path)
    ap.add_argument("--no-fold", action="store_true")
    ap.add_argument("--context", type=int, default=16384, help="largest context window to use")
    args = ap.parse_args()
    script = json.loads(args.script.read_text())
    result = asyncio.run(run(args.pack.resolve(), script, not args.no_fold, args.context))
    out = ROOT / "eval" / "campaign" / "results"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{result['pack']}-{datetime.now().strftime('%Y%m%d-%H%M')}"
    (out / f"{stem}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    (out / f"{stem}.md").write_text(markdown(result))
    print(json.dumps(result["summary"], indent=2, ensure_ascii=False))
    print(f"results: {out / stem}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
