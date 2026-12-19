"""Two runs of one script side by side, this engine's and companion's (WHIMSY_PARITY_PLAN.md S-25):

    .venv/bin/python eval/campaign/compare.py eval/campaign/results/NE.json eval/campaign/results/companion-….json

Writes <first>-vs-companion.md beside the first: the two summaries as one table, the wait per turn and
for each kind of voice (companion #154: the core AI's turns and the narrator's), then every turn's two
replies one after the other.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def waits(r: dict) -> dict:
    """Median total and first-token seconds, for the narrator's turns and the core AI's."""
    out = {}
    for kind in ("narrator", "core AI"):
        ts = [t for t in r["turns"] if not t["error"] and ((t.get("voice") or "narrator") == "narrator") == (kind == "narrator")]
        med = lambda xs: sorted(xs)[len(xs) // 2] if xs else None  # noqa: E731
        out[kind] = (len(ts), med([t["total_s"] for t in ts]), med([t["first_token_s"] for t in ts]))
    return out


def markdown(ne: dict, co: dict) -> str:
    lines = [f"# Side by side: {ne['pack']}", f"Engine {ne['at'][:16]} · companion {co['at'][:16]} · model {ne.get('model')}",
             "", "| measure | narrative_engine | companion |", "|---|---|---|"]
    for k in ne["summary"]:
        lines.append(f"| {k} | {ne['summary'].get(k)} | {co['summary'].get(k, '')} |")
    lines += ["", "## Wait (turns, median total s, median first token s)", "", "| voice | narrative_engine | companion |",
              "|---|---|---|"]
    wn, wc = waits(ne), waits(co)
    lines += [f"| {k} | {wn[k]} | {wc[k]} |" for k in wn]
    lines += ["", "| turn | engine s (voice) | companion s (voice) |", "|---|---|---|"]
    for a, b in zip(ne["turns"], co["turns"]):
        lines.append(f"| {a['n']} | {a['total_s']} ({a.get('voice')}) | {b['total_s']} ({b.get('voice')}) |")
    for a, b in zip(ne["turns"], co["turns"]):
        lines += ["", f"## {a['n']}. {a['player']}" + (f" ({a['mode']})" if a.get("mode") else ""),
                  "", f"**narrative_engine** · {a.get('voice')} · {a['total_s']} s · {a['words']} words", "",
                  a["text"] or f"(error: {a['error']})", "",
                  f"**companion** · {b.get('voice')} · {b['total_s']} s · {b['words']} words", "",
                  b["text"] or f"(error: {b['error']})"]
    for name, r in (("narrative_engine", ne), ("companion", co)):
        if r.get("fold"):
            lines += ["", f"## Fold: {name} ({r['fold']['seconds']} s)", "", r["fold"]["summary"] or "(empty)"]
    return "\n".join(lines) + "\n"


def main(argv) -> int:
    ne, co = (json.loads(Path(p).read_text()) for p in argv[1:3])
    out = Path(argv[1]).with_name(Path(argv[1]).stem + "-vs-companion.md")
    out.write_text(markdown(ne, co))
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
