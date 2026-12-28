"""The seams the campaign code talks through (CAMPAIGN_PORT_PLAN.md).

`campaign/pg.py` implements them on Postgres; `campaign/files.py`, on JSON files, is for tests and imports.
When the rest of jp-parent's foundation exists:
- `Catalog.templates` becomes npc_maker's template API (#22).
- `Tenant` comes from a verified token (#14).

The campaign logic never imports `files` directly.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, Generic, List, Optional, Protocol, TypeVar

from campaign.models import (DEFAULT_PROJECT, Campaign, CampaignMember, Draft, Event, PlayerCharacter, Scenario, Template,
                             World, WorldState)

T = TypeVar("T")


@dataclass
class CampaignCopy:
    """Everything a campaign is, apart from caches (recall) and open drafts."""
    campaign: Campaign
    state: WorldState
    events: List[Event]
    checkpoints: Dict[int, WorldState]
    pins: Dict[int, str] = field(default_factory=dict)


class CampaignError(Exception):
    pass


class RevisionClash(CampaignError):
    """The campaign moved on since the caller read it."""


class StoreUnavailable(Exception):
    """The store can't be reached right now. Not a CampaignError: nothing is wrong with the request, and
    whoever turns those into "refused" must not catch this."""


class NotFound(CampaignError):
    """A campaign, world, scenario, player character or member that isn't there."""


class Refused(CampaignError):
    """A request that doesn't make sense; the message says why, for the player."""


class SummaryMoved(CampaignError):
    """A memory edit over a summary written since the editor loaded it (409, companion #75)."""


class NoPlayer(CampaignError):
    """A chat with no player character named, in a project without exactly one (409, as companion's)."""


DRAFT_OPEN = "Approve or reject the open draft first."


class Collection(Protocol, Generic[T]):
    """Records of one kind in a project, by id."""

    def get(self, item_id: str) -> Optional[T]: ...

    def list(self) -> List[T]: ...

    def save(self, item: T) -> T: ...

    def delete(self, item_id: str) -> bool: ...


class Catalog(Protocol):
    """What campaigns are made from. `templates` is a project's characters: its own records, or npc_maker's
    NPCs once the project is moved there (`campaign/npc_templates.py`, NPC_MAKER_TEMPLATES_PLAN.md)."""
    templates: Collection[Template]
    players: Collection[PlayerCharacter]
    worlds: Collection[World]
    scenarios: Collection[Scenario]


class CampaignStore(Protocol):
    """Campaigns, their state by revision, and their append-only event log.

    A commit stores a turn's events and the state after them as one new revision, and raises
    `RevisionClash` when the campaign isn't at `expected_revision` any more. Checkpoints keep
    the state of past revisions. A rollback is a commit that brings back an old state; the
    events between stay in the log, left out of the timeline. A branch starts a new campaign
    from a past revision."""

    def create(self, campaign: Campaign, state: WorldState,
               events: Optional[List[Event]] = None) -> WorldState: ...

    def load_campaign(self, campaign_id: str) -> Optional[Campaign]: ...

    def load_state(self, campaign_id: str) -> Optional[WorldState]: ...

    def list_campaigns(self) -> List[Campaign]: ...

    def save_campaign(self, campaign: Campaign) -> None: ...

    def delete(self, campaign_id: str) -> bool: ...

    # `place`: the campaign's world_id and scenario_id from this commit on, stored with it (a move, WORLD_ERAS_PLAN.md S-8).
    def commit(self, campaign_id: str, events: List[Event], state: WorldState,
               expected_revision: int, place: Optional[Dict[str, str]] = None) -> WorldState: ...

    def read_events(self, campaign_id: str, upto_revision: Optional[int] = None) -> List[Event]: ...

    def read_timeline(self, campaign_id: str) -> List[Event]: ...

    def checkpoint(self, campaign_id: str, label: str = "") -> int: ...

    def checkpoint_list(self, campaign_id: str) -> List[dict]: ...

    def load_checkpoint(self, campaign_id: str, revision: int) -> Optional[WorldState]: ...

    def rollback(self, campaign_id: str, to_revision: int, expected_revision: int) -> WorldState: ...

    def branch(self, campaign_id: str, to_revision: int, new: Campaign) -> WorldState: ...

    # A campaign written whole, as it was elsewhere (a project file's import, S-24): its campaign,
    # state, every event and the checkpoints kept. CampaignError if its id is taken here.
    def restore(self, copy: "CampaignCopy") -> None: ...

    # Recall (WHIMSY_PARITY_PLAN.md D-5): a campaign's embedded pieces, gone with the campaign.
    # A row is {"key", "vector": float32 bytes, "meta": dict}; keys are unique per kind.
    def recall_rows(self, campaign_id: str, kind: str) -> List[dict]: ...

    def recall_add(self, campaign_id: str, kind: str, rows: List[dict]) -> None: ...

    def recall_drop(self, campaign_id: str, kind: str, keys: List[str]) -> None: ...

    # Drafts (#34): at most one per campaign, kept until approved or rejected, and gone with
    # their campaign. Rollback and branch leave them alone. Saving a draft while another is
    # open is Refused; saving the same draft again replaces it.
    def save_draft(self, draft: Draft) -> Draft: ...

    def load_draft(self, campaign_id: str, draft_id: str) -> Optional[Draft]: ...

    def list_drafts(self, campaign_id: str) -> List[Draft]: ...

    def delete_draft(self, campaign_id: str, draft_id: str) -> bool: ...

    # Members (SEVERAL_PLAYERS_PLAN.md S-10): a campaign's GM and players by account, removed ones included, gone
    # with their campaign. Saving replaces the account's row. CampaignError when the campaign isn't there.
    def members(self, campaign_id: str) -> List[CampaignMember]: ...

    def save_member(self, member: CampaignMember) -> CampaignMember: ...


class Model(Protocol):
    """The text model a turn runs on. services/kobold.py's KoboldClient is one as it is."""

    def chat_generate_stream(self, messages: List[dict], params: dict) -> AsyncIterator[str]: ...

    async def generate_answer(self, prompt: str, params: dict) -> str: ...

    async def generate_answer_full(self, prompt: str, params: dict) -> tuple[str, bool]:
        """The answer, and whether it hit `max_length`."""
        ...


@dataclass
class Tenant:
    """One project's view: who is acting, and the stores for that project."""
    project_id: str
    catalog: Catalog
    campaigns: CampaignStore
    user_id: str = ""
    chats: Any = None                    # chat.ports.ChatStore (WHIMSY_CHAT_PLAN.md D-3)


def undone(events: List[Event]) -> set:
    """Revisions a rollback undid."""
    out: set = set()
    for ev in events:
        if ev.type == "rolled_back":
            to = int(ev.payload.get("to_revision", ev.revision))
            out |= set(range(to + 1, ev.revision))
    return out


def timeline(events: List[Event]) -> List[Event]:
    """The events that still stand: without those a rollback undid."""
    gone = undone(events)
    return [ev for ev in events if ev.revision not in gone]


__all__ = ["CampaignError", "RevisionClash", "NotFound", "Refused", "SummaryMoved", "StoreUnavailable", "Collection", "Catalog", "CampaignStore", "Model", "Tenant",
           "undone", "timeline", "DEFAULT_PROJECT"]
