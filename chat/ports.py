"""The chat store (WHIMSY_CHAT_PLAN.md D-3, D-4): chat/files.py and chat/pg.py implement it.

Saves name the revision they read; a stale one raises RevisionClash, as campaign commits do.
"""
from __future__ import annotations

from typing import List, Optional, Protocol

from chat.models import Chat, Pairing


class ChatStore(Protocol):
    def create(self, chat: Chat) -> Chat:
        """Store a new chat at revision 1. CampaignError if its id is taken."""
        ...

    def load(self, chat_id: str) -> Optional[Chat]: ...

    def list(self) -> List[Chat]:
        """Newest change first."""
        ...

    def save(self, chat: Chat, expected_revision: int) -> Chat:
        """The chat at the next revision. RevisionClash if it moved on; NotFound if it's gone."""
        ...

    def delete(self, chat_id: str) -> bool:
        """The chat and its own recall rows."""
        ...

    def pairing(self, template_id: str, player_id: str) -> Pairing:
        """The stored pairing, or a new one at revision 0."""
        ...

    def save_pairing(self, pairing: Pairing, expected_revision: int) -> Pairing: ...

    def pairings(self) -> List[Pairing]:
        """Every stored pairing."""
        ...

    def restore_pairing(self, pairing: Pairing) -> Pairing:
        """Store a pairing as it is given (revision kept), for the project file. CampaignError if the project has one for its key."""
        ...

    def delete_pairing(self, template_id: str, player_id: str) -> bool:
        """A pairing and its recall rows (undoing a failed import)."""
        ...

    def drop_template(self, template_id: str) -> int:
        """A deleted template's chats, pairings and their recall rows (companion #87). The number of chats."""
        ...

    def drop_player(self, player_id: str) -> int:
        """A deleted player character's chats, pairings and their recall rows (WHIMSY_FRONTEND_PLAN.md S-4).
        The number of chats."""
        ...

    # Recall rows ({"key", "vector": float32 bytes, "meta": dict}, keys unique per kind), owned by a
    # pairing (models.pair_owner) or a scenario chat (models.chat_owner).
    def recall_rows(self, owner: str, kind: str) -> List[dict]: ...

    def recall_add(self, owner: str, kind: str, rows: List[dict]) -> None: ...

    def recall_drop(self, owner: str, kind: str, keys: List[str]) -> None: ...
