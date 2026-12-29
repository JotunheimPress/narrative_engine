"""Chat records (WHIMSY_CHAT_PLAN.md D-4). Field names and defaults are companion's at 77cb735
(models/schema.py), so a chat brought over from it keeps its meaning."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Dict, List, Optional, Union

from muninn.episodic import Moment
from pydantic import BaseModel, Field, field_validator

from campaign.models import DEFAULT_PROJECT

SCHEMA_VERSION = 1


def _now() -> str:
    return datetime.now().isoformat()


def _uid() -> str:
    return str(uuid.uuid4())


class Relationship(BaseModel):
    """One (character, player character) relationship: six axes, 0-100 each."""
    character_id: str = ""
    persona_id: str = ""
    affection: float = 0.0
    trust: float = 0.0
    attraction: float = 0.0
    tension: float = 0.0
    emotional_intimacy: float = 0.0
    physical_willingness: float = 0.0
    power_dynamic: Optional[float] = None       # overrides the card's default
    social_acceptance: Optional[float] = None   # overrides the card's default
    milestones: List[str] = []                  # milestone ids already reached
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)


class ChatMessage(BaseModel):
    id: str = Field(default_factory=_uid)
    role: str                            # "char" | "user" | "narrator" | "system" (seen by the player only)
    content: str
    timestamp: str = Field(default_factory=_now)
    image: Optional[str] = None
    swipes: List[str] = []               # other takes of this reply
    swipe_index: int = 0


class MemoryState(BaseModel):
    """One chat's memory: the rolling summary and pinned facts."""
    summary: str = ""
    pinned: List[str] = []
    last_summarized_index: int = 0       # the summary covers messages before this index


class MoodState(BaseModel):
    valence: float = 0.0                 # [-1, 1]
    mood: str = "neutral"


class GenerationConfig(BaseModel):
    """A chat's own samplers. The repetition penalties are the campaign's (`prompt.kobold_params`, D-31); a chat
    saved before then still holds its old ones, which are ignored."""
    max_tokens: int = 220
    temperature: float = 0.9
    top_p: float = 0.92
    top_k: int = 40
    min_p: float = 0.05
    dry_multiplier: float = 0.8
    dry_base: float = 1.75
    stop_sequences: List[str] = []


class ChatOptions(BaseModel):
    """Companion's per-chat options (its SessionOptions)."""
    allow_side_characters: bool = True   # may the narrator voice other people
    style: str = "chat"                  # "chat" (one short beat) or "story" (passages of prose)
    suggest_actions: bool = False
    guard_user: bool = False
    reply_length: str = ""               # a prompt.REPLY_LENGTHS key; "" keeps the card's own (D-31)


class Chat(BaseModel):
    """Companion's ChatSession, in a project: a template (the card) and a player character (the persona)."""
    schema_version: int = SCHEMA_VERSION
    id: str = Field(default_factory=_uid)
    project_id: str = DEFAULT_PROJECT
    template_id: str = ""
    player_id: str = ""
    scenario_id: str = ""                # "" unless a scenario chat
    title: str = "New chat"
    messages: List[ChatMessage] = []
    memory: MemoryState = Field(default_factory=MemoryState)
    mood: MoodState = Field(default_factory=MoodState)
    relationship: Optional[Relationship] = None     # a scenario chat's own; else the pairing's
    generation: GenerationConfig = Field(default_factory=GenerationConfig)
    pending_milestone: str = ""
    options: ChatOptions = Field(default_factory=ChatOptions)
    revision: int = 0                    # the store's: each save adds one
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)


class MemoryFact(BaseModel):
    id: str = Field(default_factory=_uid)
    text: str = ""
    origin: str = "user"                 # "user" (written by hand) | "auto" (written by a sweep)
    created_at: str = Field(default_factory=_now)


