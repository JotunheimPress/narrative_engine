"""Campaign models: ported from Whimsy (CAMPAIGN_PORT_PLAN.md), in jp-parent's terms.

- **Template**: a reusable character. npc_maker will own it (jp-parent #9, #22); the RPG fields
  Whimsy kept in a card's `extensions.whimsy` are plain fields here. Cards convert at import.
- **PlayerCharacter**: who the human plays (Whimsy's persona).
- **World**: rules, narrator guidance and lore shared by campaigns. Canon: a campaign reads it
  and never writes it. One may be a setting, which other worlds, its eras, build on (campaign/layers.py).
- **Scenario**: where a campaign in a world starts.
- **Campaign**: one playthrough of a world (jp-parent #12's session).
- **CastMember**: someone in a campaign's cast (#12's instance). `template_id` is empty for an
  ephemeral (narrative_engine#2).
- **WorldState**: a campaign's mutable state at one revision. **Event**: one immutable thing that
  happened.

Everything carries `project_id` (jp-parent #11).
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from campaign import calendar


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> str:
    return datetime.now().isoformat()


def _words(v: Any, cap: int) -> str:
    return " ".join(str(v or "").split())[:cap]


_ID = re.compile(r"[^a-z0-9_-]+")


def clean_id(v: Any) -> str:
    """A safe id from free text: lowercase, [a-z0-9_-], at most 64 characters."""
    return _ID.sub("_", str(v or "").strip().lower()).strip("_")[:64]


def _id_list(v: Any, most: int) -> List[str]:
    out: List[str] = []
    for x in v if isinstance(v, list) else []:
        i = clean_id(x)
        if i and i not in out:
            out.append(i)
    return out[:most]


def _lines(v: Any, cap: int, most: int) -> List[str]:
    items = v if isinstance(v, list) else str(v or "").splitlines()
    out: List[str] = []
    for x in items:
        t = _words(x, cap)
        if t and t not in out:
            out.append(t)
    return out[:most]


DEFAULT_PROJECT = "local"

# ---------------------------------------------------------------------------
# Lore (the fact id is the entry id: narrative_engine#4)
# ---------------------------------------------------------------------------
LORE_VISIBILITY = ("public", "family", "restricted", "narrator", "undiscovered")


class LoreEntry(BaseModel):
    """A world-info entry: injected when a key matches the recent story (or always, `constant`).

    `visibility` is only the default; who knows it is decided by knowledge records
    (campaign/knowledge.py)."""
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    keys: List[str] = []
    secondary_keys: List[str] = []
    selective: bool = False              # needs a secondary key too
    constant: bool = False               # always injected
    content: str = ""
    enabled: bool = True
    case_sensitive: bool = False
    insertion_order: int = 100
    priority: int = 10
    position: str = "before_char"
    comment: str = ""
    tags: List[str] = []
    visibility: str = "public"
    access: List[str] = []               # template ids that know it from the start
    extensions: Dict[str, Any] = {}      # an imported entry's unmapped keys, kept for export

    @field_validator("visibility", mode="before")
    @classmethod
    def _known_visibility(cls, v: Any) -> str:
        # An unknown label must not widen access: it reads as narrator-only.
        v = str(v or "public").strip().lower()
        return v if v in LORE_VISIBILITY else "narrator"


# ---------------------------------------------------------------------------
# Characters
# ---------------------------------------------------------------------------
AGENCY_DEFAULTS = {"can_initiate_scenes": True, "can_disagree_with_player": True, "omniscient": False}


class Agency(BaseModel):
    can_initiate_scenes: bool = True
    can_disagree_with_player: bool = True
    omniscient: bool = False


class SeedRelationship(BaseModel):
    """How a template stands toward another character when a campaign starts, as authored.
    `type` is what the template is to them ("mother"). `has_met` None: they know each other
    unless the type is "stranger" (campaign/cast.py seed_met)."""
    character_id: str
    type: str = ""
    initial_attitude: str = ""
    has_met: Optional[bool] = None

    @field_validator("character_id", mode="before")
    @classmethod
    def _cid(cls, v: Any) -> str:
        return clean_id(v)

    @field_validator("type", mode="before")
    @classmethod
    def _type(cls, v: Any) -> str:
        return _words(v, 60)

    @field_validator("initial_attitude", mode="before")
    @classmethod
    def _attitude(cls, v: Any) -> str:
        return _words(v, 200)


PEOPLE_MAX = 20


class Person(BaseModel):
    """Someone a template (or a scenario) knows who has no template of their own: a campaign
    makes them associates (Whimsy's People, #28). `relation` is what they are to the owner."""
    name: str
    relation: str = ""
    about: str = ""

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        return _words(v, 60)

    @field_validator("relation", mode="before")
    @classmethod
    def _relation(cls, v: Any) -> str:
        return _words(v, 100)

    @field_validator("about", mode="before")
    @classmethod
    def _about(cls, v: Any) -> str:
        return _words(v, 300)


def _people(v: Any) -> list:
    out = []
    for p in v if isinstance(v, list) else []:
        name = p.get("name") if isinstance(p, dict) else getattr(p, "name", "")
        if _words(name, 60):
            out.append(p)
    return out[:PEOPLE_MAX]


class Template(BaseModel):
    """A reusable character (an NPC). Tier and presence are never template fields: they belong
    to a campaign's cast (narrative_engine#2)."""
    schema_version: int = 1
    id: str = Field(default_factory=_uid)
    project_id: str = DEFAULT_PROJECT
    seed_id: str = ""                    # the id it had in an imported seed pack
    name: str = "New character"
    pronouns: str = ""
    description: str = ""
    personality: str = ""
    speech_style: str = ""
    example_dialogue: str = ""
    goals: List[str] = []
    secret_ids: List[str] = []           # lore ids only they (and the narrator) know at the start
    groups: List[str] = []               # "family" makes family-visibility lore theirs
    aliases: List[str] = []
    role: str = ""                       # free text: major_npc, minor_npc, …
    agency: Agency = Field(default_factory=Agency)
    relationships: List[SeedRelationship] = []
    people: List[Person] = []            # people they know who have no template
    lore: List[LoreEntry] = []           # the character's own lore (a card's character_book)
    first_line: str = ""                 # a card's first_mes
    image: Optional[str] = None
    extra: Dict[str, Any] = {}           # imported keys this engine doesn't use, kept for export
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    @field_validator("speech_style", mode="before")
    @classmethod
    def _speech(cls, v: Any) -> str:
        return _words(v, 600)

    @field_validator("goals", mode="before")
    @classmethod
    def _goals(cls, v: Any) -> List[str]:
        return _lines(v, 200, 12)

    @field_validator("aliases", mode="before")
    @classmethod
    def _aliases(cls, v: Any) -> List[str]:
        return _lines(v, 80, 12)

    @field_validator("secret_ids", mode="before")
    @classmethod
    def _secrets(cls, v: Any) -> List[str]:
        return _id_list(v, 20)

    @field_validator("groups", mode="before")
    @classmethod
    def _groups(cls, v: Any) -> List[str]:
        return _id_list(v, 12)

    @field_validator("role", mode="before")
    @classmethod
    def _role(cls, v: Any) -> str:
        return _words(v, 40)

    @field_validator("seed_id", mode="before")
    @classmethod
    def _seed(cls, v: Any) -> str:
        return clean_id(v)

    _people = field_validator("people", mode="before")(classmethod(lambda cls, v: _people(v)))

    @field_validator("relationships", mode="before")
    @classmethod
    def _rels(cls, v: Any) -> list:
        return [r for r in (v if isinstance(v, list) else [])
                if isinstance(r, (dict, SeedRelationship))
                and clean_id(r.get("character_id") if isinstance(r, dict) else r.character_id)][:20]


class PlayerSecret(BaseModel):
    """Something true about the player character that the story keeps hidden. Only the
    narrator's prompt carries it, as a hint never to reveal."""
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    text: str = ""


class PlayerControl(BaseModel):
    """What the AI may write for the player character. All off (the default): its actions,
    words and thoughts are the player's alone."""
    actions: bool = False
    dialogue: bool = False
    thoughts: bool = False


class PlayerCharacter(BaseModel):
    """Who the human plays. The same character in every campaign: campaigns never copy it."""
    schema_version: int = 1
    id: str = Field(default_factory=_uid)
    project_id: str = DEFAULT_PROJECT
    seed_id: str = ""
    template_id: str = ""                # the template they were made from: where they play, it isn't in the cast too
    name: str = "Player"
    title: str = ""
    pronouns: str = ""
    description: str = ""
    background: str = ""
    appearance: str = ""
    writing_style: str = ""
    age: str = ""                        # free text: "17, or 18 by spring" is valid
    origin: str = ""
    family: str = ""
    personality: str = ""
    abilities: str = ""
    limitations: str = ""
    secrets: List[PlayerSecret] = []
    control: PlayerControl = Field(default_factory=PlayerControl)
    guard: bool = True                   # new chats guard the player's choices (campaigns: CampaignOptions.guard)
    groups: List[str] = []
    image: Optional[str] = None
    extra: Dict[str, Any] = {}
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    @field_validator("groups", mode="before")
    @classmethod
    def _groups(cls, v: Any) -> List[str]:
        return _id_list(v, 12)

    @field_validator("seed_id", mode="before")
    @classmethod
    def _seed(cls, v: Any) -> str:
        return clean_id(v)


# ---------------------------------------------------------------------------
# Worlds and scenarios
# ---------------------------------------------------------------------------
RELATIONSHIP_MODES = ("qualitative", "numeric")
WORLD_KINDS = ("world", "setting")
LEAVES_OUT_MAX = 200
TIMELINE_MAX = 200


class TimelineEvent(BaseModel):
    """Something that happens in an era on its day, unless the story changes it (campaign/timeline.py)."""
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = ""
    on: str                              # its day (ISO)
    until: str = ""                      # its last day, when it takes more than one
    what: str = ""
    access: List[str] = []               # template ids who know of it before it happens
    after: str = "public"                # who knows it once it has: LORE_VISIBILITY
    depends_on: List[str] = []           # events that must go as written for this one to
    enabled: bool = True

    _days = field_validator("on", "until", mode="before")(classmethod(lambda cls, v: calendar.iso(v)))

    @field_validator("what", mode="before")
    @classmethod
    def _what(cls, v: Any) -> str:
        return _words(v, 600)

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, v: Any) -> str:
        return _words(v, 120)

    @field_validator("after", mode="before")
    @classmethod
    def _known_after(cls, v: Any) -> str:
        v = str(v or "public").strip().lower()
        return v if v in LORE_VISIBILITY else "narrator"      # an unknown label must not widen access

    @model_validator(mode="after")
    def _in_order(self):
        if not self.on:
            raise ValueError("an event needs its day")
        if self.until and self.until < self.on:
            raise ValueError("an event can't end before it begins")
        return self


