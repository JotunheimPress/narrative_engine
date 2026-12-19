"""Try phase 6's player tools against a live KoboldCPP (WHIMSY_PARITY_PLAN.md S-21, S-22): a turn at the
default length, one at each reply length, Another take, and a rewrite with a note, checked against the
GM's debug view.

    KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/retake.py \\
        --pack examples/worlds/lantern_harbor --scenario arrival

Recorded: each turn's words and time; whether a take replaced the turn before it in one commit and
differs from it (shared 5-word runs); whether the rewrite followed its note (the note's key word in the
text); and whether the debug view's rebuilt prompt matches the one sent (plain turns: a take's note isn't kept). Results go to
eval/campaign/results/retake-<pack>-<time>.json and .md (git-ignored).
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
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from campaign import seedpack, service  # noqa: E402
from campaign.files import open_tenant  # noqa: E402
from campaign.models import CampaignOptionsRequest  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402


class Recording:
    """The live model, keeping each turn's prompt so the debug view can be compared with it."""

    def __init__(self, model):
        self.model, self.sent = model, []

    def __getattr__(self, name):
        return getattr(self.model, name)

    def chat_generate_stream(self, messages, params):
        self.sent.append(messages)
        return self.model.chat_generate_stream(messages, params)


def runs(a: str, b: str, n: int = 5) -> int:
    """Word runs of `n` the two texts share."""
    def grams(t):
        w = re.findall(r"[a-z']+", t.lower())
        return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}
    return len(grams(a) & grams(b))


async def run(pack: Path, scenario_id: str, context_tokens: int) -> dict:
    tenant = open_tenant(Path(tempfile.mkdtemp(prefix="campaign-retake-")), "eval")
    report = seedpack.import_pack(seedpack.read_pack(pack), tenant)
    scenario = next(s for s in tenant.catalog.scenarios.list() if s.seed_id == scenario_id)
    player = scenario.player_id or tenant.catalog.players.list()[0].id
    cid = service.start(tenant, report["world_id"], player, scenario.id).campaign.id
    kobold = KoboldClient(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001"))
    model = Recording(kobold)
    name = (await kobold.check_status()).get("model", "?")
    window = min(await kobold.context_limit() or context_tokens, context_tokens)
    steps = []

    async def play(label, text, **kw):
        start, done, error = time.monotonic(), None, ""
        async for ev in service.turn(tenant, model, cid, text, context_tokens=window, **kw):
            if "done" in ev:
                done = ev
            elif "error" in ev:
                error = ev["error"]
        dbg = service.debug(tenant, cid, window)
        sent = model.sent[-1] if model.sent else []
        step = {"step": label, "input": text, "error": error, "seconds": round(time.monotonic() - start, 1),
                "text": (done or {}).get("text", ""), "words": len(((done or {}).get("text") or "").split()),
                "revision": (done or {}).get("revision"), "retake": bool((done or {}).get("retake")),
                # A take's prompt carries the old take's quote as a note, which the rebuild leaves out (D-26).
                "debug_prompt_matches": (None if kw.get("retake") or "((" in text
                                         else bool(dbg["prompt"]) and dbg["prompt"]["messages"] == sent),
                "debug_prompt_note": dbg["prompt_note"]}
        steps.append(step)
        print(f"{label}: {step['words']} words, {step['seconds']} s, rev {step['revision']}, retake {step['retake']}, "
              f"debug matches {step['debug_prompt_matches']}{' ERROR ' + error if error else ''}", flush=True)
        return step

    first = await play("default length", "I step off the ferry and ask Old Tom where a stranger can find a bed tonight.")
    for length in ("short", "paragraph", "two", "passage"):
        service.set_options(tenant, cid, CampaignOptionsRequest(reply_length=length))
        await play(f"length {length}", "I look along the sea wall at the lanterns.")
    service.set_options(tenant, cid, CampaignOptionsRequest(reply_length=""))
    before = await play("a turn to take again", "I ask Old Tom who keeps the lanterns lit.")
    again = await play("another take", "", retake=True)
    again["shared_5_word_runs"] = runs(before["text"], again["text"])
    again["one_commit"] = again["revision"] == (before["revision"] or 0) + 1
    rewrite = await play("rewrite with a note", "((Old Tom answers with a riddle))", retake=True)
    rewrite["shared_5_word_runs"] = runs(again["text"], rewrite["text"])
    rewrite["followed_note"] = "riddle" in rewrite["text"].lower()
    timeline = [e for e in tenant.campaigns.read_timeline(cid) if e.type == "narration" and e.source == "model"]
    await kobold.close()
    return {"pack": pack.name, "model": name, "context": window, "at": datetime.now().isoformat(),
            "summary": {"errors": sum(bool(s["error"]) for s in steps),
                        "words_by_length": {s["step"]: s["words"] for s in steps if s["step"].startswith(("length", "default"))},
                        "retake_one_commit": again.get("one_commit"),
                        "retake_shared_runs": again.get("shared_5_word_runs"),
                        "rewrite_shared_runs": rewrite.get("shared_5_word_runs"),
                        "rewrite_followed_note": rewrite.get("followed_note"),
                        "turns_on_the_timeline": len(timeline),
                        "debug_matches": f'{sum(bool(s["debug_prompt_matches"]) for s in steps)}/'
                                         f'{sum(s["debug_prompt_matches"] is not None for s in steps)} plain turns',
                        "first_turn_words": first["words"]},
            "steps": steps}


def markdown(r: dict) -> str:
    lines = [f"# Player tools: {r['pack']} — {r['at'][:16]}", f"Model: {r['model']} · context {r['context']}", "",
             "```json", json.dumps(r["summary"], indent=2), "```"]
    for s in r["steps"]:
        lines += ["", f"### {s['step']}: {s['input']}", f"{s['words']} words · {s['seconds']} s · retake {s['retake']}"
                  f" · debug matches {s['debug_prompt_matches']}", "", s["text"] or f"(error: {s['error']})"]
    return "\n".join(lines) + "\n"


def main_cli() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--scenario", default="arrival")
    ap.add_argument("--context", type=int, default=16384, help="largest context window to use")
    args = ap.parse_args()
    result = asyncio.run(run(args.pack.resolve(), args.scenario, args.context))
    out = ROOT / "eval" / "campaign" / "results"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"retake-{result['pack']}-{datetime.now().strftime('%Y%m%d-%H%M')}"
    (out / f"{stem}.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
    (out / f"{stem}.md").write_text(markdown(result))
    print(json.dumps(result["summary"]))
    print(f"results: {out / stem}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main_cli())