class CharacterMemory(BaseModel):
    """What a character remembers of a player character across all their chats."""
    character_id: str = ""
    persona_id: str = ""
    facts: List[MemoryFact] = []
    summary: str = ""
    swept_sessions: Dict[str, int] = {}  # chat id -> the message index already folded into `summary`
    reviewed_summary: str = ""
    moments: List[Moment] = []
    created_at: str = Field(default_factory=_now)
    updated_at: str = Field(default_factory=_now)


class RelationshipDefault(BaseModel):
    """Where a pairing's relationship starts (S-11): family starts close, strangers at zero. A project file
    carries it, and a pairing it brings starts there with no history."""
    affection: float = Field(0.0, ge=0, le=100)
    trust: float = Field(0.0, ge=0, le=100)
    attraction: float = Field(0.0, ge=0, le=100)
    tension: float = Field(0.0, ge=0, le=100)
    emotional_intimacy: float = Field(0.0, ge=0, le=100)
    physical_willingness: float = Field(0.0, ge=0, le=100)
    power_dynamic: Optional[float] = Field(None, ge=-100, le=100)      # None: the card's
    social_acceptance: Optional[float] = Field(None, ge=0, le=100)     # None: the card's

    def relationship(self, template_id: str, player_id: str) -> Relationship:
        """The relationship as it starts: these values, and the milestones they are already past."""
        from chat.relationship import begun                                # it imports this module

        return begun(Relationship(character_id=template_id, persona_id=player_id, **self.model_dump()))


class Pairing(BaseModel):
    """A template and a player character in a project: their relationship and long-term memory."""
    schema_version: int = SCHEMA_VERSION
    project_id: str = DEFAULT_PROJECT
    template_id: str
    player_id: str
    relationship: Relationship = Field(default_factory=Relationship)
    memory: CharacterMemory = Field(default_factory=CharacterMemory)
    default: Optional[RelationshipDefault] = None   # where the relationship starts (S-11)
    revision: int = 0                    # 0: never saved
    updated_at: str = Field(default_factory=_now)

    @property
    def key(self) -> str:
        return f"{self.template_id}__{self.player_id}"


class PairingDefault(BaseModel):
    """A pairing as a project file carries it: who, and where their relationship starts. No history."""
    template_id: str
    player_id: str
    default: RelationshipDefault

    @property
    def key(self) -> str:
        return f"{self.template_id}__{self.player_id}"


def pair_owner(template_id: str, player_id: str) -> str:
    """The recall owner of a pairing."""
    return f"pair-{template_id}__{player_id}"


def chat_owner(chat_id: str) -> str:
    """The recall owner of a scenario chat."""
    return f"chat-{chat_id}"


# ---- requests and settings (WHIMSY_CHAT_PLAN.md S-2) ----
CONTEXT_MIN, CONTEXT_MAX = 4096, 131072


def _context_limit(v: int) -> int:
    if v != 0 and not CONTEXT_MIN <= v <= CONTEXT_MAX:
        raise ValueError(f"context_limit is 0 (the app's) or {CONTEXT_MIN}–{CONTEXT_MAX}")
    return v


class ChatSettings(BaseModel):
    """A project's chat memory settings (D-8): companion's per-user ones, with its defaults and bounds."""
    id: str = "chat"
    project_id: str = DEFAULT_PROJECT
    summarize_after: int = Field(24, ge=6, le=200)
    keep_recent: int = Field(12, ge=2, le=100)
    summary_max_tokens: int = Field(400, ge=100, le=1200)
    recall_enabled: bool = True
    recall_top_k: int = Field(4, ge=1, le=10)
    story_memory: bool = True
    auto_facts_enabled: bool = True
    auto_facts_max_new: int = Field(3, ge=1, le=10)
    longterm_consolidate: bool = True
    intimacy: bool = False               # the physical side of the relationship (D-14)
    # The project's context window: 0 = the app's; else at most this (WHIMSY_FRONTEND_PLAN.md D-2)
    context_limit: int = 0
    # The player character a new chat uses when none is named: Whimsy's "Use" (WHIMSY_FRONTEND_PLAN.md D-6)
    default_player_id: str = ""
    updated_at: str = Field(default_factory=_now)

    @field_validator("context_limit")
    @classmethod
    def _window(cls, v: int) -> int:
        return _context_limit(v)