EVENT_MARKS = ("happened", "changed", "prevented")


class EventMark(BaseModel):
    """What became of a timeline event in one campaign."""
    status: Literal["happened", "changed", "prevented"]
    note: str = ""                       # how it goes now, or why it didn't
    on: str = ""                         # the campaign's day when the story settled it, or the event's own
    seq: int = 0                         # the turn that did
    by: Literal["date", "story", "player"] = "date"

    @field_validator("note", mode="before")
    @classmethod
    def _short(cls, v: Any) -> str:
        return _words(v, 200)


class EventMarkRequest(BaseModel):
    """`PUT …/timeline/{event_id}`: what became of it. An empty `status` takes the mark away."""
    status: Literal["", "happened", "changed", "prevented"] = ""
    note: str = ""
    revision: Optional[int] = None


STYLE_MAX = 1200


def _style(v: Any) -> str:
    """One paragraph, so it can't start a rule or a heading of its own in the prompt."""
    return " ".join(str(v or "").split())[:STYLE_MAX].rstrip()


class World(BaseModel):
    """Where campaigns are played: rules, narrator guidance, lore and a cast. `kind: "setting"` is one that holds
    in every era and isn't played in; a world that `builds_on` it is one of its eras (WORLD_ERAS_PLAN.md D-4)."""
    schema_version: int = 1
    id: str = Field(default_factory=_uid)
    project_id: str = DEFAULT_PROJECT
    seed_id: str = ""
    kind: str = "world"
    builds_on: str = ""                  # the setting this world is an era of (a world id), or ""
    name: str = "New world"
    description: str = ""
    starts: str = ""                     # its first and last day (ISO), or "": a world without dates (D-8)
    ends: str = ""
    timeline: List[TimelineEvent] = Field(default=[], max_length=TIMELINE_MAX)   # an era's own; none in a setting
    rules: str = ""                      # how the world works (magic, limits, tone)
    narrator_guidance: str = ""          # how to narrate it
    writing_style: str = ""              # how the sentences read; a rule to the writers, not data (layers.style)
    writing_style_off: bool = False      # not used: it came in a file, and nobody here has read and accepted it
    lore: List[LoreEntry] = []
    cast: List[str] = []                 # template ids of the world's characters
    relationship_mode: str = "qualitative"
    extra: Dict[str, Any] = {}
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    @field_validator("relationship_mode", mode="before")
    @classmethod
    def _known_mode(cls, v: Any) -> str:
        v = str(v or "qualitative").strip().lower()
        return v if v in RELATIONSHIP_MODES else "qualitative"

    _style = field_validator("writing_style", mode="before")(classmethod(lambda cls, v: _style(v)))
    _days = field_validator("starts", "ends", mode="before")(classmethod(lambda cls, v: calendar.iso(v)))

    @field_validator("kind", mode="before")
    @classmethod
    def _known_kind(cls, v: Any) -> str:
        v = str(v or "world").strip().lower()
        return v if v in WORLD_KINDS else "world"


