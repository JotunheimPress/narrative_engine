from pydantic import BaseModel, Field
from typing import List, Optional, Dict
from enum import Enum
import os
import uuid
from datetime import datetime

# The narrative engine's catalog shapes are reused verbatim for a scenario's
# world entities, so there is one definition rather than two that drift. The
# dependency runs app -> engine and never the other way: rhapsode/ imports
# nothing from here, which keeps it usable by a game client.
# The relationship models belong to Muninn's engine (../muninn), shared with Pantheon.
from muninn.episodic import PersonMemory  # noqa: E402
from muninn.models import Relationship, RelationshipPreset  # noqa: F401
from rhapsode.models import (
    CatalogCreature, CatalogFaction, CatalogItem, CatalogLocation,
)


def _uid() -> str:
    return str(uuid.uuid4())


def _now() -> str:
    return datetime.now().isoformat()


class StoryMode(str, Enum):
    STORY = "story"
    ADVENTURE = "adventure"
    RPG = "rpg"
    CHAT = "chat"


class PantheonLink(BaseModel):
    """Where an imported character came from in Pantheon (services/pantheon.py)."""
    kind: str = "card"            # "card" (an NPC) | "persona" (a player character)
    id: str = ""                  # the Pantheon card / persona id
    preset_id: str = ""           # the Pantheon relationship preset seeded from ("" = none)
    owned: List[str] = []         # fields Pantheon wrote; an update rewrites only these
    synced_hash: str = ""         # hash of those fields as last written


class Character(BaseModel):
    id: str = Field(default_factory=_uid)
    name: str = "Character"
    description: str = ""
    personality: str = ""
    appearance: str = ""        # SD-ready prompt string, generated from visual
    visual: Optional[dict] = None  # structured visual builder state
    portrait_prompt: str = ""   # last-used/approved portrait prompt; reused for scene images
    role: str = "supporting"  # protagonist, antagonist, supporting
    speaking_style: str = ""
    # How the relationship text refers to this NPC: "she/her", "he/him", "they/them",
    # or custom "xe/xem/xyr". Blank reads as they/them (muninn.relationship.Pronouns).
    pronouns: str = ""
    is_player: bool = False
    image: Optional[str] = None  # base64 PNG portrait
    seed_relationship: Optional["RelationshipPreset"] = None  # starting relationship metrics (NPCs)

    # --- narrative engine (rhapsode/) -------------------------------------
    is_quest_giver: bool = False  # NPC drives a story-circle arc
    location: str = ""            # catalog location id they are usually found at
    faction: str = ""             # catalog faction id
    want: str = ""                # what they pursue — required to give quests
    need: str = ""                # what would actually heal them; must differ from want
    wound: str = ""               # why they cannot see the need
    constraints: List[str] = []   # "cannot leave Ashford", "will not harm the Wardens"
    pantheon: Optional[PantheonLink] = None  # set when imported from Pantheon


class WorldSetting(BaseModel):
    name: str = "Unnamed World"
    description: str = ""
    genre: str = "fantasy"
    tone: str = "neutral"
    time_period: str = ""
    location: str = ""
    lore: str = ""

    # World entities the narrative engine may reference. Authored in the
    # scenario editor, or generated once from the description by
    # rhapsode.worldgen and cached here.
    locations: List[CatalogLocation] = []
    items: List[CatalogItem] = []
    creatures: List[CatalogCreature] = []
    factions: List[CatalogFaction] = []


class NarratorConfig(BaseModel):
    persona: str = "An omniscient narrator"
    style: str = "descriptive"
    perspective: str = "third"  # first, second, third
    voice: str = ""


class GenerationConfig(BaseModel):
    max_tokens: int = 1024
    temperature: float = 0.82
    top_p: float = 0.92
    top_k: int = 40
    rep_pen: float = 1.1
    paragraphs: int = 3
    stop_sequences: List[str] = []


class Scenario(BaseModel):
    id: str = Field(default_factory=_uid)
    name: str = "New Scenario"
    description: str = ""
    world: WorldSetting = Field(default_factory=WorldSetting)
    characters: List[Character] = []
    narrator: NarratorConfig = Field(default_factory=NarratorConfig)
    generation: GenerationConfig = Field(default_factory=GenerationConfig)
    opening_scene: str = ""
    tags: List[str] = []


class Message(BaseModel):
    id: str = Field(default_factory=_uid)
    role: str  # narrator, player, character:<name>, event (a scene event), system
    content: str
    image: Optional[str] = None  # base64 PNG
    timestamp: str = Field(default_factory=_now)


class RPGStats(BaseModel):
    hp: int = 100
    max_hp: int = 100
    strength: int = 10
    dexterity: int = 10
    intelligence: int = 10
    charisma: int = 10
    level: int = 1
    experience: int = 0
    gold: int = 0
    inventory: List[str] = []
    skills: List[str] = []
    quests: List[str] = []


# ---------------------------------------------------------------------------
# Relationship system (ported/adapted from the companion app).
# Session-scoped for RPG: relationships live in the StorySession and evolve
# within one adventure, seeded from a preset. See STORY_RELATIONSHIP_PLAN.md.
# ---------------------------------------------------------------------------
class Persona(BaseModel):
    """The player's persona (the {{user}} side of a relationship)."""
    id: str = Field(default_factory=_uid)
    name: str = "You"
    title: str = ""                      # role/title, e.g. "Ship Captain"
    description: str = ""
    background: str = ""
    image: Optional[str] = None