class ChatSettingsPatch(BaseModel):
    summarize_after: Optional[int] = Field(None, ge=6, le=200)
    keep_recent: Optional[int] = Field(None, ge=2, le=100)
    summary_max_tokens: Optional[int] = Field(None, ge=100, le=1200)
    recall_enabled: Optional[bool] = None
    recall_top_k: Optional[int] = Field(None, ge=1, le=10)
    story_memory: Optional[bool] = None
    auto_facts_enabled: Optional[bool] = None
    auto_facts_max_new: Optional[int] = Field(None, ge=1, le=10)
    longterm_consolidate: Optional[bool] = None
    intimacy: Optional[bool] = None
    context_limit: Optional[int] = None
    default_player_id: Optional[str] = None             # "" clears it

    @field_validator("context_limit")
    @classmethod
    def _window(cls, v: Optional[int]) -> Optional[int]:
        return v if v is None else _context_limit(v)


class PairingContext(BaseModel):
    """A pairing's own power dynamic and social acceptance (companion's PUT /api/relationship). A field
    left out is unchanged; null goes back to the card's."""
    power_dynamic: Optional[float] = Field(None, ge=-100, le=100)
    social_acceptance: Optional[float] = Field(None, ge=0, le=100)


class ChatMemoryBase(BaseModel):
    """What the memory editor loaded."""
    pinned: Optional[List[str]] = None
    summary: Optional[str] = None


class ChatMemoryEdit(BaseModel):
    """A chat's pinned facts and summary from the memory editor. With `base`, only the editor's own changes
    apply, and a summary written meanwhile is answered 409 `summary-moved` (companion #75)."""
    pinned: Optional[List[str]] = None
    summary: Optional[str] = None
    base: Optional[ChatMemoryBase] = None


class FactEdit(BaseModel):
    id: str = ""                         # "" = a new fact
    text: str = ""


class PairingMemoryBase(BaseModel):
    facts: Optional[List[FactEdit]] = None
    summary: Optional[str] = None
    moments: Optional[List[str]] = None  # moment ids


class PairingMemoryEdit(BaseModel):
    """What the character remembers across chats, from the memory editor: facts (by id, so one keeps its
    origin), the history across chats, and the moments to keep (the editor removes, never writes, one).
    `base` as in ChatMemoryEdit."""
    facts: Optional[List[Union[FactEdit, str]]] = None
    summary: Optional[str] = None
    moments: Optional[List[str]] = None
    base: Optional[PairingMemoryBase] = None


class ChatCreate(BaseModel):
    template_id: str
    player_id: str = ""                  # "" = the project's only player character
    scenario_id: str = ""                # makes it a scenario chat
    greeting_index: int = 0              # 0 = the card's first message, then its alternate greetings


class ChatTurn(BaseModel):
    """One chat turn (S-4): the player's message, or Another take (`regenerate`) or Continue (`continue_turn`).
    A last line `(( note ))` in `text` joins `direction`; a message that is only a note is a Continue."""
    text: str = ""
    direction: str = ""                  # the player's note for this reply; never saved
    regenerate: bool = False
    continue_turn: bool = False


class SceneRequest(BaseModel):
    """The narrator, Write for me or suggestions (S-5). `direction` steers the piece; `replace` (the
    narrator only) re-rolls a trailing narration."""
    direction: str = ""
    replace: bool = False


class ChatOptionsPatch(BaseModel):
    allow_side_characters: Optional[bool] = None
    style: Optional[str] = None
    suggest_actions: Optional[bool] = None
    guard_user: Optional[bool] = None
    reply_length: Optional[str] = None


class MessageEdit(BaseModel):
    content: str


class SwipeRequest(BaseModel):
    swipe_index: int
