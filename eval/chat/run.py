"""Play a scripted chat against a live KoboldCPP and record it (WHIMSY_CHAT_PLAN.md S-12), for reading
beside companion's run of the same script (`eval/chat/companion_side.py`, then `eval/chat/compare.py`).

Run it in the image, which has the embedder, on the host network, with a throwaway store:

    podman run --rm --network host -v "$PWD/eval:/app/eval:z" \\
        -e KOBOLD_URL=http://127.0.0.1:5001 -e FORTUNA_URL=http://127.0.0.1:8009 \\
        localhost/narrative_engine:s12 python3 eval/chat/run.py \\
        --card eval/chat/results/CARD.json --persona eval/chat/results/PERSONA.json \\
        --script eval/chat/results/SCRIPT.json

The card and persona are companion's own files (a card, a persona), imported as this engine imports them.
A script is `{"name", "turns": [player lines], "settings": {chat settings}}`. Each line is played as the
API plays it (`service.prepare`, then `service.turn` with the memory jobs). Recorded per turn: the reply, the
time to the first token and in total, the relationship, mood and milestones from `done`, and whether the
guard tidied it. Results go to eval/chat/results/<name>-ne-<time>.json (git-ignored), never data/.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from campaign import convert  # noqa: E402
from campaign.files import open_tenant  # noqa: E402
from campaign.jobs import MemoryJobs  # noqa: E402
from chat import service  # noqa: E402
from chat.models import ChatCreate, ChatSettingsPatch, ChatTurn  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402

RESULTS = Path(__file__).resolve().parent / "results"


def model_name(url: str) -> str:
    try:
        with urllib.request.urlopen(f"{url}/oracle/v1/capabilities", timeout=5) as r:
            return json.load(r).get("model") or "?"
    except Exception:  # noqa: BLE001 — only a label
        return "?"


async def run(card: dict, persona: dict, script: dict) -> dict:
    url = os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001")
    t = open_tenant(Path(tempfile.mkdtemp(prefix="chat-eval-")), "s12")
    template = t.catalog.templates.save(convert.template_from_card(card))
    player = t.catalog.players.save(convert.players_from(persona)[0])
    service.change_settings(t, ChatSettingsPatch(**script.get("settings", {})))
    chat = service.create(t, ChatCreate(template_id=template.id, player_id=player.id))
    model = KoboldClient(url)
    window = await model.context_limit() or 8192
    jobs = MemoryJobs()
    turns = []
    for n, line in enumerate(script["turns"], 1):
        req, note = service.prepare(t, chat.id, ChatTurn(text=line))
        await jobs.step_aside()
        start, first, done, text = time.monotonic(), None, {}, ""
        async for ev in service.turn(t, model, chat.id, req, window, jobs=jobs, note=note):
            if "token" in ev:
                first = first if first is not None else time.monotonic() - start
                text += ev["token"]
            elif "message_id" in ev or "error" in ev:        # `done` (the API names the event) or `error`
                done = ev
        total = time.monotonic() - start
        stored = service.load(t, chat.id).messages[-1]
        turns.append({"n": n, "input": line, "reply": stored.content if "message_id" in done else text,
                      "error": done.get("error", ""), "first_token_s": round(first or 0, 1), "total_s": round(total, 1),
                      "relationship": done.get("relationship"), "mood": done.get("mood"),
                      "milestones": done.get("milestones", []), "tidied": bool(done.get("tidied"))})
        print(f"[{n}] {total:.1f}s first {first or 0:.1f}s  {turns[-1]['relationship']}", flush=True)
    await asyncio.gather(*jobs.tasks)
    p = t.chats.pairing(template.id, player.id)
    return {"side": "narrative_engine", "model": model_name(url), "context": window, "card": template.name,
            "persona": player.name, "turns": turns, "relationship": p.relationship.model_dump(),
            "moments": [m.model_dump() for m in p.memory.moments]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--card", required=True, type=Path)
    ap.add_argument("--persona", required=True, type=Path)
    ap.add_argument("--script", required=True, type=Path)
    a = ap.parse_args()
    script = json.loads(a.script.read_text())
    out = asyncio.run(run(json.loads(a.card.read_text()), json.loads(a.persona.read_text()), script))
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{script.get('name', 'chat')}-ne-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(out, indent=2))
    print(path)


if __name__ == "__main__":
    main()
