"""A campaign's members: its GM and its players, by jp-auth account (SEVERAL_PLAYERS_PLAN.md S-10, jp-parent D-1).

They matter only when a caller is required (`campaign/auth.py`). The creator becomes GM; the GM adds players, each
playing one of the campaign's player characters, and removes them. A removed member's row stays, marked, so their
next request says so (403) even with a token that is still valid. A campaign with no GM is its project owners' to
run (D-49): every campaign made before members, or while the check was off.
"""
from __future__ import annotations

from typing import List, Optional

from campaign.models import CampaignMember, _now
from campaign.ports import CampaignError, NotFound, Refused, Tenant

KEEP_A_GM = "a campaign keeps a GM"
GM_PLAYS_NONE = "a GM plays no character"
TAKEN = "another member plays that character"
NOT_IN = "that player character doesn't play in this campaign"
NAME_ONE = "a player plays one character: name it"


def _rows(tenant: Tenant, campaign_id: str) -> List[CampaignMember]:
    try:
        return tenant.campaigns.members(campaign_id)
    except CampaignError:
        raise NotFound("campaign not found") from None


def active(rows: List[CampaignMember]) -> List[CampaignMember]:
    return [m for m in rows if m.removed_at is None]


def listing(tenant: Tenant, campaign_id: str) -> List[dict]:
    """The members, removed ones left out."""
    return [m.model_dump(exclude={"campaign_id", "removed_at"}) for m in active(_rows(tenant, campaign_id))]


def put(tenant: Tenant, campaign_id: str, account_id: str, role: str, player_id: Optional[str] = None) -> dict:
    """Make `account_id` the campaign's GM or a player of `player_id`, or change what they are. Refused: a GM with a
    character, a player without one or with one that isn't the campaign's or is another member's, and taking the
    last GM's role away."""
    rows = _rows(tenant, campaign_id)
    camp = tenant.campaigns.load_campaign(campaign_id)
    account_id = (account_id or "").strip()
    if not account_id:
        raise Refused("name the account")
    if role == "gm" and player_id:
        raise Refused(GM_PLAYS_NONE)
    if role == "player":
        if not player_id:
            raise Refused(NAME_ONE)
        if player_id not in (camp.player_ids or [camp.player_id]):
            raise Refused(NOT_IN)
        if any(m.player_id == player_id and m.account_id != account_id for m in active(rows)):
            raise Refused(TAKEN)
    elif role != "gm":
        raise Refused("a member is a gm or a player")
    _keeps_a_gm(rows, account_id, role)
    m = CampaignMember(campaign_id=campaign_id, account_id=account_id, role=role,
                       player_id=player_id if role == "player" else None)
    tenant.campaigns.save_member(m)
    return m.model_dump(exclude={"campaign_id", "removed_at"})


def remove(tenant: Tenant, campaign_id: str, account_id: str) -> dict:
    rows = _rows(tenant, campaign_id)
    me = next((m for m in active(rows) if m.account_id == account_id), None)
    if me is None:
        raise NotFound("not a member of this campaign")
    _keeps_a_gm(rows, account_id, None)
    tenant.campaigns.save_member(me.model_copy(update={"removed_at": _now(), "updated_at": _now()}))
    return {"removed": account_id}


def _keeps_a_gm(rows: List[CampaignMember], account_id: str, role: Optional[str]) -> None:
    gms = [m for m in active(rows) if m.role == "gm"]
    if gms and role != "gm" and [m.account_id for m in gms] == [account_id]:
        raise Refused(KEEP_A_GM)


def made_by(tenant: Tenant, campaign_id: str, account_id: Optional[str]) -> None:
    """The caller who made a campaign (create, branch, a cast import) becomes its GM. No caller (the check is
    off): no row, and the project's owners run it (D-49)."""
    if account_id:
        tenant.campaigns.save_member(CampaignMember(campaign_id=campaign_id, account_id=account_id, role="gm"))


def left(tenant: Tenant, campaign_id: str, player_id: str) -> None:
    """A player character left the campaign: whoever played them is removed with them."""
    for m in active(_rows(tenant, campaign_id)):
        if m.role == "player" and m.player_id == player_id:
            tenant.campaigns.save_member(m.model_copy(update={"removed_at": _now(), "updated_at": _now()}))


def whose(rows: List[CampaignMember], account_id: str, project_role: Optional[str]):
    """(the caller's membership or None, was removed). Owners run a campaign that has no GM (D-49)."""
    mine = next((m for m in rows if m.account_id == account_id), None)
    if mine is not None and mine.removed_at is None:
        return mine, False
    if project_role == "owner" and not any(m.role == "gm" for m in active(rows)):
        return CampaignMember(campaign_id=rows[0].campaign_id if rows else "", account_id=account_id, role="gm"), False
    return None, mine is not None