class HubSuggestion(BaseModel):
    """Something that goes well with an item: its `id` is a hub id, or a world's or template's of this project."""
    kind: Literal["setting", "era", "character", "style", "pack"]
    id: str
    name: str = ""
    why: str = ""


class HubItemRequest(BaseModel):
    """What its author says about an item for a content hub (campaign/hub_out.py)."""
    by: str                              # a name they chose, never taken from an account
    basis: Literal["original", "fan work", "licensed"]
    rating: Literal["everyone", "teen", "mature"]
    licence: str = ""                    # in words, if they name one
    about: str = ""
    notes: str = ""                      # what changed in this version
    suggests: List[HubSuggestion] = Field(default=[], max_length=20)


class HubMark(BaseModel):
    """Whose items these are, for an app that keeps several people's in one project (content hub D-18): stamped on
    what is added as `extra[key]`, and only items with it count as already there."""
    key: Literal["mythwarden"]
    value: Dict[str, str] = Field(max_length=5)      # its "owner" is who; the rest goes along

    @field_validator("value")
    @classmethod
    def _whose(cls, v: Dict[str, str]) -> Dict[str, str]:
        if not v.get("owner"):
            raise ValueError("a mark needs its owner")
        return v


class HubPick(BaseModel):
    """An item of a hub. Without a version the newest, without a source the first that has it."""
    id: str
    version: Optional[int] = None
    source: Optional[str] = None


class HubSettingPick(BaseModel):
    """`suggested`: the one the era names, or the hub's setting `id`. `mine`: the project's own `world_id`."""
    use: Literal["suggested", "mine", "none"] = "suggested"
    id: str = ""
    version: Optional[int] = None
    source: Optional[str] = None
    world_id: str = ""


class HubCharacterPick(HubPick):
    """`name_taken`: what to do when the project has them, or someone of that name, already. `into`: worlds of the
    project whose cast they join, or "era" for the one being added."""
    name_taken: Literal["keep", "beside", "replace"] = "keep"
    into: List[str] = Field(default=[], max_length=50)


class HubUpdateRequest(BaseModel):
    """Which copy to bring up to its hub's newest version: `id` is the project's own."""
    kind: Literal["setting", "era", "character"]
    id: str
    mark: Optional[HubMark] = None


class HubAddRequest(BaseModel):
    """What to add from a content hub (campaign/hub_in.py): every part is optional, one is needed."""
    era: Optional[HubPick] = None
    setting: Optional[HubSettingPick] = None
    characters: List[HubCharacterPick] = Field(default=[], max_length=200)
    mark: Optional[HubMark] = None
    dry_run: bool = False


OPENING_KINDS = ("narrator", "char", "note_user", "note_ai")


class OpeningLine(BaseModel):
    """One line of a scenario's opening scene.

    narrator   a narration
    char       a character speaks (written as narration with its tag)
    note_user  a note only the player sees
    note_ai    setup only the narrator sees
    """
    kind: str = "narrator"
    text: str = ""

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, v: str) -> str:
        if v not in OPENING_KINDS:
            raise ValueError(f"must be one of {', '.join(OPENING_KINDS)}")
        return v


class PackOffer(BaseModel):
    """A scenario made into an adventure pack (ADVENTURE_PACKS_PLAN.md D-1, D-2): what its exports are called and
    whether its player character goes with them. Each export is built from the scenario as it is then;
    `pack_id` stays, so an importer can tell a later export of the same pack."""
    pack_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str = ""
    about: str = ""
    persona: bool = False
    persona_secrets: bool = False
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)


class PackRequest(BaseModel):
    """`PUT …/scenarios/{id}/pack`: make the scenario a pack, or change it."""
    name: str = ""
    about: str = ""
    persona: bool = False
    persona_secrets: bool = False


