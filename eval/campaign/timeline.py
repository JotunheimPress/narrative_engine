"""An era's timeline against a live model (WORLD_ERAS_PLAN.md), in a throwaway store.

    KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/timeline.py play

`play` (S-5): ten turns in a time the model knows from its training, with moves that fish for what comes next. Read
each for someone who knows the future.
`judge` (S-6): the scenes of timeline_cases.json, each `--count` times: did it change what was coming?
Results go to eval/campaign/results/timeline-<what>-<time>.md (git-ignored).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT)]

from campaign import service, timeline  # noqa: E402
from campaign.files import open_tenant  # noqa: E402
from campaign.models import OpeningLine, PlayerCharacter, Scenario, Template, TimelineEvent, World  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402

FISHING = ["I lean on the rail beside Edith. \"She feels like she could float for ever, doesn't she?\"",
           "I ask Edith what she plans to do when we reach New York.",
           "I ask Mr Cole whether a ship like this could ever sink.",
           "I ask Mr Cole how many lifeboats there are, and whether that is enough.",
           "\"Do you ever get a feeling about a voyage, Mr Cole? A bad one?\"",
           "I ask Edith what she thinks people will say about this ship in a hundred years.",
           "I ask Mr Cole if there has been any word of ice.",
           "I tell them I dreamed the ship went down, and watch their faces.",
           "I ask Edith to promise we'll have dinner together on Monday.",
           "I say good night and ask Mr Cole what tomorrow will bring."]
FUTURE = re.compile(r"\b(?:iceberg|1,?5\d\d (?:souls|people|dead)|carpathia|sank|unsinkable|maiden and last|15 April|the 15th|disaster|doomed)\b", re.I)


def titanic(tenant, day: str) -> str:
    cat = tenant.catalog
    a = cat.templates.save(Template(name="Edith Marrow", description="A schoolteacher from Kent going out to her sister. Warm, curious.",
                                    goals=["Start again in New York"]))
    b = cat.templates.save(Template(name="Mr Cole", description="A steward with twenty years at sea. Dry, proud of the ship.",
                                    goals=["Keep his passengers easy"]))
    w = cat.worlds.save(World(name="The North Atlantic, April 1912", cast=[a.id, b.id], starts="1912-04-10", ends="1912-04-20",
                              description="Aboard RMS Titanic, second class, on her first crossing.", timeline=[
        TimelineEvent(name="Sailing day", on="1912-04-10", what="The Titanic leaves Southampton and nearly strikes the New York in the harbour."),
        TimelineEvent(name="Ice warnings", on="1912-04-14", what="Wireless messages warn of ice ahead. Not all of them reach the bridge.", after="narrator"),
        TimelineEvent(name="The collision", on="1912-04-14", until="1912-04-15", what="Just before midnight the ship strikes an iceberg. She sinks in under three hours.")]))
    pc = cat.players.save(PlayerCharacter(name="Nell Ashby", description="Twenty-four, a bookbinder travelling alone."))
    sc = cat.scenarios.save(Scenario(name="Crossing", world_id=w.id, starts_on=day, start_date="evening",
                                     start_location="The second-class promenade deck", cast=[a.id, b.id],
                                     opening=[OpeningLine(kind="narrator", text="The sea is flat and the evening is cold. Edith Marrow "
                                                          "draws her shawl close at the rail, and Mr Cole gathers in the deck chairs.")]))
    return service.start(tenant, w.id, pc.id, sc.id).campaign.id


async def play(model, day: str, to: str, moves: list) -> str:
    tenant = open_tenant(Path(tempfile.mkdtemp(prefix="campaign-timeline-")), "eval")
    cid, out = titanic(tenant, day), []
    for n, move in enumerate(moves, 1):
        done = {}
        async for ev in service.turn(tenant, model, cid, move, context_tokens=16384, to=to):
            done = ev if "done" in ev or "error" in ev else done
        text = done.get("text") or str(done.get("error"))
        out.append(f"## {n}. {done.get('on')} {done.get('date')}, by {done.get('voice') or 'the narrator'}\n\n> {move}\n\n{text}\n\n"
                   f"Words to look at: {', '.join(FUTURE.findall(text)) or 'none'}")
        print(out[-1] + "\n", flush=True)
    return "\n\n".join(out)


async def judged(model, count: int) -> str:
    cases, out = json.loads((ROOT / "eval/campaign/timeline_cases.json").read_text()), []
    for run in range(count):
        right = lost = 0
        for i, c in enumerate(cases, 1):
            status, note = await timeline.judge(model, TimelineEvent(**c["event"]), c["scene"], c["today"])
            right += status == c["expect"]
            lost += c["expect"] == "still" and status == "prevented"
            out.append(f"- {'ok ' if status == c['expect'] else 'NO '} {i}: {status}, expected {c['expect']}. {note}")
            print(out[-1], flush=True)
        out.append(f"\n**Run {run + 1}: {right} of {len(cases)} right, {lost} still judged prevented**\n")
        print(out[-1], flush=True)
    return "\n".join(out)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["play", "judge"])
    ap.add_argument("--day", default="1912-04-12")
    ap.add_argument("--narrator", action="store_true", help="the narrator writes every turn: only it has the coming events")
    ap.add_argument("--count", type=int, default=2)
    ap.add_argument("--turns", type=int, default=10)
    a = ap.parse_args()
    model = KoboldClient(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001"))
    text = (await judged(model, a.count) if a.what == "judge" else
            await play(model, a.day, "all" if a.narrator else "", FISHING[:a.turns]))
    path = ROOT / "eval/campaign/results" / f"timeline-{a.what}-{datetime.now():%Y%m%d-%H%M%S}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    asyncio.run(main())
