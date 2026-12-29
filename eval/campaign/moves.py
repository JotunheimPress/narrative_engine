"""Are the moves offered to a GM worth a screen? (GM_MOVES_PLAN.md S-3)

    KOBOLD_URL=http://127.0.0.1:5001 FORTUNA_URL=http://127.0.0.1:8009 .venv/bin/python eval/campaign/moves.py run
    … moves.py run --cases 1,2       only these, kept with what earlier runs of the same folder wrote
    … moves.py sheets                the two files to read, from what has been run

Uses the shared GPU: ask the owner first. Each case of moves_cases.json is set up in a throwaway file store. For each:
the three moves, then the narration of a draft from the first unmarked move and of one without a move (no extraction:
it isn't what is judged). Read `1-drafts.md` first: the two drafts, unnamed. Then `2-moves.md`: the moves, their marks,
and which draft was which. Results go to eval/campaign/results/moves/ (git-ignored).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "eval/campaign")]

from campaign import cast as cast_mod  # noqa: E402
from campaign import service  # noqa: E402
from campaign.models import CastChange, Event, SceneChange  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402
from story import fresh  # noqa: E402

CASES = json.loads((ROOT / "eval/campaign/moves_cases.json").read_text(encoding="utf-8"))
OUT = ROOT / "eval/campaign/results/moves"


def member(state, name: str) -> str:
    mid = cast_mod.match(state, name)
    assert mid, f"{name} isn't in the cast"
    return mid


def setup(case: dict):
    tenant, cid = fresh(case["world"])
    st = tenant.campaigns.load_state(cid)
    service.change_scene(tenant, cid, SceneChange(location=case["place"], present=[member(st, n) for n in case["here"]]))
    for n in case.get("hold", []):
        service.change_cast(tenant, cid, member(st, n), CastChange(action="hold"))
    st = tenant.campaigns.load_state(cid)
    tenant.campaigns.commit(cid, [Event(type="narration", source="model", payload={"text": t}) for t in case["turns"]],
                            st, st.state_revision)
    return tenant, cid


async def narration(tenant, model, cid: str, case: dict, direction: str, window: int) -> dict:
    t0, first, text = time.monotonic(), 0.0, ""
    async for ev in service.generate(tenant, model, cid, case["action"], direction, window, extract=False):
        if "token" in ev and not first:
            first = time.monotonic() - t0
        if "generated" in ev:
            text = "\n\n".join((f"[{s['speaker']}] " if s.get("speaker") else "") + s["text"] for s in ev["generated"].segments)
        if "error" in ev:
            text = f"(failed: {ev['error']})"
    return {"text": text, "first": round(first, 1), "all": round(time.monotonic() - t0, 1)}


async def one(n: int, case: dict, model, window: int) -> dict:
    tenant, cid = setup(case)
    asked = case.get("direction", "")
    t0 = time.monotonic()
    try:
        got = await service.offer_moves(tenant, model, cid, case["action"], asked, window)
    except service.Refused as exc:
        got = {"moves": [], "checked": False, "error": str(exc)}
    took = round(time.monotonic() - t0, 1)
    usable = [m for m in got["moves"] if not m["refused"]]
    pick = next((m for m in usable if not m["doubt"]), usable[0] if usable else None)
    direction = "\n".join(x for x in (asked, pick["text"] if pick else "") if x)
    out = {"case": n, **got, "took": took, "picked": pick["id"] if pick else "",
           "with": await narration(tenant, model, cid, case, direction, window) if pick else None,
           "without": await narration(tenant, model, cid, case, asked, window)}
    print(f"{n:2}: moves {took} s, {len(usable)} usable, checked {got['checked']}; draft with {(out['with'] or {}).get('all')} s, "
          f"without {out['without']['all']} s", flush=True)
    return out


async def run(which: list) -> None:
    model = KoboldClient(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001"))
    window = min(await model.context_limit() or 16384, 16384)
    OUT.mkdir(parents=True, exist_ok=True)
    for n in which:                                # each kept as it is made: a stopped run loses one case
        got = await one(n, CASES[n - 1], model, window)
        (OUT / f"case-{n:02}.json").write_text(json.dumps(got, indent=1, ensure_ascii=False), encoding="utf-8")


def sheets() -> None:
    done = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(OUT.glob("case-*.json"))]
    first = ["# Read this first: two drafts of each turn\n\nOne of them was written from a move, the other wasn't. For each, "
             "write A, B or same: which would you rather put in the story?\n"]
    then = ["# Then this: the moves\n\nFor each move: worth picking (y/n)? Is its mark, or having none, right (y/n)? For the "
            "draft written from the picked one: did it do what the move said (y/n)?\n"]
    for d in done:
        case, order = CASES[d["case"] - 1], ["with", "without"]
        random.Random(f"moves-{d['case']}").shuffle(order)
        head = (f"\n## {d['case']}. {case['place']}, with {', '.join(case['here'])}\n\n" + "\n\n".join(case["turns"])
                + f"\n\n> {case['action']}\n")
        if d["with"]:
            first.append(head + "".join(f"\n### {name}\n\n{d[k]['text']}\n" for name, k in zip("AB", order)) + "\nBetter: \n")
        then.append(head + f"\n({case['why']}" + (f"; the GM asked: {case['direction']}" if case.get("direction") else "")
                    + ("" if d["checked"] else "; Fortuna wasn't asked") + ")\n\n" + "\n".join(
                        f"- **{m['text']}**" + (" (picked)" if m["id"] == d["picked"] else "")
                        + (f"\n  - refused: {m['refused']}" if m["refused"] else "")
                        + (f"\n  - doubt: {m['doubt']}" if m["doubt"] else "") + "\n  - worth picking:   mark right: "
                        for m in d["moves"]) + (f"\n\nWritten from the move: {'AB'[order.index('with')]}. Did it do it: \n"
                                                if d["with"] else f"\n\nNo move: {d.get('error', 'none could be used')}\n"))
    times = [d["took"] for d in done]
    print(f"{len(done)} cases, {sum(len(d['moves']) for d in done)} moves, "
          f"{sum(bool(m['refused']) for d in done for m in d['moves'])} refused, "
          f"{sum(bool(m['doubt']) for d in done for m in d['moves'])} doubted, median {statistics.median(times)} s for the "
          f"moves; first words with a move {statistics.median(d['with']['first'] for d in done if d['with'])} s, without "
          f"{statistics.median(d['without']['first'] for d in done)} s")
    for name, lines in (("1-drafts.md", first), ("2-moves.md", then)):
        (OUT / name).write_text("\n".join(lines), encoding="utf-8")
        print(OUT / name)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["run", "sheets"])
    ap.add_argument("--cases", default="")
    a = ap.parse_args()
    if a.what == "run":
        asyncio.run(run([int(x) for x in a.cases.split(",")] if a.cases else list(range(1, len(CASES) + 1))))
    sheets()


if __name__ == "__main__":
    main()
