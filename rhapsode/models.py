"""Pydantic data contracts for the narrative engine.

Everything crossing a boundary — into the LLM, out to the SPA, onto disk — is
one of these. JSON Schema for the grammar builder is derived from here rather
than hand-written, so the two can never drift.

See RHAPSODE_NARRATIVE_ENGINE.md §5.
"""

import uuid
from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .beats import ARC_LENGTH, Verb, beat


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> str:
    return datetime.now().isoformat()


# ---------------------------------------------------------------------------
# World catalog — the caller's inventory of legal IDs.
#
# The engine never invents an entity. Every objective it emits references an ID
# that came in on a catalog. In this repo the catalog is built from a Scenario
# by rhapsode.adapters, but the contract stays engine-agnostic so a game client
# can post its own.
# ---------------------------------------------------------------------------
class CatalogLocation(BaseModel):
    id: str                              # "loc.grey_fen"
    name: str
    tags: List[str] = []                 # "wilderness", "town", "safe", "dangerous"


class CatalogNPC(BaseModel):
    id: str                              # "npc.mira_solvig"
    name: str
    location: str = ""                   # location id
    faction: str = ""                    # faction id
    role: str = ""


class CatalogItem(BaseModel):
    id: str                              # "item.rusted_seal"
    name: str
    tags: List[str] = []                 # "quest" marks an item as fair game for objectives


class CatalogCreature(BaseModel):
    id: str                              # "cre.fen_lurker"
    name: str
    location: str = ""
    faction: str = ""                    # who is harmed by killing it — see validator
    tier: int = 1                        # rough difficulty, used by fallback templates


class CatalogFaction(BaseModel):
    id: str                              # "fac.wardens"
    name: str
    relations: Dict[str, str] = {}       # faction id -> "hostile" | "allied" | "neutral"


class WorldCatalog(BaseModel):
    catalog_id: str = Field(default_factory=_uid)
    locations: List[CatalogLocation] = []
    npcs: List[CatalogNPC] = []
    items: List[CatalogItem] = []
    creatures: List[CatalogCreature] = []
    factions: List[CatalogFaction] = []

    def ids(self) -> set[str]:
        """Every legal target/location ID in this catalog."""
        return {e.id for e in (
            *self.locations, *self.npcs, *self.items, *self.creatures, *self.factions
        )}

    def location_ids(self) -> set[str]:
        return {loc.id for loc in self.locations}

    def name_of(self, entity_id: str) -> str:
        """Display name for an ID, or the ID itself if unknown."""
        for group in (self.locations, self.npcs, self.items, self.creatures, self.factions):
            for entity in group:
                if entity.id == entity_id:
                    return entity.name
        return entity_id

    @model_validator(mode="after")
    def _ids_unique(self) -> "WorldCatalog":
        seen: set[str] = set()
        for group in (self.locations, self.npcs, self.items, self.creatures, self.factions):
            for entity in group:
                if entity.id in seen:
                    raise ValueError(f"duplicate catalog id: {entity.id}")
                seen.add(entity.id)
        return self


# ---------------------------------------------------------------------------
# NPC dossier — the questgiver's characterization.
#
# The gap between `want` and `need` is the engine of the whole arc. A dossier
# without that gap produces a flat eight beats, so it is rejected here rather
# than generated badly later.
# ---------------------------------------------------------------------------
class Dossier(BaseModel):
    npc_id: str                          # catalog NPC id
    name: str
    want: str                            # what they think will fix it
    need: str                            # what actually would
    wound: str = ""                      # why they can't see the need
    voice: str = ""                      # how they talk — the highest-leverage field
    voice_sample: str = ""               # one line of them speaking, if available
    faction: str = ""
    resources: List[str] = []
    constraints: List[str] = []          # "cannot leave Ashford", "will not harm Wardens"
    character_id: Optional[str] = None   # back-link to the app's Character.id

    @field_validator("want", "need")
    @classmethod
    def _not_blank(cls, v: str, info) -> str:
        if not v.strip():
            raise ValueError(f"dossier `{info.field_name}` is required and drives the arc")
        return v.strip()

    @model_validator(mode="after")
    def _want_differs_from_need(self) -> "Dossier":
        if self.want.strip().lower() == self.need.strip().lower():
            raise ValueError(
                "dossier `want` and `need` are identical — the arc has no engine. "
                "`want` is what the character pursues; `need` is what would actually heal them."
            )
        return self


# ---------------------------------------------------------------------------
# Arc pieces
# ---------------------------------------------------------------------------
class SkeletonBeat(BaseModel):
    """One line of Stage A output: intent only, no mechanics."""
    beat: int
    name: str
    intent: str

    @field_validator("beat")
    @classmethod
    def _in_arc(cls, v: int) -> int:
        beat(v)  # raises if outside 1..8
        return v


class Objective(BaseModel):
    """A single machine-readable task. This is what a game client executes."""
    verb: Verb
    target: str                          # catalog id
    count: int = Field(default=1, ge=1, le=99)
    location: str                        # catalog location id


class Reward(BaseModel):
    type: str = "item"                   # item | gold | xp
    id: str = ""                         # catalog item id when type == "item"
    count: int = Field(default=1, ge=1)


REL_PREFIX = "rel."

# Axes on models.schema.Relationship that a `rel.*` world delta may drive.
REL_AXES = ("affection", "trust", "attraction", "tension",
            "emotional_intimacy", "physical_willingness")