class ScenarioStory(BaseModel):
    """What a story is about, for the storyteller (STORY_CIRCLE_PLAN.md). `need` is the author's alone: what
    the player's character would find at the end, which a player finds out by playing."""
    want: str = ""
    need: str = ""
    question: str = ""

    @field_validator("want", "need", "question", mode="before")
    @classmethod
    def _short(cls, v: Any) -> str:
        return _words(v, 300)


class Scenario(BaseModel):
    """Where a campaign in a world starts: date, place, who is there, the opening scene."""
    schema_version: int = 1
    id: str = Field(default_factory=_uid)
    project_id: str = DEFAULT_PROJECT
    world_id: str = ""
    seed_id: str = ""
    name: str = "New scenario"
    description: str = ""
    premise: str = ""
    player_id: str = ""                  # the suggested player character
    start_date: str = ""                 # in-world date, free text
    starts_on: str = ""                  # its day (ISO), in a world with dates; "" is the day the world starts
    timeline: List[TimelineEvent] = Field(default=[], max_length=TIMELINE_MAX)   # this story's, beside the world's
    start_location: str = ""
    cast: List[str] = []                 # template ids present at the start
    # Template ids of everyone in this storyline: the cast at the start and anyone else who belongs to it,
    # added to a campaign's cast as absent side characters (Whimsy #91). Always holds `cast`, so a
    # scenario stored before it existed reads with members = cast.
    members: List[str] = []
    people: List[Person] = []            # people in this story without a template
    lore: List[LoreEntry] = []           # lore of this story only, beside the world's
    rules: str = ""                      # this story's own, after the world's
    narrator_guidance: str = ""
    writing_style: str = ""              # as a world's; the story's own comes before its world's
    writing_style_off: bool = False
    leaves_out: List[str] = []           # what of its world this story does without: ids of cast, lore and events (D-7)
    opening: List[OpeningLine] = []
    initial_state: Dict[str, Any] = {}   # WorldState fields to start from (checked at campaign start)
    scene_beats: List[Dict[str, Any]] = []   # its own scene buttons (scene_limits.clean_beats; Whimsy #58)
    story: ScenarioStory = Field(default_factory=ScenarioStory)
    pack: Optional[PackOffer] = None     # made into an adventure pack (kept by a PUT that leaves it out)
    extra: Dict[str, Any] = {}
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    _people = field_validator("people", mode="before")(classmethod(lambda cls, v: _people(v)))
    _style = field_validator("writing_style", mode="before")(classmethod(lambda cls, v: _style(v)))
    _day = field_validator("starts_on", mode="before")(classmethod(lambda cls, v: calendar.iso(v)))

    @field_validator("leaves_out", mode="before")
    @classmethod
    def _left_out(cls, v: Any) -> List[str]:
        ids = [str(x).strip()[:80] for x in (v if isinstance(v, list) else [])]
        return list(dict.fromkeys(x for x in ids if x))[:LEAVES_OUT_MAX]

    @field_validator("scene_beats", mode="before")
    @classmethod
    def _beats(cls, v):
        from campaign.scene_limits import clean_beats          # it imports these models
        return clean_beats(v if isinstance(v, list) else [])

    @model_validator(mode="after")
    def _members_hold_cast(self):
        self.cast = list(dict.fromkeys(c for c in self.cast if c))
        self.members = list(dict.fromkeys([c for c in self.members if c] + self.cast))
        return self


# ---------------------------------------------------------------------------
# Campaigns
# ---------------------------------------------------------------------------
CAMPAIGN_STATUSES = ("active", "paused", "finished", "archived")


CAMPAIGN_LENGTHS = ("", "short", "paragraph", "two", "passage")


# The storyteller: off, planned and moved by the engine and never shown, or run by a GM.
STORY_MODES = ("off", "hidden", "gm")


class CampaignOptions(BaseModel):
    """How a campaign's turns are written (Whimsy #58). `reply_length` "" keeps each voice's own
    length; `guard` False skips the judging call that removes sentences written for the player's
    character (a paragraph tagged as them still goes). It alone decides: the player character's own
    `guard` is the default for new chats, not a second switch on campaigns (#134). `addressed_voice`:
    a turn whose action names one character in the scene is answered by that character alone
    (ADDRESSED_VOICE_PLAN.md); False leaves every turn to the narrator or the core AI."""
    reply_length: str = ""
    guard: bool = True
    addressed_voice: bool = True
    story: str = "off"                   # the storyteller: STORY_MODES (STORY_CIRCLE_PLAN.md D-9)
    story_want: str = ""                 # what the player says their character wants

    @field_validator("story", mode="before")
    @classmethod
    def _known_story(cls, v: Any) -> str:
        v = str(v or "").strip().lower()
        return v if v in STORY_MODES else "off"

    @field_validator("story_want", mode="before")
    @classmethod
    def _want(cls, v: Any) -> str:
        return _words(v, 300)

    @field_validator("reply_length", mode="before")
    @classmethod
    def _known_length(cls, v: Any) -> str:
        v = str(v or "").strip().lower()
        return v if v in CAMPAIGN_LENGTHS else ""