class MemoryState(BaseModel):
    """Rolling long-term memory: older turns folded into a summary so long
    adventures stay coherent within the context budget."""
    summary: str = ""                    # rolling summary of folded-away turns
    last_summarized_index: int = 0       # message index up to which the summary covers


class QuestRecord(BaseModel):
    """A quest outcome the story should know about (services/quests.py), copied from
    the narrative engine's ledger when the outcome is recorded."""
    quest_id: str
    arc_id: str = ""
    npc_id: str = ""                     # the questgiver's Character.id
    npc_name: str = ""
    title: str = ""
    outcome: str = ""                    # completed | failed | abandoned
    summary: str = ""                    # the ledger summary, when it says more than the title
    beat: int = 0
    at: int = 0                          # message count when it was recorded
    created_at: str = Field(default_factory=_now)


class StorySession(BaseModel):
    id: str = Field(default_factory=_uid)
    name: str = "New Session"
    mode: StoryMode = StoryMode.STORY
    scenario: Optional[Scenario] = None
    messages: List[Message] = []
    rpg_stats: Optional[RPGStats] = None
    persona: Optional[Persona] = None            # the player persona (session-scoped)
    relationships: Dict[str, Relationship] = {}  # NPC character_id -> relationship (session-scoped)
    # NPC character_id -> a milestone beat to add to that NPC's relationship line once,
    # the next time they are on scene (muninn.relationship.MILESTONES).
    pending_milestones: Dict[str, str] = {}
    # NPC character_id -> what that NPC remembers about the player (muninn.episodic):
    # moments, recorded by generate when a turn moves the relationship sharply, and
    # notes, extracted by the memory job from the turns it folds. Session-scoped.
    npc_memory: Dict[str, PersonMemory] = {}
    # Quest outcomes the narrator knows about: the engine's ledger lives in SQLite and
    # never reached the story before (services/quests.py).
    quest_log: List[QuestRecord] = []
    memory: MemoryState = Field(default_factory=MemoryState)
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)


class SceneRequest(BaseModel):
    """An Event (a neutral scene event) or a draft of the player's next input."""
    session_id: str
    direction: str = ""          # optional: what should happen / what the player wants to do


class GenerateRequest(BaseModel):
    session_id: str
    input_text: str = ""
    action_type: str = "continue"  # continue, do, say, think, rpg_action
    generate_image: bool = False
    image_prompt: str = ""


_DEFAULT_NEGATIVE = (
    "(worst quality, low quality, normal quality:1.4), "
    "(jpeg artifacts, compression artifacts, blurry, grainy, noisy:1.2), "
    "(deformed, distorted, disfigured:1.3), "
    "bad anatomy, bad proportions, "
    "(extra limbs, missing limbs, floating limbs:1.2), "
    "(extra fingers, missing fingers, fused fingers, too many fingers:1.4), "
    "malformed hands, mutated hands, "
    "long neck, ugly face, bad face, "
    "watermark, signature, text, logo, username, "
    "out of frame, cropped, lowres, draft"
)


class ImageRequest(BaseModel):
    session_id: Optional[str] = None
    target_message_id: Optional[str] = None   # attach image to this specific message
    prompt: str
    negative_prompt: str = _DEFAULT_NEGATIVE
    checkpoint: Optional[str] = None
    style: str = "none"
    width: int = 512
    height: int = 512
    steps: int = 20
    cfg_scale: float = 7.0
    sampler: str = "euler"
    scheduler: str = "normal"
    seed: Optional[int] = None


class ComfyUISettings(BaseModel):
    base_url: str = Field(
        default_factory=lambda: os.environ.get("COMFYUI_URL", "http://comfyui:8188")
    )
    checkpoint: str = ""          # empty = use first available
    style: str = "none"
    width: int = 512
    height: int = 512
    steps: int = 20
    cfg_scale: float = 7.0
    sampler: str = "euler"
    scheduler: str = "normal"
    negative_prompt: str = _DEFAULT_NEGATIVE


class KoboldSettings(BaseModel):
    base_url: str = Field(default_factory=lambda: os.environ.get("KOBOLD_URL", "http://oracle:5001"))
    max_tokens: int = 1024
    temperature: float = 0.82
    top_p: float = 0.92
    top_k: int = 40
    rep_pen: float = 1.1
    rep_pen_range: int = 360
    # DRY sampler (KoboldCPP): penalises extending any word sequence already in the
    # context. rep_pen works on single tokens, and the narrator copied whole earlier
    # replies near word for word when the player repeated an action (eval/story_memory
    # --check repetition). 0 multiplier turns it off.
    dry_multiplier: float = 0.8
    dry_base: float = 1.75
    dry_allowed_length: int = 2
    dry_penalty_last_n: int = 0          # 0 = the whole context
    # 0 = Auto: the engine's own window (Oracle's capabilities, `context`). A number
    # is a smaller window to budget prompts against, never above the backend's.
    max_context_length: int = 0


# Resolve the forward reference on Character.seed_relationship (RelationshipPreset
# is defined after Character).
Character.model_rebuild()
