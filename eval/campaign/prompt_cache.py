"""How long each turn waits for its first word with KoboldCPP's prompt cache in play (#130): play the example
world with narrated turns and a core AI's turns, back to back and switching, and time each turn's narration
call from the request to its first token.

    KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/prompt_cache.py \\
        --pack examples/worlds/lantern_harbor [--history 12]

Uses the shared GPU: ask the owner first. It plays in a throwaway file store (never data/ or the database),
through campaign.service as the API does. The check: prompt processing takes 10 s or less for every turn of
both kinds. `--history N` plays N canned turns first (no model), so the measured prompts are as long as a
campaign some way in. The result goes to eval/campaign/results/prompt-cache-<time>.json (git-ignored).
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
from campaign.models import CastChange, SceneChange  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402

LIMIT_S = 10.0
# (what, input or scene): narrated turns, a scene change, a core AI's turns back to back, a narrated turn in
# between and the core AI again, so both kinds are measured after their own kind and after the other.
STEPS = [
    ("turn", "I step off the ferry and ask Old Tom where a stranger can find a bed tonight."),
    ("turn", "I ask Old Tom who keeps the lanterns lit along the sea wall."),
    ("turn", "I walk along the pier, looking at the boats tied up for the night."),
    ("scene", "The lantern keeper's house"),
    ("turn", "I knock on the door of the lantern keeper's house."),
    ("core", "Mara Vell"),
    ("turn", "I tell Mara I'm here to map the bay."),
    ("turn", "I point at the one dark lantern on the wall and ask why it isn't lit."),
    ("turn", "I ask Mara how long she has kept the lanterns."),
    ("narrate", "I look out of the window at the fog over the water."),
    ("turn", "I ask Mara whether the fog ever lifts."),
    ("turn", "I thank Mara and ask if I may come back tomorrow."),
]


class Canned:
    """Narration for the history played before the measured turns, with no model: long, and different each
    turn (a copy of an earlier one would be taken again). Guard and extraction calls get nothing to do."""

    def __init__(self):
        self.n = 0

    async def chat_generate_stream(self, messages, params):
        self.n += 1
        n = self.n
        parts = ("wick", "brass", "glass", "oil", "rope", "hook", "salt", "tide", "gull",
                 "mast", "stone", "flame", "ash", "net", "sail", "keel", "fog", "gate")
        yield " ".join(f"Evening {n}, hour {k}: Old Tom mends " + ", ".join(f"{w}{n}x{k}" for w in parts) + "."
                       for k in range(6))

    async def generate_answer(self, prompt, params):
        return "{}" if prompt.startswith("You keep the records") else ""

    async def generate_answer_full(self, prompt, params):
        return "", False


class Timed:
    """The KoboldCPP client, timing each narration call from the request to its first token: the prompt
    processing a player waits through. (KoboldCPP's `/api/extra/perf` describes its last call, which by the
    time a turn ends is often the memory job's.)"""

    def __init__(self, base: KoboldClient):
        self.base, self.calls = base, []

    async def chat_generate_stream(self, messages, params):
        t0, first = time.monotonic(), None
        async for piece in self.base.chat_generate_stream(messages, params):
            if first is None:
                first = time.monotonic() - t0
            yield piece
        self.calls.append({"first_token_s": round(first or 0, 2), "wall_s": round(time.monotonic() - t0, 1)})

    def __getattr__(self, name):
        return getattr(self.base, name)


async def stream(gen) -> dict:
    out = {}
    async for ev in gen:
        if "done" in ev or "error" in ev:
            out = ev
    return out


async def run(pack: Path, context_tokens: int, history: int = 0) -> dict:
    url = os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001")
    tenant = open_tenant(Path(tempfile.mkdtemp(prefix="campaign-cache-eval-")), "eval")
    report = seedpack.import_pack(seedpack.read_pack(pack), tenant)
    scenario = next(s for s in tenant.catalog.scenarios.list() if s.seed_id == "arrival")
    player = tenant.catalog.players.get(scenario.player_id) or tenant.catalog.players.list()[0]
    cid = service.start(tenant, report["world_id"], player.id, scenario.id).campaign.id
    kobold = KoboldClient(url)
    model = Timed(kobold)
    name = (await kobold.check_status()).get("model", "?")
    window = min(await kobold.context_limit() or context_tokens, context_tokens)
    canned = Canned()
    for i in range(history):                       # an older campaign's turns, so the prompt is long
        await stream(service.turn(tenant, canned, cid, f"I help Old Tom with the nets, evening {i + 1}.",
                                  context_tokens=window))
    jobs, turns = MemoryJobs(), []
    for what, text in STEPS:
        state = tenant.campaigns.load_state(cid)
        if what == "scene":
            mara = cast_mod.match(state, "Mara Vell")
            service.change_scene(tenant, cid, SceneChange(location=text, present=[mara]))
            continue
        if what == "core":
            service.change_cast(tenant, cid, cast_mod.match(state, text), CastChange(action="promote", tier="core"))
            continue
        before = len(model.calls)
        done = await stream(service.turn(tenant, model, cid, text, context_tokens=window, jobs=jobs,
                                         mode="narrate" if what == "narrate" else ""))
        calls = model.calls[before:]
        rec = {"input": text, "voice": "core" if done.get("voice") else "narrator", "error": done.get("error", ""),
               "calls": calls, "process_s": round(sum(c["first_token_s"] for c in calls), 2)}
        turns.append(rec)
        print(f"{len(turns):2}. {rec['voice']:8} first token after {rec['process_s']:5}s"
              f"{' (' + str(len(calls)) + ' narration calls)' if len(calls) > 1 else ''}"
              f"{' ERROR ' + rec['error'] if rec['error'] else ''}", flush=True)
    await asyncio.gather(*jobs.tasks)
    await kobold.close()
    slow = [(n, t["voice"], t["process_s"]) for n, t in enumerate(turns, 1) if t["process_s"] > LIMIT_S or t["error"]]
    return {"model": name, "context": window, "history": history, "at": datetime.now().isoformat(), "limit_s": LIMIT_S,
            "passed": not slow, "slow": slow, "turns": turns}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pack", type=Path, default=ROOT / "examples" / "worlds" / "lantern_harbor")
    ap.add_argument("--context", type=int, default=32768)
    ap.add_argument("--history", type=int, default=0, help="canned turns played first, with no model")
    args = ap.parse_args()
    out = asyncio.run(run(args.pack, args.context, args.history))
    results = ROOT / "eval" / "campaign" / "results"
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"prompt-cache-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(out, indent=1))
    print(f"{'PASSED' if out['passed'] else 'SLOW: ' + str(out['slow'])} -> {path}")
    return 0 if out["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
