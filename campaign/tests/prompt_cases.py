"""One-player scenes whose prompts must not change (SEVERAL_PLAYERS_PLAN.md D-17). `python -m
campaign.tests.prompt_cases OUT.json` writes them; `test_prompt_golden` compares the saved ones from `master`
with today's. Built only from test_narrator's fixtures and fixed ids, so every run gives the same bytes."""
from __future__ import annotations

import json
import sys

from campaign import narrator as cp
from campaign.models import Event
from campaign.tests.test_narrator import scene, scene_without_world, turns


def _ev(i, **kw):
    return Event(id=f"e{i}", seq=i, timestamp="2026-01-01T00:00:00Z", **kw)


def _history():
    out = []
    for e in turns(4):
        out.append(e.model_copy(update={"id": f"e{e.seq}", "timestamp": "2026-01-01T00:00:00Z"}))
    return out


def cases():
    out = {}
    out["plain"] = scene()
    out["no_world"] = scene_without_world()
    out["history"] = scene(events=_history())
    out["nearby_and_absent"] = scene(Old_Tom="nearby")
    out["waits"] = scene(player_input="")
    s = scene()
    s.direction = "make it tense"
    out["note"] = s
    s = scene(Old_Tom="present")
    s.state.cast["tom"].held = True
    out["held"] = s
    s = scene(events=[_ev(1, type="player_action", payload={"text": "I wave."}),
                      _ev(2, type="narration", payload={"text": "Mara Vell nods.", "present": ["mara"]},
                          participants=["mara"])])
    out["short_history"] = s
    return out


def dump() -> dict:
    data = {}
    for name, sc in cases().items():
        data[f"turn:{name}"] = cp.compile_turn(sc, 8192).messages
        if "mara" in sc.state.present():
            data[f"core:{name}"] = cp.compile_core(sc, sc.state.cast["mara"], 8192).messages
    return data


if __name__ == "__main__":
    json.dump(dump(), open(sys.argv[1], "w"), indent=1, ensure_ascii=False, sort_keys=True)
