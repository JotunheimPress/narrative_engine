"""Two runs of one chat script side by side (WHIMSY_CHAT_PLAN.md S-12): eval/chat/run.py's and
eval/chat/companion_side.py's results, as a Markdown page to read.

    .venv/bin/python eval/chat/compare.py eval/chat/results/NAME-ne-….json eval/chat/results/NAME-companion-….json
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

AXES = ("affection", "trust", "attraction", "tension", "emotional_intimacy", "physical_willingness")


def axes(rel: dict | None) -> str:
    return " ".join(f"{a[:4]} {rel.get(a, 0):.0f}" for a in AXES) if rel else "—"


def main(ne_path: str, co_path: str) -> str:
    ne, co = (json.loads(Path(p).read_text()) for p in (ne_path, co_path))
    out = [f"# {ne['card']} and {ne['persona']}: side by side", "",
           f"Model: {ne['model']} (narrative_engine), {co['model']} (companion).", "",
           "| | narrative_engine | companion |", "|---|---|---|"]
    for label, f in (("errors", lambda r: sum(1 for t in r["turns"] if t["error"])),
                     ("turns tidied by the guard", lambda r: sum(t["tidied"] for t in r["turns"])),
                     ("median first token", lambda r: f"{statistics.median(t['first_token_s'] for t in r['turns']):.1f} s"),
                     ("median turn", lambda r: f"{statistics.median(t['total_s'] for t in r['turns']):.1f} s"),
                     ("median reply, words", lambda r: statistics.median(len(t["reply"].split()) for t in r["turns"])),
                     ("milestones", lambda r: ", ".join(m.get("id", str(m)) if isinstance(m, dict) else str(m)
                                                        for t in r["turns"] for m in t["milestones"]) or "—"),
                     ("moments kept", lambda r: len(r["moments"])),
                     ("relationship at the end", lambda r: axes(r["relationship"])),
                     ("stage at the end", lambda r: (r["turns"][-1]["relationship"] or {}).get("stage", "—"))):
        out.append(f"| {label} | {f(ne)} | {f(co)} |")
    out += ["", "## Per turn", "", "| # | NE stage, axes, mood | companion stage, axes, mood |", "|---|---|---|"]
    for a, b in zip(ne["turns"], co["turns"]):
        ra, rb = a["relationship"] or {}, b["relationship"] or {}
        out.append(f"| {a['n']} | {ra.get('stage', '—')}; {axes(ra)}; {a['mood']} | "
                   f"{rb.get('stage', '—')}; {axes(rb)}; {b['mood']} |")
    for a, b in zip(ne["turns"], co["turns"]):
        out += ["", f"## Turn {a['n']}", "", f"> {a['input']}", "", "**narrative_engine**"
                f" ({a['total_s']} s, first token {a['first_token_s']} s)", "", a["reply"] or f"_error: {a['error']}_",
                "", f"**companion** ({b['total_s']} s, first token {b['first_token_s']} s)", "",
                b["reply"] or f"_error: {b['error']}_"]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    page = main(sys.argv[1], sys.argv[2])
    path = Path(sys.argv[1]).with_name(Path(sys.argv[1]).stem.replace("-ne-", "-compare-") + ".md")
    path.write_text(page)
    print(path)
