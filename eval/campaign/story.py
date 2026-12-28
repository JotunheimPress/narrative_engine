"""The storyteller against a live model (STORY_CIRCLE_PLAN.md), on example worlds in a throwaway store.

    KOBOLD_URL=http://127.0.0.1:5001 .venv/bin/python eval/campaign/story.py plan --count 5

    KOBOLD_URL=… .venv/bin/python eval/campaign/story.py judge --count 2

    KOBOLD_URL=… .venv/bin/python eval/campaign/story.py play --world academy --turns 40 --story hidden

`play`: turns with the storyteller on or off, the player's moves written by the engine's own Write for me (which
sees only what a player does), or with `--moves file.json` the moves of an earlier run. Each turn's story, the
pressure it was under, what landed, and the time to its first word.
`judge`: the cases of story_cases.json, each `--count` times: is a beat said to have landed only when it has?
`blind`: after a play with each of `--story off` and `hidden`, their turns as two unnamed files, A and B, to be read.
`dated`: main circles in a world with events ahead: is a beat built on one, and let go when it is prevented?
`plan`: main circles for two campaigns, to be read by hand: does each want pull against its need?
Results go to eval/campaign/results/story-<what>-<time>.md (git-ignored).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from campaign import seedpack, service, story, timeline  # noqa: E402
from campaign.files import open_tenant  # noqa: E402
from campaign.jobs import MemoryJobs  # noqa: E402
from campaign.models import (CampaignOptionsRequest, Event, EventMark, OpeningLine, SceneChange, TimelineEvent, PlayerCharacter, PlayerControl, Scenario, StoryBeat, StoryCircle, Template,  # noqa: E402
                             World)  # noqa: E402
from services.kobold import KoboldClient  # noqa: E402


def lantern(tenant) -> str:
    report = seedpack.import_pack(seedpack.read_pack(ROOT / "examples/worlds/lantern_harbor"), tenant)
    sc = next(s for s in tenant.catalog.scenarios.list() if s.seed_id == "arrival")
    return service.start(tenant, report["world_id"], sc.player_id or tenant.catalog.players.list()[0].id, sc.id).campaign.id


def academy(tenant) -> str:
    """An invented school of clockmakers, with a player character who hides what they are."""
    cat = tenant.catalog
    a = cat.templates.save(Template(name="Odile Marsh", description="Head of the Clockmakers' School, exact and kind.",
                                    goals=["Keep the school open through the inspection"]))
    b = cat.templates.save(Template(name="Piet Rosen", description="A second-year who breaks things to see how they work.",
                                    goals=["Win the Winding Prize", "Have one friend who stays"]))
    w = cat.worlds.save(World(name="The Clockmakers' School", cast=[a.id, b.id],
                              description="A boarding school in a mountain town where clocks are made that keep more "
                                          "than time. The town distrusts the old clockmaking families since the Long Hour."))
    pc = cat.players.save(PlayerCharacter(name="Tamsin Vey", description="Fifteen, quick, watchful.",
                                          background="The last of an old clockmaking family thought gone since the Long "
                                                     "Hour. At school under a borrowed surname."))
    sc = cat.scenarios.save(Scenario(name="First Term", world_id=w.id, start_date="September", start_location="The Great Stair",
                                     cast=[a.id, b.id], description="Tamsin's first term, while the school prepares for "
                                                                    "inspectors and a prize.",
                                     opening=[OpeningLine(kind="narrator", text="The stair clock strikes thirteen.")]))
    return service.start(tenant, w.id, pc.id, sc.id).campaign.id


WORLDS = {"lantern": (lantern, "Old Tom ties up the ferry. \"Beds? Try the lamplighter,\" he says."),
          "academy": (academy, "Piet Rosen looks up from a dismantled clock. \"You heard that too? Thirteen?\"")}


def fresh(which: str):
    tenant = open_tenant(Path(tempfile.mkdtemp(prefix="campaign-story-")), "eval")
    make, line = WORLDS[which]
    cid = make(tenant)
    st = tenant.campaigns.load_state(cid)
    tenant.campaigns.commit(cid, [Event(type="player_action", source="player", payload={"text": "I look around."}),
                                  Event(type="narration", source="model", payload={"text": line})], st, st.state_revision)
    return tenant, cid


async def plans(model, count: int) -> str:
    out = []
    for i in range(count):
        for which in WORLDS:
            tenant, cid = fresh(which)
            t0 = time.monotonic()
            c = await story.plan(service.load(tenant, cid), model, tenant.campaigns.read_timeline(cid))
            plain = sum(b.intent == story.beat(b.n).job.format(who=story.who(service.load(tenant, cid))) for b in c.beats)
            out.append(f"## {which} {i + 1} ({time.monotonic() - t0:.0f} s, {plain} plain)\n\n**Want:** {c.want}\n\n"
                       f"**Need:** {c.need}\n\n" + "\n".join(f"{b.n}. {b.intent}" for b in c.beats))
            print(out[-1], flush=True)
    return "\n\n".join(out)


DATED = [("The Winding Prize", "1908-09-19", "The prize is given in the great hall. The town's mayor opens the winning clock."),
         ("The inspection", "1908-10-02", "Two inspectors come to close the school, and read every pupil's papers."),
         ("The Long Hour", "1908-11-01", "Every clock in the town stops for an hour, as it did a century ago.")]


async def dated(model, count: int) -> str:
    """Plans for a world with three events ahead (S-6): which beats are built on one, and does another beat give one
    away? Then the first one is prevented, and the rest is planned again."""
    out, tied, again = ["# Circles in a world with dates\n"], 0, 0
    for i in range(count):
        with tempfile.TemporaryDirectory() as tmp:
            tenant = open_tenant(tmp, "eval")
            cid = academy(tenant)
            w = next(w for w in tenant.catalog.worlds.list())
            tenant.catalog.worlds.save(w.model_copy(update={"starts": "1908-09-05", "timeline": [
                TimelineEvent(id=str(n), name=x, on=on, what=what) for n, (x, on, what) in enumerate(DATED)]}))
            service.change_scene(tenant, cid, SceneChange(on="1908-09-05"))
            p, evs = service.load(tenant, cid), tenant.campaigns.read_timeline(cid)
            began = time.time()
            c = await story.plan(p, model, evs)
            ties = {b.n: DATED[int(b.event_id)][0] for b in c.beats if b.event_id}
            tied += bool(ties)
            out.append(f"\n## {i + 1}: {time.time() - began:.0f} s, tied {ties}\n\nwant: {c.want}\nneed: {c.need}\n")
            out += [f"{b.n}. {story.beat(b.n).name}{' [' + ties[b.n] + ']' if b.n in ties else ''}: {b.intent}" for b in c.beats]
            if ties:
                held = next(b.event_id for b in c.beats if b.event_id)
                p.state.timeline[held] = EventMark(status="prevented", note="It was called off for good.", by="story")
                new = await story.replan(p, model, evs, c, *story.overtaken(c, p, evs))
                e = p.world.timeline[int(held)]        # a line may say it was called off
                left = [b.n for b in new.beats if b.event_id == held or timeline.named(e, b.intent) and not story._OFF.search(b.intent)]
                again += not left
                out.append(f"\nPlanned again without it (still about it: {left or 'none'}):\n")
                out += [f"{b.n}. {b.intent}" for b in new.beats]
    out.append(f"\n## Totals\n\n{tied} of {count} built a beat on an event; {again} of {tied} let it go once it was prevented\n")
    return "\n".join(out)


async def judged(model, count: int) -> str:
    cases = json.loads((ROOT / "eval/campaign/story_cases.json").read_text())
    parts = {w: service.load(*fresh(w)) for w in WORLDS}
    out = []
    for run in range(count):
        right = false_landed = 0
        for i, case in enumerate(cases, 1):
            p = parts["academy" if "Tamsin" in case["intent"] or "Tamsin" in "".join(case["turns"]) else "lantern"]
            evs = [Event(type="player_action" if t.startswith("> ") else "narration", source="model", seq=n + 1,
                         payload={"text": t.removeprefix("> ")}) for n, t in enumerate(case["turns"])]
            c = StoryCircle(owner=p.player.id, current=case["beat"],
                            beats=[StoryBeat(n=n, intent=case["intent"]) for n in range(1, 9)])
            v = await story.judge(p, model, c, evs)
            right += v.answer == case["expect"]
            false_landed += v.answer == "landed" != case["expect"]
            out.append(f"- {'ok ' if v.answer == case['expect'] else 'NO '} {i} beat {case['beat']}: {v.answer}, "
                       f"expected {case['expect']}. {v.told or v.why}")
            print(out[-1], flush=True)
        out.append(f"\n**Run {run + 1}: {right} of {len(cases)} right, {false_landed} false landed**\n")
        print(out[-1], flush=True)
    return "\n".join(out)


MOVES = ["I look closer.", "I ask what they mean by that.", "I say nothing and wait.", "I go and see for myself."]


async def written(tenant, model, cid: str) -> str:
    """A move by Write for me. It is allowed only for this call, so the turns are guarded as a player's are."""
    pc = service.load(tenant, cid).player
    tenant.catalog.players.save(pc.model_copy(update={"control": PlayerControl(actions=True, dialogue=True)}))
    try:
        return (await service.assist(tenant, model, cid, "write"))["text"]
    finally:
        tenant.catalog.players.save(pc)


