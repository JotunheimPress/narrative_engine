"""The same scripted chat in companion, for reading beside this engine's run (WHIMSY_CHAT_PLAN.md S-12).
Run with companion's own venv, from its checkout, against the same KoboldCPP and Fortuna:

    cd ../companion && KOBOLD_URL=http://127.0.0.1:5001 FORTUNA_URL=http://127.0.0.1:8009 .venv/bin/python \\
        ../narrative_engine/eval/chat/companion_side.py --card CARD.json --persona PERSONA.json --script SCRIPT.json

It points companion at a throwaway library before importing it (never your real one), saves the card and
persona there, opens a chat as the page does (`main.create_session`) and plays each line through
`main.chat`. The reads use Fortuna first, as this engine's do (EMOTION_ENGINE, INTIMACY_ENGINE and
GUARD_ENGINE `fortuna`; the running companion uses `compare`). Results, in eval/chat/run.py's shape, go to
this repo's eval/chat/results/<name>-companion-<time>.json.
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

NE = Path(__file__).resolve().parents[2]
RESULTS = NE / "eval" / "chat" / "results"
sys.path.insert(0, str(Path.cwd()))
os.environ["PANTHEON_DATA_DIR"] = tempfile.mkdtemp(prefix="chat-eval-companion-")
for engine in ("EMOTION_ENGINE", "INTIMACY_ENGINE", "GUARD_ENGINE"):
    os.environ[engine] = "fortuna"

import main  # noqa: E402  (after PANTHEON_DATA_DIR)
from models.schema import CharacterCard, ChatRequest, Persona, User  # noqa: E402
from services import auth  # noqa: E402



def model_name(url: str) -> str:
    """As eval/chat/run.py's (not imported: its imports are this engine's, and companion has a `services` too)."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"{url}/oracle/v1/capabilities", timeout=5) as r:
            return json.load(r).get("model") or "?"
    except Exception:  # noqa: BLE001 — only a label
        return "?"


async def drain(resp):
    """A turn's SSE events, with the time to the first token and in total."""
    events, first, buf, start = [], None, "", time.monotonic()
    async for chunk in resp.body_iterator:
        buf += chunk if isinstance(chunk, str) else chunk.decode()
        while "\n\n" in buf:
            block, buf = buf.split("\n\n", 1)
            for line in block.splitlines():
                if line.startswith("data: "):
                    ev = json.loads(line[6:])
                    if "token" in ev and first is None:
                        first = time.monotonic() - start
                    events.append(ev)
    return events, first, time.monotonic() - start


async def run(card: dict, persona: dict, script: dict) -> dict:
    salt = auth.new_salt()
    user = User(username="eval", role="admin", salt=salt, password_hash=auth.hash_password("x", salt))
    main._save_user(user)
    cur = main._ctx_for(user)
    c, p = CharacterCard.model_validate(card), Persona.model_validate({**persona, "is_default": True})
    main._save(c, cur.cards)
    main._save(p, cur.personas)
    session = await main.create_session({"character_id": c.id, "persona_id": p.id}, cur=cur)
    turns = []
    for n, line in enumerate(script["turns"], 1):
        events, first, total = await drain(await main.chat(ChatRequest(session_id=session["id"], input_text=line), cur=cur))
        done = next((e for e in events if e.get("done") or "error" in e), {})
        text = "".join(e.get("token", "") for e in events)
        turns.append({"n": n, "input": line, "reply": done.get("content") or text, "error": done.get("error", ""),
                      "first_token_s": round(first or 0, 1), "total_s": round(total, 1),
                      "relationship": done.get("relationship"), "mood": done.get("mood"),
                      "milestones": done.get("milestones", []), "tidied": bool(done.get("tidied"))})
        print(f"[{n}] {total:.1f}s first {first or 0:.1f}s  {turns[-1]['relationship']}", flush=True)
    await asyncio.gather(*list(main._memory_tasks), return_exceptions=True)
    rel = main._load_relationship(cur, c.id, p.id)
    mem = main._load_character_memory(cur, c.id, p.id)
    return {"side": "companion", "model": model_name(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001")),
            "card": c.name, "persona": p.name, "turns": turns, "relationship": rel.model_dump(),
            "moments": [m.model_dump() for m in (mem.moments if mem else [])]}


def cli() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--card", required=True, type=Path)
    ap.add_argument("--persona", required=True, type=Path)
    ap.add_argument("--script", required=True, type=Path)
    a = ap.parse_args()
    script = json.loads(a.script.read_text())
    out = asyncio.run(run(json.loads(a.card.read_text()), json.loads(a.persona.read_text()), script))
    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{script.get('name', 'chat')}-companion-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(out, indent=2))
    print(path)


if __name__ == "__main__":
    cli()
