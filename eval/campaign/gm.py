"""Play the GM's controls against a live KoboldCPP (MYTHWARDEN_GM_PLAN.md S-8): drafts approved with
an edit and a refused change, a rejected draft, GM narration, an NPC the GM holds, a core AI for one
scene, Write for me, suggestions and a recap.

    KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/gm.py \\
        --pack examples/worlds/lantern_harbor --script eval/campaign/gm.json

Uses the shared GPU: ask the owner first. It plays in a throwaway file store (never data/ or the
database), through campaign.service as the API does. Each step's checks are asserted; the outputs go
to eval/campaign/results/gm-<time>.json and .md (git-ignored), to be read.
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

from campaign import cast as cast_mod  # noqa: E402
from campaign import seedpack, service  # noqa: E402
from campaign.files import open_tenant  # noqa: E402
from campaign.jobs import MemoryJobs  # noqa: E402
from campaign.models import CastChange, PlayerControl, SceneChange  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402


def member(state, name: str) -> str:
    mid = cast_mod.match(state, name)
    assert mid, f"{name} isn't in the cast"
    return mid


async def stream(gen) -> dict:
    out = {}
    async for ev in gen:
        if "done" in ev or "error" in ev:
            out = ev
    return out


async def run(pack: Path, script: dict, context_tokens: int) -> dict:
    tenant = open_tenant(Path(tempfile.mkdtemp(prefix="campaign-gm-eval-")), "eval")
    report = seedpack.import_pack(seedpack.read_pack(pack), tenant)
    scenario = next(s for s in tenant.catalog.scenarios.list() if s.seed_id == script["scenario"])
    player = tenant.catalog.players.get(scenario.player_id) or tenant.catalog.players.list()[0]
    if script.get("player_control"):
        player.control = PlayerControl(**script["player_control"])
        tenant.catalog.players.save(player)
    cid = service.start(tenant, report["world_id"], player.id, scenario.id).campaign.id
    kobold = KoboldClient(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001"))
    model = (await kobold.check_status()).get("model", "?")
    window = min(await kobold.context_limit() or context_tokens, context_tokens)
    jobs = MemoryJobs()
    steps, draft = [], None
    for n, step in enumerate(script["steps"], 1):
        do, t0, state = step["do"], time.monotonic(), tenant.campaigns.load_state(cid)
        rec = {"n": n, "do": do, "step": step, "checks": [], "error": ""}

        def check(ok: bool, what: str):
            rec["checks"].append({"ok": bool(ok), "what": what})
        try:
            if do in ("turn", "draft"):
                gen = (service.draft_turn if do == "draft" else service.turn)(
                    tenant, kobold, cid, step["input"], context_tokens=window, jobs=jobs, mode=step.get("mode", ""))
                done = await stream(gen)
                rec["result"] = done
                check("error" not in done, f"no error ({done.get('error', '')})")
                if do == "draft":
                    draft = done.get("draft_id")
                    check(tenant.campaigns.load_state(cid).state_revision == state.state_revision, "a draft commits nothing")
                if "never" in step:
                    held = member(state, step["never"])
                    check(all(s["member_id"] != held for s in done.get("segments", [])), f"{step['never']} never speaks")
                if "voice" in step:
                    want = member(state, step["voice"]) if step["voice"] else ""
                    check(done.get("voice") == want, f"answered by {step['voice'] or 'the narrator'}")
                    if want:
                        others = {s["member_id"] for s in done.get("segments", [])} - {want, ""}
                        rec["others_voiced"] = sorted(state.cast[m].display_name for m in others if m in state.cast)
            elif do == "approve":
                d = tenant.campaigns.load_draft(cid, draft)
                segs = [dict(s) for s in d.segments]
                if step.get("edit_first"):
                    segs[0] = {"speaker": "", "member_id": "", "text": step["edit_first"]}
                ok_changes = [c.id for c in d.changes if not c.rejected]
                accept = ok_changes[1:] if step.get("refuse_first") else ok_changes
                rec["changes"] = [c.model_dump() for c in d.changes]
                done = await service.approve(tenant, kobold, cid, draft, segs, accept, window, jobs)
                rec["result"] = done
                check(done["revision"] == state.state_revision + 1, "approved as one new revision")
                check(tenant.campaigns.load_draft(cid, draft) is None, "the draft is gone")
            elif do == "reject":
                service.reject(tenant, cid, draft)
                after = tenant.campaigns.load_state(cid)
                check(after.state_revision == state.state_revision, "nothing committed")
                check(tenant.campaigns.list_drafts(cid) == [], "no draft left")
            elif do == "scene":
                present = [member(state, x) for x in step.get("present", [])]
                rec["result"] = service.change_scene(tenant, cid, SceneChange(location=step["location"], present=present))
                if step.get("no_core"):
                    check(cast_mod.core_ai(tenant.campaigns.load_state(cid)) is None, "a new scene ends the core AI")
            elif do == "narration":
                done = await service.gm_narration(tenant, kobold, cid, step["segments"], False, window, jobs)
                rec["result"] = done
                ev = [e for e in tenant.campaigns.read_events(cid) if e.type == "narration"][-1]
                check(ev.source == "gm", "the GM's narration is the GM's")
            elif do in ("hold", "release", "core"):
                body = (CastChange(action="promote", tier="core") if do == "core" else CastChange(action=do))
                rec["result"] = service.change_cast(tenant, cid, member(state, step["who"]), body)["member"]
            elif do in ("write", "suggest"):
                rec["result"] = await service.assist(tenant, kobold, cid, do, step.get("input", ""), jobs=jobs)
                if do == "suggest":
                    check(1 <= len(rec["result"]["suggestions"]) <= 3, "one to three suggestions")
                else:
                    check(bool(rec["result"]["text"]), "something written")
            elif do == "recap":
                rec["result"] = await service.recap(tenant, kobold, cid, jobs=jobs)
                check(len(rec["result"]["recap"].split()) <= 300, "at most 300 words")
            check(tenant.campaigns.load_state(cid) is not None, "the campaign loads")
        except Exception as exc:                       # recorded, and the run goes on
            rec["error"] = f"{type(exc).__name__}: {exc}"
        rec["seconds"] = round(time.monotonic() - t0, 1)
        steps.append(rec)
        bad = [c["what"] for c in rec["checks"] if not c["ok"]]
        print(f"{n:2}. {do:9} {rec['seconds']:5}s {'FAIL ' + '; '.join(bad) if bad else 'ok'}"
              f"{' ERROR ' + rec['error'] if rec['error'] else ''}", flush=True)
    await asyncio.gather(*jobs.tasks)
    await kobold.close()
    failed = [(r["n"], c["what"]) for r in steps for c in r["checks"] if not c["ok"]] + \
             [(r["n"], r["error"]) for r in steps if r["error"]]
    return {"pack": pack.name, "model": model, "context": window, "at": datetime.now().isoformat(),
            "passed": not failed, "failed": failed, "steps": steps}


def markdown(r: dict) -> str:
    lines = [f"# GM controls eval: {r['pack']} — {r['at'][:16]}", f"Model: {r['model']} · context {r['context']}",
             "", f"**{'All checks passed' if r['passed'] else 'Failed: ' + str(r['failed'])}**"]
    for s in r["steps"]:
        res = s.get("result") or {}
        lines += ["", f"## {s['n']}. {s['do']} ({s['seconds']} s)", "`" + json.dumps(s["step"], ensure_ascii=False)[:300] + "`", ""]
        lines += [f"- {'✓' if c['ok'] else '✗'} {c['what']}" for c in s["checks"]]
        if s["error"]:
            lines.append(f"- ERROR {s['error']}")
        if s.get("changes"):
            lines += [""] + [f"- change {c['id']}: {c['summary']}" + (f" (engine refuses: {c['rejected']})" if c["rejected"] else "")
                             for c in s["changes"]]
        if s.get("others_voiced"):
            lines.append(f"- others voiced on the core AI's turn: {', '.join(s['others_voiced'])}")
        for key in ("text", "recap"):
            if isinstance(res, dict) and res.get(key):
                lines += ["", res[key]]
        if isinstance(res, dict) and res.get("suggestions"):
            lines += [""] + [f"- {x}" for x in res["suggestions"]]
        if isinstance(res, dict) and res.get("changes") and isinstance(res["changes"][0], str):
            lines += [""] + [f"- ✓ {x}" for x in res["changes"]]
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
    stem = f"gm-{datetime.now().strftime('%Y%m%d-%H%M')}"
    (out / f"{stem}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    (out / f"{stem}.md").write_text(markdown(result))
    print(f"passed: {result['passed']}; results: {out / stem}.md")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main_cli())