class Campaign(BaseModel):
    """One playthrough: a world, a scenario and a player character, with its own state and
    events. `state_revision` here is a copy for listing; the state file is authoritative."""
    schema_version: int = 1
    id: str = Field(default_factory=_uid)
    project_id: str = DEFAULT_PROJECT
    name: str = "New campaign"
    world_id: str = ""
    scenario_id: str = ""
    player_id: str = ""                  # the first player character (D-3): what a one-player client reads
    player_ids: List[str] = []           # every player character, the first being `player_id` (#6)
    # A player character who plays a member of another id (a branch given a copy, SEVERAL_PLAYERS_PLAN.md S-6):
    # member id -> player id. A member's id is its player's everywhere else.
    played_by: Dict[str, str] = {}
    status: str = "active"
    state_revision: int = 0
    branched_from: Dict[str, Any] = {}   # {campaign_id, revision} for a branch
    options: CampaignOptions = Field(default_factory=CampaignOptions)
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)

    @field_validator("status", mode="before")
    @classmethod
    def _known_status(cls, v: Any) -> str:
        v = str(v or "active").strip().lower()
        return v if v in CAMPAIGN_STATUSES else "active"

    @model_validator(mode="after")
    def _players(self) -> "Campaign":
        """A campaign stored before several players has only `player_id`; the first of `player_ids` is it."""
        ids = list(dict.fromkeys(x for x in self.player_ids if x))
        if self.player_id and self.player_id not in ids:
            ids.insert(0, self.player_id)
        elif self.player_id and ids[0] != self.player_id:
            ids.remove(self.player_id)
            ids.insert(0, self.player_id)
        self.player_ids = ids
        self.player_id = self.player_id or (ids[0] if ids else "")
        return self


class CharacterKnowledge(BaseModel):
    """One cast member knows one fact (a lore id or a secret id)."""
    character_id: str                    # a cast member id
    fact_id: str
    event_id: str = ""                   # the event they learned it in ("" = from the start)
    revealed_to: List[str] = []          # player members who may see this record, besides its own (#7)
    # Before #7: "the player may see this record". Read on load (knowledge.upgrade), never written again.
    revealed_to_player: bool = Field(False, exclude=True)


class SeedNote(BaseModel):
    """A scenario's starting note of an NPC toward the player (the brief's `relationships` map)."""
    has_met: bool = False
    note: str = ""
    event_ids: List[str] = []
    score: Optional[float] = None


class RelationshipEdge(BaseModel):
    """How one cast member stands toward another, in words. Directed, so feelings can be
    one-sided; between any two members. Independent of tier and presence."""
    source: str                          # member id: whose view this is
    target: str                          # member id: of whom
    has_met: bool = False
    relation: str = ""                   # what the source is to the target: "mother", "rival"
    note: str = ""                       # a scenario's note may replace it; `relation` stays
    relation_by: str = ""                # who wrote `relation`: "player" (theirs: the engine only suggests),
                                         #   "engine" (from the source's memories), "" (the seed) (Whimsy #151)
    relation_basis: str = ""             # the memories it was worked out from (a hash), so it's redone on change
    relation_suggested: str = ""         # the engine's newer reading of a relation the player owns
    event_ids: List[str] = []
    score: Optional[float] = None        # only when the world uses numeric relationships


CAST_TIERS = ("core", "side", "associate", "ephemeral")
CAST_ROLES = ("player", "primary_ai", "npc")
CAST_STATUSES = ("active", "disposable", "archived", "left")   # "left": a player who left (SEVERAL_PLAYERS_PLAN.md D-14)
CAST_PRESENCE = ("present", "nearby", "absent")


def _one_of(allowed: tuple, default: str):
    def check(cls, v: Any) -> str:
        v = str(v or default).strip().lower()
        if v not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}")
        return v
    return classmethod(check)


class TierChange(BaseModel):
    """One step in a member's history: promoted, demoted, archived, restored, linked."""
    action: str
    from_tier: str = ""
    to_tier: str = ""
    reason: str = ""
    event_id: str = ""
    at: str = Field(default_factory=_now)


class CastMember(BaseModel):
    """Someone in a campaign's cast. The id never changes: members made from a template at the
    start use the template id, the player the player character's id, everyone else (associates,
    ephemerals) a new one. Linking a template later doesn't change it, so memories and
    relationships made while ephemeral survive a promotion."""
    id: str
    display_name: str
    template_id: str = ""                # empty for an ephemeral or an associate without one
    player_id: str = ""                  # set on the player's member
    tier: str = "side"
    role: str = "npc"
    status: str = "active"
    presence: str = "absent"
    pinned: bool = False                 # an ephemeral that stays after its scene
    quiet: int = 0                       # turns in a row in the scene without speaking or being
                                         #   named (associates, ephemerals: cast.fade_quiet)
    held: bool = False                   # the GM voices them; the narrator never does (#34)
    aliases: List[str] = []
    profile: str = ""                    # the compact profile (associates, ephemerals)
    notes: str = ""                      # campaign-only notes; the template is never changed
    scene: int = 0                       # the scene an ephemeral belongs to
    history: List[TierChange] = []

    _tier = field_validator("tier", mode="before")(_one_of(CAST_TIERS, "side"))
    _role = field_validator("role", mode="before")(_one_of(CAST_ROLES, "npc"))
    _status = field_validator("status", mode="before")(_one_of(CAST_STATUSES, "active"))
    _presence = field_validator("presence", mode="before")(_one_of(CAST_PRESENCE, "absent"))


class PromotionSuggestion(BaseModel):
    """A suggestion to move a member one tier up. Only the player (or GM) promotes."""
    member_id: str
    to_tier: str
    why: str = ""
    event_id: str = ""
    at: str = Field(default_factory=_now)


class MemberNote(BaseModel):
    """Something a cast member remembers, from only the events they witnessed."""
    text: str
    event_ids: List[str] = []
    salience: int = 1                    # 2 = important, kept longer
    origin: str = "auto"                 # "auto" (extracted) | "user"
    at: str = Field(default_factory=_now)


class SceneRecord(BaseModel):
    """A finished scene in a few notes (Whimsy #99): written once, after the scene that follows it
    starts, from the turns it spans. A core AI who didn't see the whole story gets the records of
    the scenes they were in (#114)."""
    scene: int                           # the scene's number (WorldState.scene while it ran)
    location: str = ""
    date: str = ""
    from_seq: int = 0                    # its first and last turn
    through_seq: int = 0
    present: List[str] = []              # member ids who were in it (narrations' present, speakers)
    text: str = ""                       # "- " notes
    event_id: str = ""                   # the scene_changed that ended it
    at: str = Field(default_factory=_now)


