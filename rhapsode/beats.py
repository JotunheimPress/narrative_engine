"""THE BEAT TABLE — the spine of the narrative engine.

Dan Harmon's story circle: eight beats, fixed order, never skipped. Each position
has a functional job and a verb budget, and the verb budget is what carries the
story shape — a beat that may only `talk` reads as a different kind of scene than
one that may `kill`.

**Whose arc is this?** The questgiver's, emotionally — the want/need gap is theirs
and they are the one who changes. But the PLAYER is the agent: the player crosses
the threshold, struggles, and returns. Writing the jobs the other way round (the
plain reading of Harmon, where the protagonist moves) produced skeletons in which
a questgiver who "cannot leave Ashford" walks out of Ashford at beat 3 — the
structure was demanding the impossible thing, and no prompt wording could stop it.

This table lives in code, not in a prompt. The LLM never chooses which verbs are
legal at a beat; it fills content into slots this table has already decided exist.

See RHAPSODE_NARRATIVE_ENGINE.md §4.
"""

from dataclasses import dataclass
from enum import Enum


class Verb(str, Enum):
    """The committed verb set.

    DECIDED (§15 open question 1): `travel` is a fifth first-class verb rather
    than `talk` at a distance. A consuming client has to be told plainly that an
    objective requires crossing to a location; encoding that as a `talk` lies to
    it about what the objective actually is.
    """

    KILL = "kill"
    FETCH = "fetch"
    TALK = "talk"
    ESCORT = "escort"
    TRAVEL = "travel"


@dataclass(frozen=True)
class Beat:
    """One story-circle position."""

    index: int              # 1..8, the canonical beat number
    name: str               # "You", "Need", ...
    job: str                # functional job, injected into the Stage B prompt
    verbs: tuple[Verb, ...]  # the ONLY verbs a quest at this beat may use
    min_quests: int         # sibling quests generated for this beat
    max_quests: int
    min_completions: int    # how many siblings must be completed to advance
    max_objectives: int     # objectives ONE quest at this beat may carry
    # Relationship movement on completing a quest at this beat, as
    # (`rel.<axis>`, delta). Progression is the engine's, not the model's — the
    # same reason the verb budget lives here — so the emotional shape of the arc
    # is a table too: tension climbs to beat 6 and releases over 7 and 8.
    deltas: tuple[tuple[str, float], ...]

    @property
    def is_fan_out(self) -> bool:
        return self.max_quests > 1

    @property
    def verb_values(self) -> tuple[str, ...]:
        """Plain strings — for prompts and for GBNF literal enums."""
        return tuple(v.value for v in self.verbs)


ARC_LENGTH = 8

BEATS: tuple[Beat, ...] = (
    Beat(
        index=1,
        name="You",
        job="Establish the questgiver's normal, and let the player see it. Low "
            "stakes: who this person is, and how their days actually run.",
        verbs=(Verb.TALK, Verb.FETCH),
        min_quests=1, max_quests=1, min_completions=1, max_objectives=1, deltas=(("trust", 2.0),),
    ),
    Beat(
        index=2,
        name="Need",
        job="The ask. The questgiver names what is missing and asks the player for "
            "it — the WANT — without yet admitting the NEED.",
        verbs=(Verb.TALK,),
        min_quests=1, max_quests=1, min_completions=1, max_objectives=1, deltas=(("trust", 3.0), ("tension", 4.0)),
    ),
    Beat(
        index=3,
        name="Go",
        job="The player crosses the threshold on the questgiver's behalf, into "
            "somewhere the questgiver cannot or will not follow.",
        verbs=(Verb.TRAVEL, Verb.ESCORT),
        min_quests=1, max_quests=1, min_completions=1, max_objectives=1, deltas=(("tension", 5.0),),
    ),
    Beat(
        index=4,
        name="Search",
        job="The long middle. The player adapts and struggles, and the questgiver's "
            "assumptions about how this would go are tested and found wanting.",
        verbs=(Verb.KILL, Verb.FETCH, Verb.TALK),
        min_quests=2, max_quests=4, min_completions=2, max_objectives=2, deltas=(("trust", 2.0), ("tension", 3.0)),
    ),
    Beat(
        index=5,
        name="Find",
        job="The player gets the thing wanted and brings it within the questgiver's "
            "reach. It should arrive looking like victory.",
        verbs=(Verb.KILL, Verb.FETCH),
        min_quests=1, max_quests=1, min_completions=1, max_objectives=2, deltas=(("affection", 4.0),),
    ),
    Beat(
        index=6,
        name="Take",
        job="The price is paid. The cost lands on something the questgiver values "
            "more than they had realised.",
        verbs=(Verb.KILL, Verb.ESCORT),
        min_quests=1, max_quests=1, min_completions=1, max_objectives=2, deltas=(("tension", 8.0), ("trust", 4.0)),
    ),
    Beat(
        index=7,
        name="Return",
        job="The player comes back changed, and the familiar place reads differently "
            "to the questgiver now.",
        verbs=(Verb.ESCORT, Verb.TRAVEL),
        min_quests=1, max_quests=1, min_completions=1, max_objectives=1, deltas=(("affection", 5.0), ("tension", -6.0)),
    ),
    Beat(
        index=8,
        name="Change",
        job="The new normal. The questgiver resolves the gap between what they "
            "wanted and what they actually needed.",
        verbs=(Verb.TALK, Verb.FETCH),
        min_quests=1, max_quests=1, min_completions=1, max_objectives=1, deltas=(("trust", 6.0), ("tension", -10.0)),
    ),
)

_BY_INDEX = {b.index: b for b in BEATS}


def beat(index: int) -> Beat:
    """The beat at `index` (1-based). Raises on anything outside the arc."""
    try:
        return _BY_INDEX[index]
    except KeyError:
        raise ValueError(
            f"beat index {index} is outside the arc (expected 1..{ARC_LENGTH})"
        ) from None


def allowed_verbs(index: int) -> tuple[Verb, ...]:
    return beat(index).verbs


def is_verb_allowed(index: int, verb: str) -> bool:
    """The hard rule from §4 — enforced here and by grammar, never by prompt."""
    return verb in beat(index).verb_values


def beat_names() -> tuple[str, ...]:
    return tuple(b.name for b in BEATS)


def _validate_table() -> None:
    """The table is load-bearing; a typo in it corrupts every arc silently."""
    assert len(BEATS) == ARC_LENGTH, f"expected {ARC_LENGTH} beats, got {len(BEATS)}"
    assert [b.index for b in BEATS] == list(range(1, ARC_LENGTH + 1)), \
        "beat indices must be 1..8 in order"
    assert len({b.name for b in BEATS}) == ARC_LENGTH, "beat names must be unique"
    for b in BEATS:
        assert b.verbs, f"beat {b.index} ({b.name}) has no allowed verbs"
        assert len(set(b.verbs)) == len(b.verbs), f"beat {b.index} repeats a verb"
        assert 1 <= b.min_quests <= b.max_quests, f"beat {b.index} has a bad quest range"
        assert 1 <= b.min_completions <= b.min_quests, \
            f"beat {b.index} needs more completions than it is guaranteed quests"
        assert b.max_objectives >= 1, f"beat {b.index} allows no objectives"
        assert b.deltas, f"beat {b.index} moves nothing"
        for axis, _ in b.deltas:
            assert axis in ("affection", "trust", "attraction", "tension"), \
                f"beat {b.index} moves unknown axis {axis!r}"


_validate_table()