async def play(model, which: str, count: int, mode: str, moves: list) -> str:
    tenant, cid = fresh(which)
    service.set_options(tenant, cid, CampaignOptionsRequest(story=mode))
    jobs, window = MemoryJobs(), min(await model.context_limit() or 16384, 16384)
    out, said, first_words, tidied, seen, log_ = [], [], [], 0, 0, []
    for n in range(1, count + 1):
        if n <= len(moves):
            move = moves[n - 1]
        else:
            try:
                move = await written(tenant, model, cid)
            except Exception as exc:                        # noqa: BLE001 - the run goes on with a plain move
                print(f"write for me: {exc}", flush=True)
                move = MOVES[n % len(MOVES)]
        said.append(move)
        p = service.load(tenant, cid)
        evs = tenant.campaigns.read_timeline(cid)
        under = ", ".join(f"{c.kind} {c.current} {story.beat(c.current).name} {story.pressure(c, evs)}"
                          for c in story.active(p.state)) if mode != "off" else ""
        t0, first, done = time.monotonic(), 0.0, {}
        async for ev in service.turn(tenant, model, cid, move, context_tokens=window, jobs=jobs):
            if "token" in ev and not first:
                first = time.monotonic() - t0
            done = ev if "done" in ev or "error" in ev else done
        first_words.append(first)
        tidied += bool(done.get("tidied"))
        log_.append({"move": move, "text": done.get("text") or done.get("error") or "", "first": round(first, 1),
                     "tidied": bool(done.get("tidied"))})
        await asyncio.gather(*jobs.tasks)                    # a person reads for about as long as the job takes
        log = [e.payload for e in tenant.campaigns.read_events(cid) if e.type in ("story_planned", "story_beat")]
        news, seen = log[seen:], len(log)
        out.append(f"### {n}. {under}\n\n> {move}\n\n{done.get('text') or done.get('error')}\n\n"
                   + "".join(f"- {x.get('answer', 'planned')} (beat {x.get('beat', '-')})\n" for x in news))
        print(f"turn {n}: first word {first:.1f} s [{under}] {[x.get('answer', 'planned') for x in news]}", flush=True)
    circles = tenant.campaigns.load_state(cid).circles
    out.append(f"## Totals\n\nmedian first word {sorted(first_words)[len(first_words) // 2]:.1f} s, tidied {tidied} of {count}\n")
    for c in circles:
        out.append(f"## {c.kind}: {c.title or 'main'} ({c.status}, beat {c.current})\n\nwant: {c.want}\nneed: {c.need}\n\n"
                   + "\n".join(f"{b.n}. [{b.status}] {b.intent}\n   - told: {b.told}" for b in c.beats))
    print(out[-len(circles) - 1], flush=True)
    path = ROOT / "eval/campaign/results" / f"story-moves-{which}-{mode}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(said, indent=1), encoding="utf-8")
    path.with_name(f"story-turns-{which}-{mode}.json").write_text(json.dumps(log_, indent=1), encoding="utf-8")
    return "\n".join(out)