class SummaryVersion(BaseModel):
    """An earlier story summary (Whimsy #103), kept so a bad one can be put back."""
    summary: str = ""
    through: int = 0                     # the last event seq it covered
    source: str = "fold"                 # what replaced it: fold | rebuild | restore
    at: str = Field(default_factory=_now)


class CatchUp(BaseModel):
    """What a core AI saw since they last spoke (Whimsy #101), for turns only the summary still
    covers. Shown while `from_seq` is still their last turn."""
    from_seq: int = 0                    # the last turn they spoke in
    through_seq: int = 0                 # the last turn it covers (the summary's end then)
    text: str = ""                       # "- " notes
    at: str = Field(default_factory=_now)


CIRCLE_KINDS = ("main", "episode", "quest")
CIRCLE_STATUSES = ("proposed", "active", "held", "complete", "faded")
CIRCLE_BEATS = 8


class StoryBeat(BaseModel):
    """One of a circle's eight beats. `intent` is the plan; `told` what the story made of it."""
    n: int = Field(ge=1, le=CIRCLE_BEATS)
    intent: str = ""
    status: Literal["ahead", "now", "landed"] = "ahead"
    told: str = ""
    evidence_seq: int = 0                # the turn it landed in
    on: str = ""                         # the in-world date it landed
    event_id: str = ""                   # the era event it is tied to
    revealed: bool = False               # a player may see `told`


class StoryCircle(BaseModel):
    """A story circle (STORY_CIRCLE_PLAN.md): You, Need, Go, Search, Find, Take, Return, Change. What it plans is
    never a player's to see: every view of a state leaves `circles` out (knowledge.view_for, service.debug)."""
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    kind: str = "main"
    title: str = ""
    owner: str = ""                      # the member whose want and need it is, or "party"
    players: List[str] = []              # the player members it is for; [] = all
    want: str = ""
    need: str = ""
    beats: List[StoryBeat] = Field(default_factory=lambda: [StoryBeat(n=n) for n in range(1, CIRCLE_BEATS + 1)])
    current: int = Field(1, ge=1, le=CIRCLE_BEATS)
    status: str = "active"
    parent: str = ""                     # the main circle's id, for one inside it
    opened_seq: int = 0
    beat_seq: int = 0                    # the last event when the present beat began: its patience counts from here
    judged_seq: int = 0                  # the last event a check has read
    came_seq: int = 0                    # the last event when the day of the present beat's era event was found to have come
    closed_seq: int = 0                  # the last event when it was completed or faded
    diverged: int = 0                    # checks in a row that found the story elsewhere
    by: Literal["engine", "gm"] = "engine"

    _kind = field_validator("kind", mode="before")(_one_of(CIRCLE_KINDS, "main"))
    _status = field_validator("status", mode="before")(_one_of(CIRCLE_STATUSES, "active"))

    @model_validator(mode="after")
    def _eight(self) -> "StoryCircle":
        if [b.n for b in self.beats] != list(range(1, CIRCLE_BEATS + 1)):
            raise ValueError(f"a circle has beats 1 to {CIRCLE_BEATS}, in order")
        return self


class WorldState(BaseModel):
    """A campaign's mutable state at one revision."""
    schema_version: int = 1
    campaign_id: str = ""
    state_revision: int = 0
    date: str = ""                       # in-world date/time, free text; with `on`, only the time of day
    on: str = ""                         # the day (ISO) in a world with dates (campaign/calendar.py), or ""
    location: str = ""
    scene: int = 1                       # counts scene changes; ephemerals belong to one
    scene_turn: int = 0                  # turns played in this scene (campaign/scene_limits.py)
    last_arrival: int = -99              # the scene_turn someone last came in
    turned_away: Dict[str, int] = {}     # member -> scene_turn the room refused them; shown again soon, they come in (#166)
    cast: Dict[str, CastMember] = {}
    flags: Dict[str, Any] = {}
    inventory: List[str] = []
    discovered_secret_ids: List[str] = []   # someone found it out (the narrator's record; D-9)
    undiscovered_secret_ids: List[str] = []
    # 0: a state from before knowledge per character (#7), whose discoveries are its first player's. 1: each
    # player character knows only what their own rows say. knowledge.upgrade turns 0 into 1 on load.
    knowledge_version: int = 0
    edges: List[RelationshipEdge] = []
    knowledge: List[CharacterKnowledge] = []
    suggestions: List[PromotionSuggestion] = []
    declined: Dict[str, List[str]] = {}  # member id -> tiers the player said no to promoting them to
    memories: Dict[str, List[MemberNote]] = {}   # member id -> what they remember
    merged: Dict[str, str] = {}          # a member merged away -> the one it became (old events)
    session_summary: str = ""
    summary_through: int = 0             # the last event seq the summary covers
    summary_history: List[SummaryVersion] = []   # earlier summaries, oldest first (Whimsy #103)
    scene_records: List[SceneRecord] = []   # finished scenes, oldest first (Whimsy #99)
    catch_up: Dict[str, CatchUp] = {}    # member id -> since they last spoke (Whimsy #101)
    notes_through: Dict[str, int] = {}   # member id -> last event seq their notes cover (Whimsy #100)
    circles: List[StoryCircle] = []      # the storyteller's, hidden from every view (STORY_CIRCLE_PLAN.md)
    timeline: Dict[str, EventMark] = {}  # timeline event id -> what became of it (campaign/timeline.py)
    timeline_through: int = 0            # the last scene (its through_seq) looked at for what it changes of the timeline
    updated_at: str = Field(default_factory=_now)

    @field_validator("on", mode="before")
    @classmethod
    def _day(cls, v: Any) -> str:
        try:
            return calendar.iso(v)
        except ValueError:                   # a hand-written starting state: no day rather than no campaign
            return ""

    def present(self, include_nearby: bool = False) -> List[str]:
        """Member ids in the scene, in cast order; archived and disposable ones never."""
        ok = ("present", "nearby") if include_nearby else ("present",)
        return [m.id for m in self.cast.values() if m.presence in ok and m.status == "active"]

    def player(self) -> Optional[CastMember]:
        """The first player character's member (a one-player campaign's only one)."""
        return next((m for m in self.cast.values() if m.role == "player"), None)

    def players(self) -> List[CastMember]:
        """Every player character still in the campaign, in cast order (#6)."""
        return [m for m in self.cast.values() if m.role == "player" and m.status == "active"]

    def player_member(self, player_id: str) -> Optional[CastMember]:
        """The member a player character plays as: their member id is their player id."""
        m = self.cast.get(player_id)
        return m if m is not None and m.role == "player" else None

    def edge(self, source: str, target: str) -> Optional[RelationshipEdge]:
        return next((e for e in self.edges if e.source == source and e.target == target), None)


