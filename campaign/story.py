"""The storyteller: Dan Harmon's story circle in campaigns (STORY_CIRCLE_PLAN.md).

A circle is eight beats: You, Need, Go, Search, Find, Take, Return, Change. The main one carries the whole
playthrough, and smaller ones make episodes inside it. A beat is pressure on the world, never an outcome or a
player's choice (D-7). Code owns progress; the model only fills in words (D-5). The names and their order are
rhapsode's (`rhapsode/beats.py`, held to them by a test); its quests, verbs and store are not used here (D-6).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from campaign.models import StoryCircle, WorldState

EPISODES_MAX = 2                         # active at once
QUESTS_MAX = 8


@dataclass(frozen=True)
class Beat:
    n: int
    name: str
    job: str                             # what the beat does, for the planner and as the plan when there is none


BEATS = (
    Beat(1, "You", "Show {who}'s ordinary life and what they hold on to, with a first hint of what is wrong with it."),
    Beat(2, "Need", "Something makes what {who} lacks impossible to ignore, and staying as they are begins to cost."),
    Beat(3, "Go", "A way out of the familiar opens for {who}, and the way back starts to close."),
    Beat(4, "Search", "The unfamiliar tests {who}: old habits fail, and allies and rivals show themselves."),
    Beat(5, "Find", "What {who} wanted comes within reach, and it looks like victory."),
    Beat(6, "Take", "What {who} found has a price, and it falls on something that matters more than they knew."),
    Beat(7, "Return", "{who} is drawn back to where this began, and it no longer looks the same."),
    Beat(8, "Change", "The old trouble comes round again, and it shows how {who} is different now."),
)


def beat(n: int) -> Beat:
    return BEATS[n - 1]


def main(state: WorldState) -> Optional[StoryCircle]:
    return next((c for c in state.circles if c.kind == "main"), None)


def active(state: WorldState, kind: str = "") -> List[StoryCircle]:
    return [c for c in state.circles if c.status == "active" and (not kind or c.kind == kind)]