class WorldDelta(BaseModel):
    """A state change the quest causes.

    Key convention (the bridge to the existing relationship engine): a key of
    the form `rel.<axis>` — `rel.trust`, `rel.affection`, `rel.attraction`,
    `rel.tension` — is applied to the session Relationship between the player
    persona and this arc's questgiver. Any other key is opaque and is stored on
    the arc as a plain flag for the consumer to interpret.
    """
    key: str
    op: str = "add"                      # add | set
    value: float = 0.0

    @property
    def is_relationship(self) -> bool:
        return self.key.startswith(REL_PREFIX)

    @property
    def axis(self) -> str:
        """The relationship axis name, for a `rel.*` key."""
        return self.key[len(REL_PREFIX):] if self.is_relationship else ""

    @field_validator("op")
    @classmethod
    def _known_op(cls, v: str) -> str:
        if v not in ("add", "set"):
            raise ValueError(f"unknown delta op {v!r} (expected 'add' or 'set')")
        return v


class Quest(BaseModel):
    """A fully expanded beat — the output that matters."""
    quest_id: str = Field(default_factory=_uid)
    arc_id: str = ""
    beat: int
    title: str
    hook: str                            # questgiver's dialogue offering it, in voice
    objectives: List[Objective] = []
    completion: str = ""                 # dialogue on turn-in
    failure: str = ""                    # dialogue on failure or abandonment
    rewards: List[Reward] = []
    world_deltas: List[WorldDelta] = []
    min_completions: int = 1             # only meaningful on beat-4 sibling groups
    prompt_version: str = ""             # which template produced this
    generated_by: str = "llm"            # llm | template  (template = §9.3 fallback)

    @model_validator(mode="after")
    def _verbs_legal_for_beat(self) -> "Quest":
        """The §4 hard rule, restated in the type system.

        Grammar sampling should make this unreachable; it is here so that a
        hand-written template or a hand-edited JSON file cannot break the arc
        shape either.
        """
        b = beat(self.beat)
        if len(self.objectives) > b.max_objectives:
            raise ValueError(
                f"beat {self.beat} ({b.name}) allows at most {b.max_objectives} "
                f"objective(s), got {len(self.objectives)}"
            )
        allowed = b.verb_values
        for i, obj in enumerate(self.objectives):
            if obj.verb.value not in allowed:
                raise ValueError(
                    f"objectives[{i}].verb {obj.verb.value!r} is not permitted at "
                    f"beat {self.beat} ({b.name}); allowed: {list(allowed)}"
                )
        return self


class QuestOutcome(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    ABANDONED = "abandoned"


class LedgerEntry(BaseModel):
    """Compacted record of what actually happened. Feeds continuity into Stage B."""
    beat: int
    quest_id: str = ""
    outcome: QuestOutcome
    summary: str = ""
    recorded_at: str = Field(default_factory=_now)


class ArcStatus(str, Enum):
    ACTIVE = "active"
    COMPLETE = "complete"
    TERMINATED = "terminated"            # questgiver died — ledger persists as world facts


class Arc(BaseModel):
    """One questgiver's complete eight-beat story. The top-level persistent object."""
    arc_id: str = Field(default_factory=_uid)
    npc_id: str                          # catalog NPC id
    character_id: Optional[str] = None   # the app Character marked is_quest_giver
    session_id: Optional[str] = None     # the StorySession this arc runs inside
    catalog_id: str = ""
    seed: int = 0                        # Stage B uses seed + beat_index (§9.2)
    status: ArcStatus = ArcStatus.ACTIVE
    current_beat: int = 1
    skeleton: List[SkeletonBeat] = []
    # beat index (as str, so it survives a JSON round-trip) -> sibling quests.
    # Always a list, even for the seven single-quest beats — uniform shape beats
    # branching on beat 4 at every call site.
    quests: Dict[str, List[Quest]] = {}
    ledger: List[LedgerEntry] = []
    flags: Dict[str, float] = {}         # non-`rel.*` world deltas, accumulated
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    def quests_at(self, index: int) -> List[Quest]:
        return self.quests.get(str(index), [])

    def is_beat_expanded(self, index: int) -> bool:
        return bool(self.quests_at(index))

    def completions_at(self, index: int) -> int:
        return sum(
            1 for e in self.ledger
            if e.beat == index and e.outcome == QuestOutcome.COMPLETED
        )

    def can_advance(self, index: int) -> bool:
        """True once this beat has been resolved enough to move on.

        A failed or abandoned quest still resolves a beat — the arc advances and
        the ledger carries the loss forward (§10). Only beat 4 needs more than
        one resolution, and only `min_completions` successes among them.
        """
        resolved = sum(1 for e in self.ledger if e.beat == index)
        b = beat(index)
        if b.is_fan_out:
            return self.completions_at(index) >= b.min_completions or resolved >= len(
                self.quests_at(index)
            )
        return resolved >= 1

    @field_validator("current_beat")
    @classmethod
    def _in_arc(cls, v: int) -> int:
        if not 1 <= v <= ARC_LENGTH:
            raise ValueError(f"current_beat {v} outside arc (1..{ARC_LENGTH})")
        return v

    @model_validator(mode="after")
    def _skeleton_shape(self) -> "Arc":
        if self.skeleton and len(self.skeleton) != ARC_LENGTH:
            raise ValueError(
                f"skeleton must hold all {ARC_LENGTH} beats or be empty, "
                f"got {len(self.skeleton)}"
            )
        return self