EVENT_SOURCES = ("player", "model", "system", "import", "gm")


class CampaignMember(BaseModel):
    """Who may open a campaign when a caller is required (SEVERAL_PLAYERS_PLAN.md S-10, jp-parent D-1): its GM, or a
    player and the character they play. `account_id` is jp-auth's account. A removed member's row stays with
    `removed_at`, so their next request is told so (403) instead of "not found"."""
    campaign_id: str
    account_id: str
    role: Literal["gm", "player"]
    player_id: Optional[str] = None      # the player character, for role player
    updated_at: str = Field(default_factory=_now)
    removed_at: Optional[str] = None


class DraftChange(BaseModel):
    """One change a draft turn proposes, for the GM to accept or refuse (#34). `item` is the
    extraction's own item; `rejected` says why the engine would refuse it anyway."""
    id: str                              # "<kind>:<n>", stable within its draft
    kind: str                            # arrived, left, place, time, found_out, told, feelings, promote, ephemeral
    summary: str                         # one line for the GM
    item: Any = None
    rejected: str = ""


class OfferedMove(BaseModel):
    """One of the moves a GM was offered (campaign/moves.py)."""
    id: str = Field(max_length=8)
    text: str = Field(max_length=400)
    refused: str = Field("", max_length=400)
    doubt: str = Field("", max_length=1000)


class MovePlan(BaseModel):
    """What the GM was offered before a draft, and what they did with it (GM_MOVES_PLAN.md D-6): `picked` a move,
    or wrote their `own`, or neither. A record for tuning: the turn itself follows its `direction`."""
    offered: List[OfferedMove] = Field(default_factory=list, max_length=3)
    picked: str = ""
    own: str = Field("", max_length=400)

    @model_validator(mode="after")
    def _one_choice(self):
        if self.picked and self.own.strip():
            raise ValueError("a picked move or your own, not both")
        if self.picked and not any(x.id == self.picked and not x.refused for x in self.offered):
            raise ValueError("the picked move isn't one that can be used")
        return self


class Draft(BaseModel):
    """A turn the model wrote and the GM hasn't decided on (#34). Nothing in it is in the
    campaign until it is approved: it never reaches the log, the state or a later prompt."""
    schema_version: int = 1
    id: str = Field(default_factory=_uid)
    campaign_id: str = ""
    base_revision: int = 0
    input: str = ""
    direction: str = ""
    mode: str = ""
    segments: List[dict] = []
    changes: List[DraftChange] = []
    generated: dict = {}                 # service.Generated, as the model made it
    plan: Optional[MovePlan] = None      # the moves offered before it and the GM's choice
    created_at: str = Field(default_factory=_now)


class Event(BaseModel):
    """One immutable thing that happened in a campaign. `revision` is the state revision it
    was committed with; `seq` its place in the log, counted from 1."""
    schema_version: int = 1
    id: str = Field(default_factory=_uid)
    campaign_id: str = ""
    seq: int = 0
    revision: int = 0
    timestamp: str = Field(default_factory=_now)
    world_time: str = ""
    type: str                            # player_action | narration | discovery | ...
    participants: List[str] = []         # cast member ids
    payload: Dict[str, Any] = {}
    source: str = "system"
    provenance: Dict[str, Any] = {}

    @field_validator("source", mode="before")
    @classmethod
    def _known_source(cls, v: Any) -> str:
        v = str(v or "system").strip().lower()
        if v not in EVENT_SOURCES:
            raise ValueError(f"must be one of {', '.join(EVENT_SOURCES)}")
        return v


# ---------------------------------------------------------------------------
# Requests (what the service layer takes; the /api/v1 routes of phase 5 pass them through)
# ---------------------------------------------------------------------------
CAST_ACTIONS = ("promote", "demote", "archive", "restore", "pin", "unpin", "presence", "link",
                "notes", "profile", "rename", "dismiss", "merge", "relation")


class CastChange(BaseModel):
    """One change to a cast member, asked for by the player or GM.

    `create_template` makes a template from the member's profile and links it (promotion to
    side needs one). `into` is the member a merge goes into. `revision` is the revision the
    caller saw; None = current."""
    action: str
    tier: str = ""
    presence: str = ""
    template_id: str = ""
    create_template: bool = False
    text: str = ""
    reason: str = ""
    into: str = ""
    toward: str = ""                     # `relation`: the player character's id, else the first one (#6)
    fact_id: str = ""                    # `tell`: the lore entry a player character is told (#7)
    revision: Optional[int] = None


class CampaignCreate(BaseModel):
    """`player_id` is the first player character; `player_ids` may name them all (#6). One of them is needed."""
    world_id: str
    player_id: str = ""
    player_ids: List[str] = []
    scenario_id: str = ""
    name: str = ""


