"""The same scripted campaign in companion, for reading beside this engine's run (WHIMSY_PARITY_PLAN.md S-25).
Run with companion's own venv, from its checkout, against the same KoboldCPP:

    cd ../companion && KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python \\
        ../narrative_engine/eval/campaign/companion_side.py --pack PACK.whimsy-adventure.zip --script SCRIPT.json

It reuses companion's eval/campaign/run.py, which points companion at a throwaway library before
importing it (never your real one). The adventure pack is imported there, a campaign starts from its
scenario, and the script is played as eval/campaign/run.py plays it here: the same turns and modes,
the same core AI before the same turn, the same measures. Results go to this repo's
eval/campaign/results/companion-<pack>-<time>.json and .md; eval/campaign/compare.py puts the two
runs side by side.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

NE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path.cwd()))
# companion's eval/campaign/run.py, by path (its root has a run.py too): it sets a throwaway
# PANTHEON_DATA_DIR, then imports main.
_spec = importlib.util.spec_from_file_location("companion_eval_run", Path.cwd() / "eval" / "campaign" / "run.py")
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

main = R.main
from fastapi import HTTPException  # noqa: E402
from models.schema import CampaignCreate, CampaignTurnRequest, CastChangeRequest, User  # noqa: E402
from services import adventure_io, auth, campaign_memory, campaign_store  # noqa: E402


def line_of(item) -> tuple:
    return (item, "") if isinstance(item, str) else (item["input"], item.get("mode", ""))


def voice_of(state, log) -> str:
    ev = next((e for e in reversed(log) if e.type == "narration"), None)
    vid = (ev.provenance.get("voice") or "") if ev else ""
    return state.cast[vid].display_name if vid in state.cast else "narrator"


async def change(cur, cid: str, member_id: str, req: CastChangeRequest) -> None:
    for attempt in range(10):                          # a memory job may be committing
        try:
            await main.change_cast(cid, member_id, req, cur=cur)
            return
        except HTTPException as exc:
            if exc.status_code != 409 or attempt == 9:
                raise
            await asyncio.sleep(2)


async def make_core(cur, cid: str, name: str) -> str:
    state = campaign_store.load_state(cur.campaigns, cid)
    m = next((x for x in state.cast.values() if x.display_name.strip().lower() == name.strip().lower()), None)
    if m is None:
        return f"no member named {name}"
    done = []
    for need, req in ((m.presence != "present", CastChangeRequest(action="presence", presence="present")),
                      (m.tier != "side", CastChangeRequest(action="promote", tier="side")),
                      (True, CastChangeRequest(action="promote", tier="core"))):
        if need:
            await change(cur, cid, m.id, req)
            done.append(req.action + (f" {req.tier}" if req.tier else f" {req.presence}"))
    return ", ".join(done)


async def run(pack: Path, script: dict, fold: bool) -> dict:
    salt = auth.new_salt()
    user = User(username="eval", role="admin", salt=salt, password_hash=auth.hash_password("x", salt))
    main._save_user(user)
    cur = main._ctx_for(user)
    got = adventure_io.import_pack(cur.cards.parent, adventure_io.read_pack(pack))
    created = await main.create_campaign(CampaignCreate(world_id=got["world_id"], persona_id=got["persona_id"],
                                                        scenario_id=got["scenario_id"]), cur=cur)
    cid = created["campaign"]["id"]
    model = (await main.kobold.check_status()).get("model", "?") if hasattr(main.kobold, "check_status") else "?"
    turns = []
    core = script.get("core") or {}
    for n, item in enumerate(script["turns"], 1):
        line, mode = line_of(item)
        if core and n == core.get("before"):
            print(f"core AI: {core['name']}: {await make_core(cur, cid, core['name'])}", flush=True)
        elif core and mode == "core" and not any(m.role == "primary_ai" and m.tier == "core" for m in
                                                 campaign_store.load_state(cur.campaigns, cid).cast.values()):
            print(f"core AI again: {core['name']}: {await make_core(cur, cid, core['name'])}", flush=True)
        try:
            resp = await main.campaign_turn(CampaignTurnRequest(campaign_id=cid, input_text=line, mode=mode), cur=cur)
            events, first, total = await R.drain(resp)
        except HTTPException as exc:
            events, first, total = [{"error": f"refused: {exc.detail}"}], None, 0.0
        done = next((e for e in events if e.get("done")), None)
        error = next((e["error"] for e in events if "error" in e), "")
        log = campaign_store.read_events(cur.campaigns, cid)
        update = next((e for e in reversed(log) if e.type == "state_update"), None)
        segs = (done or {}).get("segments") or []
        tagged = [s for s in segs if s["speaker"]]
        untagged_speech = [s for s in segs if not s["speaker"] and R.QUOTE.search(s["text"])]
        turns.append({
            "n": n, "player": line, "mode": mode,
            "voice": voice_of(campaign_store.load_state(cur.campaigns, cid), log), "error": error,
            "first_token_s": round(first or 0, 2), "total_s": round(total, 2),
            "text": (done or {}).get("text", ""), "words": len(((done or {}).get("text") or "").split()),
            "tagged": len(tagged), "speakers": sorted({s["speaker"] for s in tagged}),
            "untagged_with_speech": len(untagged_speech), "tidied": bool((done or {}).get("tidied")),
            "extraction_parsed": bool(update and update.payload.get("proposal") is not None),
            "accepted": (update.payload.get("accepted") if update else []),
            "rejected": (update.payload.get("rejected") if update else []),
            "raw_proposal": (update.provenance.get("raw", "") if update else ""),
        })
        t = turns[-1]
        print(f"turn {n}: {t['total_s']}s ({t['voice']}), {t['tagged']} tagged, {t['untagged_with_speech']} untagged "
              f"speech, parsed={t['extraction_parsed']}, +{len(t['accepted'])} -{len(t['rejected'])}"
              f"{' ERROR ' + error if error else ''}", flush=True)
    state = campaign_store.load_state(cur.campaigns, cid)
    fold_out = {}
    if fold:
        old = campaign_memory.FOLD_AFTER, campaign_memory.KEEP_RECENT
        campaign_memory.FOLD_AFTER, campaign_memory.KEEP_RECENT = 6, 4      # as run.py on both sides
        try:
            t0 = time.monotonic()
            await main._campaign_memory_job(cur, cid)
            after = campaign_store.load_state(cur.campaigns, cid)
            fold_out = {"seconds": round(time.monotonic() - t0, 1), "summary": after.session_summary,
                        "through_seq": after.summary_through,
                        "notes": {after.cast[m].display_name: [x.text for x in ns] for m, ns in after.memories.items()
                                  if m in after.cast}}
        finally:
            campaign_memory.FOLD_AFTER, campaign_memory.KEEP_RECENT = old
        state = campaign_store.load_state(cur.campaigns, cid)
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
        "present_at_end": [m.display_name for m in state.cast.values() if m.presence == "present" and m.status == "active"],
        "location_at_end": state.location, "date_at_end": state.date,
    }
    return {"app": "companion", "pack": pack.name, "model": model, "at": datetime.now().isoformat(),
            "summary": summary, "fold": fold_out, "turns": turns}


def main_cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--script", required=True, type=Path)
    ap.add_argument("--no-fold", action="store_true")
    args = ap.parse_args()
    result = asyncio.run(run(args.pack.resolve(), json.loads(args.script.read_text()), not args.no_fold))
    out = NE / "eval" / "campaign" / "results"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"companion-{result['pack']}-{datetime.now().strftime('%Y%m%d-%H%M')}"
    (out / f"{stem}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    print(json.dumps(result["summary"], indent=2, ensure_ascii=False))
    print(f"results: {out / stem}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