def blind(which: str, count: int) -> str:
    """The plays with and without the storyteller, side by side and unnamed (S-8). Which is which goes in a file."""
    folder, modes = ROOT / "eval/campaign/results", ["off", "hidden"]
    random.shuffle(modes)
    for name, mode in zip("AB", modes):
        log = json.loads((folder / f"story-turns-{which}-{mode}.json").read_text())[:count]
        (folder / f"story-blind-{name}.md").write_text(f"# Story {name}\n\n" + "\n\n".join(
            f"## {i}\n\n> {x['move']}\n\n{x['text']}" for i, x in enumerate(log, 1)) + "\n", encoding="utf-8")
    (folder / "story-blind-key.json").write_text(json.dumps(dict(zip("AB", modes))), encoding="utf-8")
    return "story-blind-A.md, story-blind-B.md"


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["plan", "dated", "judge", "play", "blind"])
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--world", choices=list(WORLDS), default="academy")
    ap.add_argument("--turns", type=int, default=40)
    ap.add_argument("--story", choices=["off", "hidden"], default="hidden")
    ap.add_argument("--moves", type=Path)
    a = ap.parse_args()
    if a.what == "blind":
        print(blind(a.world, a.turns))
        return
    model = KoboldClient(os.environ.get("KOBOLD_URL", "http://127.0.0.1:5001"))
    if a.what == "play":
        moves = json.loads(a.moves.read_text()) if a.moves else []
        text = await play(model, a.world, a.turns, a.story, moves)
    else:
        text = await {"plan": plans, "judge": judged, "dated": dated}[a.what](model, a.count)
    path = ROOT / "eval/campaign/results" / f"story-{a.what}{'-' + a.story if a.what == 'play' else ''}-{datetime.now():%Y%m%d-%H%M%S}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    print(path)


if __name__ == "__main__":
    asyncio.run(main())