class TurnAction(BaseModel):
    """What one player character does in a turn (#6, SEVERAL_PLAYERS_PLAN.md D-2)."""
    player_id: str
    text: str = ""


class TurnRequest(BaseModel):
    """One turn. `input` may end with a line of its own `(( note ))`: an out-of-character
    direction for this turn, never stored as the action. `actions` is instead what each player
    character does, in order (#6); the last one may end with the note. Not both."""
    input: str = ""
    actions: List[TurnAction] = []
    player_id: str = ""                  # whose turn and view this is, with several players (#6, D-12)
    direction: str = ""
    draft: bool = False                  # keep it as a draft for the GM (#34); nothing is committed
    plan: Optional[MovePlan] = None      # the moves the GM was offered and their choice; only with `draft`
    mode: str = ""                       # who answers (#32): "" the core AI if there is one, else the
                                         # narrator; "narrate" the narrator; "core" the core AI
    to: str = ""                         # who the action is to (TURN_TO_PLAN.md): "" worked out as above,
                                         # "all" everyone (the narrator), or the id of a member in the
                                         # scene, who answers alone. Only with `mode` ""
    changes_after: bool = False          # `done` at once, then an `update` with what the turn changed
                                         # (Whimsy #126); not with `draft`, which extracts first
    retake: bool = False                 # Another take (Whimsy #58): the last turn again, from the state
                                         # before it, in the same voice; `input` "" keeps its action, and
                                         # `direction` or a (( note )) steers the rewrite. Not with `draft`
    view: str = ""                       # "player": the stream a player who isn't the author may see (#35,
                                         # PLAYER_VIEW_PLAN.md D-7, D-8); not with `draft` or `retake`


class CampaignOptionsRequest(BaseModel):
    """PATCH …/campaigns/{id}/options: any of CampaignOptions; None keeps it."""
    reply_length: Optional[str] = None
    guard: Optional[bool] = None
    addressed_voice: Optional[bool] = None
    story: Optional[Literal["off", "hidden", "gm"]] = None
    story_want: Optional[str] = None


class WriteRequest(BaseModel):
    """Write for me, streamed (WHIMSY_FRONTEND_PLAN.md D-4): the player's note to steer it, may be empty.
    `view: "player"`: errors only in words a player may read (#156), as on a turn."""
    input: str = ""
    view: str = ""
    player_id: str = ""                  # whose move, with several players (#6, D-12)


class AssistRequest(BaseModel):
    """Help for the player (#33): `write` their next move from `input` (may be empty), or `suggest`
    three. Nothing is stored."""
    kind: str
    input: str = ""
    player_id: str = ""                  # whose help, with several players (#6, D-12)


class MovesRequest(BaseModel):
    """What could happen next, for the GM (GM_MOVES_PLAN.md): after the player's `input`, or on its own, and
    with the GM's `direction`, as on a turn. Nothing is stored."""
    input: str = ""
    direction: str = ""


class DraftSegment(BaseModel):
    speaker: str = ""
    member_id: str = ""
    text: str


class GmNarration(BaseModel):
    """Narration the GM writes (#34). `extract` runs the extraction on it, as on a turn;
    by default the GM's own words change only who is in the scene (MYTHWARDEN_GM_PLAN.md D-7)."""
    segments: List[DraftSegment]
    extract: bool = False


class DraftApproval(BaseModel):
    """The GM's decision on a draft. `segments` replaces its narration (checked and guarded);
    `accept` lists the change ids to keep, None = every change the engine would take."""
    segments: Optional[List[DraftSegment]] = None
    accept: Optional[List[str]] = None


class CheckpointRequest(BaseModel):
    label: str = ""


class SummaryRestoreRequest(BaseModel):
    expected_revision: Optional[int] = None


class RebuildRequest(BaseModel):
    dry_run: bool = False                # report only, write nothing
    force: bool = False                  # write even if it covers fewer turns than what's stored


class RollbackRequest(BaseModel):
    revision: int                        # back to the state at this revision
    expected_revision: Optional[int] = None


class MoveRequest(BaseModel):
    """POST …/campaigns/{id}/move (WORLD_ERAS_PLAN.md S-8): play on in another world, or another story of this one."""
    world_id: str
    scenario_id: str = ""                # a story of that world; "" plays in it without one
    on: str = ""                         # the day it is there; "" keeps the campaign's, if that world has it
    dry_run: bool = False
    force: bool = False                  # move even if something they know isn't there
    revision: Optional[int] = None


class CampaignPlayerAdd(BaseModel):
    """POST …/campaigns/{id}/players: a player character joins the campaign, present in the scene."""
    player_id: str
    revision: Optional[int] = None


class MemberPut(BaseModel):
    """PUT …/campaigns/{id}/members/{account_id} (S-10): the account's role, and for a player their character."""
    role: Literal["gm", "player"]
    player_id: Optional[str] = None


class BranchRequest(BaseModel):
    revision: int                        # the new campaign starts from the state at this revision
    name: str = ""
    scenario_id: str = ""                # the branch's own scenario (e.g. a copy); "" = the original's
    player_id: str = ""                  # the branch's own player character (e.g. a copy); "" = the original's
    players: Dict[str, str] = {}         # old player id -> the branch's own (#6); the first may be here or in player_id


class DriftRequest(BaseModel):
    """Settle a turn's warning that the story and the scene disagree (Whimsy #147): `accept` its place and
    time, `fix` with the place and/or date given, or `dismiss` it. A place starts a new scene with everyone
    present staying; only a time keeps the scene."""
    action: str
    location: Optional[str] = None
    date: Optional[str] = None
    revision: Optional[int] = None


class SceneChange(BaseModel):
    """A new scene: place and/or date (None keeps them) and who is in it."""
    location: Optional[str] = None
    date: Optional[str] = None
    on: Optional[str] = None             # the day (ISO); a day `date` names is read too
    present: List[str] = []
    revision: Optional[int] = None
