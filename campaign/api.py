"""The campaign API: `/api/v1/projects/{project_id}/…` (port phase 5a, jp-parent#13).

Conventions from jp-parent#13:
- REST/JSON under `/api/v1`, additive only within v1.
- `project_id` in the path (#11).
- Errors are `application/problem+json` (RFC 9457) with a stable `type`:

      urn:narrative-engine:problem:not-found         404
      urn:narrative-engine:problem:refused           400
      urn:narrative-engine:problem:revision-clash    409
      urn:narrative-engine:problem:no-player         409  (a chat needs a player character named)
      urn:narrative-engine:problem:summary-moved     409  (a memory edit over a newer summary)
      urn:narrative-engine:problem:invalid-request   422
      urn:narrative-engine:problem:store-unavailable 503

- Lists are cursor-paged: `?limit=&cursor=` → `{"items": [...], "next_cursor": str | null}`.
- A turn streams SSE: `text` events ({"delta"}), then one `done` or `error`. A comment line
  keeps a quiet stream open. A `retry` event ({"copied"} or {"empty"}) means the text so far played an earlier
  turn again, or said nothing, and is thrown away: the `text` events after it start the reply again (Whimsy
  #163). A few copied sentences send no `retry`: they streamed, and `done` has the text without them. With
  `changes_after`, `done` comes as soon as the turn is stored (`pending` true, no changes yet) and
  an `update` follows with what the turn changed (Whimsy #126).
- The spec is committed as `openapi/v1.json`; `campaign/tests/test_api.py` fails when it
  drifts from the code (regenerate with `python -m campaign.api > openapi/v1.json`).

Like `rhapsode/api.py`, the router imports nothing from the app. Everything it needs arrives in
`CampaignDeps`, so the app decides where data lives, which model runs, and (later) who may
act in a project: `tenant(project_id)` is where a Bearer token gets checked (#14). Today every
project is open, as the app is single-user.
"""

import asyncio
import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, List, Optional, Type

from bifrost.hub import Hub, HubError, sources_from
from fastapi import APIRouter, Body, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from campaign import layers, narrator, service
from campaign.jobs import MemoryJobs
from campaign.adventure import KEY as PACK_TAG
from campaign.hub_out import KEY as HUB_TAG
from campaign.models import (AssistRequest, WriteRequest, BranchRequest, CampaignCreate, CampaignPlayerAdd, MemberPut, CastChange, CheckpointRequest, DraftApproval, DriftRequest, EventMarkRequest, GmNarration, HubAddRequest, HubItemRequest, HubMark, HubUpdateRequest, MoveRequest, MovesRequest, PlayerCharacter,
                             PackRequest, RebuildRequest, RollbackRequest, CampaignOptionsRequest, Scenario, SummaryRestoreRequest, SceneChange, Template, TurnAction, TurnRequest, World)
from campaign.ports import (DRAFT_OPEN, CampaignError, Model, NoPlayer, NotFound, Refused, RevisionClash, StoreUnavailable,
                            SummaryMoved, Tenant)

PREFIX = "/api/v1/projects/{project_id}"
PAGE_DEFAULT, PAGE_MAX = 50, 200
KEEPALIVE_S = 10.0
PROBLEM = "urn:narrative-engine:problem:"


@dataclass
class CampaignDeps:
    """What the router needs from the app hosting it."""
    tenant: Callable[[str], Tenant]                       # project id -> its stores (the auth seam)
    model: Callable[[], Model]
    context_tokens: Callable[[], Awaitable[int]]
    jobs: MemoryJobs = field(default_factory=MemoryJobs)
    before_turn: Optional[Callable[[], Awaitable[None]]] = None   # e.g. the app's other jobs step aside
    # {store: {up}, model: {online, model, context}} for GET /api/v1/health; None = not known
    health: Optional[Callable[[], Awaitable[dict]]] = None
    # The caller check (campaign/auth.py, S-9): None = NE_REQUIRE_CALLER and NE_AUTH_JWKS_URL decide. Tests give a
    # verifier of their own keys.
    verify: Optional[Callable[[str], Awaitable[Any]]] = None
    require_caller: Optional[bool] = None
    # The content hubs people may add from (campaign/hub_in.py): None = HUB_SOURCES decides.
    hub: Optional[Hub] = None


async def context_for(deps: CampaignDeps, project_id: str) -> int:
    """The window a project's prompts are budgeted against: the app's, or the project's
    `context_limit` (chat settings) when that is lower (WHIMSY_FRONTEND_PLAN.md D-2)."""
    window = await deps.context_tokens()
    found = deps.tenant(project_id).catalog.chat_settings.get("chat")
    limit = found.context_limit if found is not None else 0
    return min(window, limit) if limit else window


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------
def problem(status: int, code: str, title: str, detail: str = "", **extra: Any) -> JSONResponse:
    body = {"type": PROBLEM + code, "title": title, "status": status, **({"detail": detail} if detail else {}), **extra}
    return JSONResponse(body, status_code=status, media_type="application/problem+json")


def install(app: FastAPI) -> None:
    """Problem responses for the campaign errors, and for invalid requests under /api/v1; the caller's token
    kept for the request (`auth_context.Caller`)."""
    from campaign.auth_context import Caller
    app.add_middleware(Caller)

    from campaign.auth import STATUS, AuthProblem

    @app.exception_handler(AuthProblem)
    async def _auth(request: Request, exc: AuthProblem):
        status, title = STATUS[exc.code]
        out = problem(status, exc.code, title, str(exc))
        out.headers["Cache-Control"] = "no-store"
        if status == 401:
            out.headers["WWW-Authenticate"] = "Bearer"
        return out

    @app.exception_handler(NotFound)
    async def _not_found(request: Request, exc: NotFound):
        return problem(404, "not-found", "Not found", str(exc))

    @app.exception_handler(RevisionClash)
    async def _clash(request: Request, exc: RevisionClash):
        return problem(409, "revision-clash", "The campaign moved on", str(exc))

    @app.exception_handler(NoPlayer)
    async def _no_player(request: Request, exc: NoPlayer):
        return problem(409, "no-player", "Choose a player character", str(exc))

    @app.exception_handler(SummaryMoved)
    async def _summary_moved(request: Request, exc: SummaryMoved):
        return problem(409, "summary-moved", "The summary changed", str(exc))

    from campaign.npcmaker import Denied

    @app.exception_handler(Denied)
    async def _denied(request: Request, exc: Denied):
        if exc.status == 401:
            return problem(401, "unauthenticated", "Sign in", str(exc))
        return problem(403, "forbidden", "Not allowed", str(exc))

    @app.exception_handler(Refused)
    async def _refused(request: Request, exc: Refused):
        return problem(400, "refused", "Not allowed", str(exc))

    @app.exception_handler(CampaignError)
    async def _other(request: Request, exc: CampaignError):
        return problem(400, "refused", "Not allowed", str(exc))

    @app.exception_handler(HubError)
    async def _hub(request: Request, exc: HubError):
        status = {"not-found": 404, "unavailable": 503}.get(exc.code, 400)
        return problem(status, f"hub-{exc.code}", "The content hub", exc.detail)

    @app.exception_handler(StoreUnavailable)
    async def _down(request: Request, exc: StoreUnavailable):
        return problem(503, "store-unavailable", "Campaigns are unavailable", str(exc))

    previous = app.exception_handlers.get(RequestValidationError)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/v1/"):
            errors = [{"loc": list(e.get("loc", [])), "msg": e.get("msg", "")} for e in exc.errors()]
            return problem(422, "invalid-request", "Invalid request", errors=errors)
        if previous is not None:
            return await previous(request, exc)
        from fastapi.exception_handlers import request_validation_exception_handler
        return await request_validation_exception_handler(request, exc)


# --------------------------------------------------------------------------
# Lists
# --------------------------------------------------------------------------
class Page(BaseModel):
    items: List[dict]
    next_cursor: Optional[str] = None


def page(items: list, limit: int, cursor: Optional[str]) -> dict:
    """Items in id order after `cursor` (the last id of the previous page)."""
    items = sorted(items, key=lambda x: x.id)
    if cursor:
        items = [x for x in items if x.id > cursor]
    shown = items[:limit]
    more = len(items) > limit
    return {"items": [x.model_dump() for x in shown], "next_cursor": shown[-1].id if more and shown else None}


# --------------------------------------------------------------------------
# SSE
# --------------------------------------------------------------------------
def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def turn_stream(events: AsyncIterator[dict], keepalive: float = KEEPALIVE_S,
                      player: Optional[Callable[[dict], dict]] = None, live_text: bool = True,
                      general: str = "") -> AsyncIterator[str]:
    """service.turn's items as SSE. A quiet stretch (the prompt before the first token, the
    guard and extraction after the last) sends a comment line, so a proxy or client doesn't
    close the stream as idle; Whimsy lost finished turns to exactly that.

    `player`: the stream for a player who isn't the author (#35, PLAYER_VIEW_PLAN.md D-7, D-8). It is given
    the `done` item and returns the player's. `retry` is sent as {}, `update` not at all, and an error only
    in words a player may read (`service.player_error`), a failure of `player` itself included.
    `live_text=False` sends no `text` deltas: a turn's raw tokens still hold what the engine removes after
    (lines for held members and held-back newcomers, the guard's cuts), so a player's turn has its text only
    in `done` (D-17). `general`: the player's words for any other failure (default the turn's)."""
    general = general or service.PLAYER_ERROR
    it = events.__aiter__()
    pending = asyncio.ensure_future(it.__anext__())
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=keepalive)
            if not done:
                yield ": keep-alive\n\n"
                continue
            try:
                item = pending.result()
            except StopAsyncIteration:
                return
            except (CampaignError, StoreUnavailable) as exc:
                msg = str(exc)
                yield sse("error", {"error": service.player_error(msg, general) if player else msg})
                return
            except Exception:
                if not player:
                    raise
                yield sse("error", {"error": general})
                return
            if "token" in item:
                if live_text:
                    yield sse("text", {"delta": item["token"]})
            elif "retry" in item:
                if live_text:
                    yield sse("retry", {} if player else item["retry"])
            elif "update" in item:
                if not player:
                    yield sse("update", item)
            elif "error" in item:
                yield sse("error", {"error": service.player_error(str(item["error"]), general)} if player else item)
                return
            else:
                if player:
                    try:
                        item = player(item)
                    except Exception:
                        yield sse("error", {"error": general})
                        return
                yield sse("done", item)
            pending = asyncio.ensure_future(it.__anext__())
    finally:
        if not pending.done():
            pending.cancel()


class TemplatesSource(BaseModel):
    source: str
    moved: int
    left: int


class MovedTemplate(BaseModel):
    template_id: str
    npc_id: Optional[str] = None
    name: str


class TemplateNpc(BaseModel):
    template_id: str
    npc_id: Optional[str] = None


class FailedTemplate(BaseModel):
    template_id: str
    name: str
    reason: str


class TemplatesMoved(BaseModel):
    dry_run: bool
    moved: List[MovedTemplate]
    failed: List[FailedTemplate]
    switched: bool
    source: str


# --------------------------------------------------------------------------
# The router
# --------------------------------------------------------------------------
def build_router(deps: CampaignDeps) -> APIRouter:
    from campaign import auth, members

    def campaign_members(project_id: str, campaign_id: str):
        return deps.tenant(project_id).campaigns.members(campaign_id)
    r = APIRouter(prefix=PREFIX, tags=["campaigns"],
                  dependencies=[Depends(auth.checker(deps.verify, deps.require_caller, campaign_members))])

    def made_by(t, campaign_id: str) -> None:
        c = auth.caller()
        members.made_by(t, campaign_id, c.account_id if c else None)

    # --- the catalog: templates, players, worlds, scenarios ------------------------
    def catalog_routes(path: str, kind: str, cls: Type[BaseModel], collection: str, delete=None,
                       keep: tuple = (), newer: tuple = (), check=None) -> None:
        """`keep`: fields only their own routes change (a scenario's `pack`, through …/pack): a POST can't set
        them and a PUT leaves them as they are. A PUT also keeps an item's import tag (`extra["adventure_pack"]`),
        and its hub mark (`extra["hub"]`, content hub D-6),
        so an editor that doesn't send `extra` back can't take an item out of its adventure pack. `newer`: fields
        a PUT keeps when it doesn't send them, since a client from before they existed can't know it drops them.
        `check(tenant, item)` refuses an item that can't be saved as it is."""
        coll = lambda project_id: getattr(deps.tenant(project_id).catalog, collection)   # noqa: E731

        def get_or_404(project_id: str, item_id: str):
            item = coll(project_id).get(item_id)
            if item is None:
                raise NotFound(f"{kind} not found")
            return item

        async def list_items(project_id: str, limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
                             cursor: Optional[str] = None) -> Page:
            return page(coll(project_id).list(), limit, cursor)

        async def create_item(project_id: str, body: cls):        # type: ignore[valid-type]
            item = cls.model_validate({**body.model_dump(exclude={"id", "created_at", "updated_at", *keep}),
                                       "project_id": project_id})
            if check:
                check(deps.tenant(project_id), item)
            return coll(project_id).save(item).model_dump()

        async def get_item(project_id: str, item_id: str):
            return get_or_404(project_id, item_id).model_dump()

        async def replace_item(project_id: str, item_id: str, body: cls):   # type: ignore[valid-type]
            old = get_or_404(project_id, item_id)
            kept = {k: getattr(old, k) for k in (*keep, *(n for n in newer if n not in body.model_fields_set))}
            tags = {k: old.extra[k] for k in (PACK_TAG, HUB_TAG) if k in (old.extra or {})}
            if tags:
                kept["extra"] = {**(body.extra or {}), **tags}
            item = cls.model_validate({**body.model_dump(exclude={"created_at"}), **kept, "id": item_id,
                                       "project_id": project_id, "created_at": old.created_at,
                                       "updated_at": service.now()})
            if check:
                check(deps.tenant(project_id), item)
            return coll(project_id).save(item).model_dump()

        async def delete_item(project_id: str, item_id: str):
            get_or_404(project_id, item_id)
            ok = delete(deps.tenant(project_id), item_id) if delete else coll(project_id).delete(item_id)
            return {"ok": bool(ok)}

        for fn, verb, sub, status in ((list_items, "get", "", 200), (create_item, "post", "", 201),
                                      (get_item, "get", "/{item_id}", 200), (replace_item, "put", "/{item_id}", 200),
                                      (delete_item, "delete", "/{item_id}", 200)):
            name = f"{fn.__name__.split('_')[0]}_{kind.replace(' ', '_')}"
            r.add_api_route(path + sub, fn, methods=[verb.upper()], name=name, operation_id=name,
                            status_code=status, response_model=Page if fn is list_items else None)

    # --- characters from npc_maker (NPC_MAKER_TEMPLATES_PLAN.md S-5); before /templates/{item_id} ---------
    @r.get("/templates/source", operation_id="templates_source", response_model=TemplatesSource,
           tags=["templates"])
    async def templates_source(project_id: str):
        """Where the project's characters live (`local`, or `npc_maker`), how many are linked to an NPC there
        (`moved`) and how many aren't (`left`)."""
        from campaign import npc_templates
        return npc_templates.source_of(deps.tenant(project_id).catalog.templates)

    @r.get("/templates/{item_id}/npc", operation_id="template_npc", response_model=TemplateNpc, tags=["templates"])
    async def template_npc(project_id: str, item_id: str):
        """The NPC in npc_maker this template is (`npc_id`), for a client that calls npc_maker itself, such as for a
        portrait job; null when the project's characters are local. A moved template's NPC has another id."""
        from campaign import npc_templates
        templates = deps.tenant(project_id).catalog.templates
        if templates.get(item_id) is None:
            raise NotFound("template not found")
        return {"template_id": item_id, "npc_id": npc_templates.npc_of(templates, item_id)}

    @r.post("/templates/move-to-npc-maker", operation_id="move_templates_to_npc_maker", response_model=TemplatesMoved,
            tags=["templates"])
    async def move_templates(project_id: str, dry_run: bool = False):
        """Copy each character not in npc_maker yet there, with its portrait, keeping its id, then switch the
        project to npc_maker if none failed. Needs an owner's or editor's token (forwarded to npc_maker). Run
        again, it moves only what's left. `dry_run`: what would move, nothing written."""
        from campaign import npc_templates
        return await asyncio.to_thread(npc_templates.move, deps.tenant(project_id).catalog.templates, dry_run)

    catalog_routes("/templates", "template", Template, "templates", service.delete_template)
    catalog_routes("/players", "player", PlayerCharacter, "players", service.delete_player,
                   newer=("template_id",))
    catalog_routes("/worlds", "world", World, "worlds", service.delete_world,
                   newer=("kind", "builds_on", "starts", "ends", "timeline", "writing_style", "writing_style_off"), check=layers.check)
    catalog_routes("/scenarios", "scenario", Scenario, "scenarios", keep=("pack",),
                   newer=("rules", "narrator_guidance", "leaves_out", "story", "starts_on", "timeline",
                          "writing_style", "writing_style_off"))

    # --- campaigns ----------------------------------------------------------------
    @r.get("/campaigns", response_model=Page, operation_id="list_campaigns")
    async def list_campaigns(project_id: str, limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
                             cursor: Optional[str] = None):
        t, c = deps.tenant(project_id), auth.caller()
        found = t.campaigns.list_campaigns()
        if c is not None:                                  # the caller's own campaigns (D-50)
            found = [x for x in found if members.whose(t.campaigns.members(x.id), c.account_id, c.project_role)[0]]
        return page(found, limit, cursor)

    @r.post("/campaigns", status_code=201, operation_id="create_campaign")
    async def create_campaign(project_id: str, body: CampaignCreate):
        """A new campaign at revision 1, from a world, a player character and optionally a
        scenario (its starting state, cast and opening scene)."""
        t = deps.tenant(project_id)
        p = service.start(t, body.world_id, body.player_id or (body.player_ids[0] if body.player_ids else ""),
                          body.scenario_id, body.name, body.player_ids)
        made_by(t, p.campaign.id)
        return service.view(t, p.campaign.id)

    @r.post("/campaigns/{campaign_id}/players", operation_id="add_campaign_player")
    async def add_campaign_player(project_id: str, campaign_id: str, body: CampaignPlayerAdd):
        """A player character joins the campaign, present in the scene; one who left comes back (#6)."""
        return service.add_player(deps.tenant(project_id), campaign_id, body.player_id, body.revision)

    @r.delete("/campaigns/{campaign_id}/players/{player_id}", operation_id="remove_campaign_player")
    async def remove_campaign_player(project_id: str, campaign_id: str, player_id: str,
                                     revision: Optional[int] = None):
        """A player character leaves the campaign, keeping their history; the first player can't (#6)."""
        t = deps.tenant(project_id)
        out = service.remove_player(t, campaign_id, player_id, revision)
        members.left(t, campaign_id, player_id)            # whoever played them goes with them
        return out

    # --- members (S-10): who runs and who plays the campaign, by jp-auth account ---------
    @r.get("/campaigns/{campaign_id}/members", operation_id="list_campaign_members")
    async def list_campaign_members(project_id: str, campaign_id: str):
        """The campaign's GM and players (`account_id`, `role`, `player_id`). Without any GM, the project's
        owners run it."""
        return {"items": members.listing(deps.tenant(project_id), campaign_id)}

    @r.put("/campaigns/{campaign_id}/members/{account_id}", operation_id="set_campaign_member")
    async def set_campaign_member(project_id: str, campaign_id: str, account_id: str, body: MemberPut):
        """Make an account the campaign's GM, or a player of one of its player characters (one account each)."""
        return members.put(deps.tenant(project_id), campaign_id, account_id, body.role, body.player_id)

    @r.delete("/campaigns/{campaign_id}/members/{account_id}", operation_id="remove_campaign_member")
    async def remove_campaign_member(project_id: str, campaign_id: str, account_id: str):
        """The account is no longer in the campaign, at once: their next request is refused, even with a token
        that is still valid. The last GM can't be removed."""
        return members.remove(deps.tenant(project_id), campaign_id, account_id)

    @r.get("/campaigns/{campaign_id}", operation_id="get_campaign")
    async def get_campaign(project_id: str, campaign_id: str):
        """The player's view: the campaign, its state without hidden ids, the story so far."""
        return service.view(deps.tenant(project_id), campaign_id)

    @r.get("/campaigns/{campaign_id}/player-view", operation_id="campaign_player_view")
    async def campaign_player_view(project_id: str, campaign_id: str, player_id: str = ""):
        """What a player who isn't the campaign's author may see (#35): the campaign and world names, the
        scene, the present and nearby cast (name, presence, portrait), the player character without their
        secrets, the facts they know, the inventory, the story so far and the built-in scene buttons.
        `GET …/campaigns/{id}` is the author's and the GM's view."""
        return service.player_view(deps.tenant(project_id), campaign_id, auth.own_player(player_id))

    @r.get("/campaigns/{campaign_id}/story", operation_id="campaign_story")
    async def campaign_story(project_id: str, campaign_id: str, secrets: bool = False, player_id: str = ""):
        """What the storyteller has revealed: `told`, a line for each beat the story has told, oldest first, and
        `complete`, the circles that have closed, whole. Never what is planned, unless `secrets` (the GM's and
        the author's), which adds every circle."""
        return service.story_told(deps.tenant(project_id), campaign_id, secrets, auth.own_player(player_id))

    @r.get("/campaigns/{campaign_id}/timeline", operation_id="campaign_timeline")
    async def campaign_timeline(project_id: str, campaign_id: str, secrets: bool = False, player_id: str = ""):
        """What has happened in the campaign's era: `on` (its day), and the `events` whose day has passed and that the
        player's character may know, oldest first, each with its `status` and how it went. `coming` has only those
        the character was told of beforehand (in its `access`); nothing says that there are more, unless `secrets`
        (the GM's and the author's), which gives every one in `events`."""
        return service.timeline(deps.tenant(project_id), campaign_id, secrets, auth.own_player(player_id))

    @r.put("/campaigns/{campaign_id}/timeline/{event_id}", operation_id="mark_event")
    async def mark_event(project_id: str, campaign_id: str, event_id: str, body: EventMarkRequest,
                         secrets: bool = False):
        """Set what became of an event: `happened`, `changed` or `prevented`, with a note, or "" to take the mark
        away. One whose day hasn't come is 404 without `secrets`."""
        return service.mark_event(deps.tenant(project_id), campaign_id, event_id, body, secrets)

    @r.delete("/campaigns/{campaign_id}", operation_id="delete_campaign")
    async def delete_campaign(project_id: str, campaign_id: str):
        t = deps.tenant(project_id)
        if t.campaigns.load_campaign(campaign_id) is None:
            raise NotFound("campaign not found")
        return {"ok": t.campaigns.delete(campaign_id)}

    @r.get("/campaigns/{campaign_id}/debug", operation_id="debug_campaign")
    async def debug_campaign(project_id: str, campaign_id: str):
        """A GM's debug view, not player-safe (D-10): the raw state, members' notes, scene records,
        the story summaries, and the last turn: its raw reply, lore and changes, and its prompt by
        layer, rebuilt from the state before it. Nothing is stored and no model is called."""
        return service.debug(deps.tenant(project_id), campaign_id, await context_for(deps, project_id))

    @r.post("/campaigns/{campaign_id}/preview", operation_id="preview_turn")
    async def preview_turn(project_id: str, campaign_id: str, body: TurnRequest):
        """The turn's prompt by layer, the lore it retrieved and for whom, and the budget.
        Nothing is stored and no model is called: the GM's debug view."""
        return service.preview(deps.tenant(project_id), campaign_id, body.input, body.direction,
                               await context_for(deps, project_id), body.mode, body.to,
                               [a.model_dump() for a in body.actions])

    @r.post("/campaigns/{campaign_id}/turn", operation_id="play_turn",
            responses={200: {"content": {"text/event-stream": {}},
                             "description": "SSE: `text` events ({delta}), then `done` or `error`; a "
                                            "`retry` restarts the text; with `changes_after`, an "
                                            "`update` follows `done`"}})
    async def play_turn(project_id: str, campaign_id: str, body: TurnRequest):
        """One turn: the player's action, then the narration, streamed. With `draft`, the turn is
        kept for the GM to approve, edit or reject, and `done` describes the draft (#34)."""
        t = deps.tenant(project_id)
        body.player_id = auth.own_player(body.player_id)
        if body.to:
            await service.settle(t, campaign_id)           # the last turn's late changes may move the cast
        parts = service.load(t, campaign_id)               # 404 before the stream starts
        state = parts.state
        if body.view not in ("", "player"):
            raise Refused('view is "" or "player"')
        if body.view == "player" and (body.draft or body.retake):
            raise Refused("drafts and Another take are the GM's, not for the player's view")
        if body.plan is not None and not body.draft:
            raise Refused("a plan goes with a draft")
        if body.view == "player":
            viewer_pc, _ = service.viewer(parts, body.player_id)      # 400 with several and none named, 404
            if any(a.player_id != viewer_pc.id for a in body.actions):
                raise Refused("a player acts only for their own character")
        if body.player_id and not body.actions and (body.input or "").strip():
            # One player's own move, with several players: their action (D-12).
            service.viewer(parts, body.player_id)
            if len(parts.players) > 1:
                body.actions, body.input = [TurnAction(player_id=body.player_id, text=body.input)], ""
        acts = []
        if body.actions:
            body.input, acts = service.turn_actions(parts, [a.model_dump() for a in body.actions], body.input)
        text, note = narrator.split_ooc(body.input or "")
        if body.retake:
            if body.draft:
                raise Refused("Another take isn't for drafts: reject the draft and play the turn again")
            again = service.retake_base(t, campaign_id)    # 400 or 409 before the stream
            if body.to:                                    # judged on the scene the take is written from
                service.turn_voice(again.base, body.mode, "", to=body.to, known=parts.templates)
        elif not text.strip() and not note and not body.direction.strip() and not body.mode:
            raise Refused("say what you do, or leave a (( note ))")
        else:
            try:
                service.turn_voice(state, body.mode, text, to=body.to, known=parts.templates)   # 400 before the stream
            except Refused:
                if body.view == "player" and body.to:      # why is the GM's to know (held, no template, who is where)
                    raise Refused(service.CANT_ANSWER) from None
                raise
        if body.draft and service.open_draft(t, campaign_id) is not None:
            raise Refused(DRAFT_OPEN)                     # 400 before the stream starts
        if deps.before_turn is not None:
            await deps.before_turn()
        if body.draft:
            events = service.draft_turn(t, deps.model(), campaign_id, body.input, body.direction,
                                        await context_for(deps, project_id), jobs=deps.jobs, mode=body.mode,
                                        to=body.to, actions=acts, plan=body.plan)
        else:
            events = service.turn(t, deps.model(), campaign_id, body.input, body.direction,
                                  await context_for(deps, project_id), jobs=deps.jobs, mode=body.mode,
                                  changes_after=body.changes_after, retake=body.retake, to=body.to, actions=acts)
        player = None
        if body.view == "player":
            def player(done: dict) -> dict:
                return service.player_done(done, service.load(t, campaign_id), body.player_id)
        return StreamingResponse(turn_stream(events, player=player, live_text=player is None),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @r.post("/campaigns/{campaign_id}/narration", operation_id="gm_narration")
    async def gm_narration(project_id: str, campaign_id: str, body: GmNarration):
        """Narration the GM writes, committed as a turn (`source: "gm"`). Never the player's words.
        With `extract`, the engine also works out what else it changed. A turn's `done` body."""
        return await service.gm_narration(deps.tenant(project_id), deps.model(), campaign_id,
                                          [x.model_dump() for x in body.segments], body.extract,
                                          await context_for(deps, project_id), jobs=deps.jobs)

    # --- help for the player (#33) ---------------------------------------------------
    @r.post("/campaigns/{campaign_id}/assist", operation_id="assist_player")
    async def assist_player(project_id: str, campaign_id: str, body: AssistRequest):
        """Write for me (`write`: the player character's next move, within what they let the AI write,
        never sent) or `suggest` (3 short next moves). From the player's view only; nothing is
        stored. Refused while a turn for the campaign is being written."""
        t = deps.tenant(project_id)
        if deps.before_turn is not None:
            await deps.before_turn()
        return await service.assist(t, deps.model(), campaign_id, body.kind, body.input, jobs=deps.jobs,
                                    player_id=auth.own_player(body.player_id))

    @r.post("/campaigns/{campaign_id}/write", operation_id="write_for_me",
            responses={200: {"content": {"text/event-stream": {}},
                             "description": "SSE: `text` events ({delta}), then `done` ({text}: keep this, "
                                            "not what streamed) or `error`; a `retry` ({echo}) clears what "
                                            "streamed and the text starts again"}})
    async def write_for_me(project_id: str, campaign_id: str, body: WriteRequest):
        """Write for me, streamed: the player character's next move, within what they let the AI write,
        for the composer; never sent or stored. Refused before the stream while a turn for the campaign
        is being written, or when the player lets the AI write none of their actions, words and
        thoughts. `assist` with `kind: write` gives the same as one answer."""
        t = deps.tenant(project_id)
        body.player_id = auth.own_player(body.player_id)
        if body.view not in ("", "player"):
            raise Refused('view is "" or "player"')
        p = service.assist_parts(t, campaign_id, "write", body.player_id)    # 404, 400 before the stream
        if deps.before_turn is not None:
            await deps.before_turn()
        player = (lambda done: done) if body.view == "player" else None     # its text is the player's own move
        return StreamingResponse(turn_stream(service.write_stream(t, deps.model(), p, body.input, jobs=deps.jobs,
                                                                  player_id=body.player_id),
                                             player=player, general=service.WRITE_PLAYER_ERROR),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @r.get("/campaigns/{campaign_id}/recap", operation_id="recap_campaign")
    async def recap_campaign(project_id: str, campaign_id: str, through_seq: Optional[int] = Query(None, ge=0),
                             player_id: str = ""):
        """The story as the player saw it, through `through_seq` (default: all), in at most 300 words,
        made only from what the player saw. Cached by what it was made from."""
        if deps.before_turn is not None:
            await deps.before_turn()
        return await service.recap(deps.tenant(project_id), deps.model(), campaign_id, through_seq, jobs=deps.jobs,
                                   player_id=auth.own_player(player_id))

    # --- drafts (#34) ----------------------------------------------------------------
    @r.post("/campaigns/{campaign_id}/moves", operation_id="offer_moves")
    async def offer_moves(project_id: str, campaign_id: str, body: MovesRequest):
        """Three one-line things that could happen next, for the GM only: `{moves: [{id, text, refused, doubt}],
        checked, revision}`. A `refused` one can't be used and says why; a `doubt` is Fortuna's, and the GM
        may pick it anyway. `checked` is false when Fortuna couldn't be asked. The picked one's text is the `direction` of
        a draft turn. Nothing is stored; refused while a turn is being written or a draft is open."""
        t = deps.tenant(project_id)
        if deps.before_turn is not None:
            await deps.before_turn()
        return await service.offer_moves(t, deps.model(), campaign_id, body.input, body.direction,
                                         await context_for(deps, project_id), jobs=deps.jobs)

    @r.get("/campaigns/{campaign_id}/drafts", operation_id="list_drafts")
    async def list_drafts(project_id: str, campaign_id: str):
        """The campaign's open draft, if any (there is at most one)."""
        t = deps.tenant(project_id)
        state = service.load(t, campaign_id).state
        return {"items": [service.draft_view(t, d, state.state_revision) for d in t.campaigns.list_drafts(campaign_id)]}

    @r.get("/campaigns/{campaign_id}/drafts/{draft_id}", operation_id="get_draft")
    async def get_draft(project_id: str, campaign_id: str, draft_id: str):
        t = deps.tenant(project_id)
        service.load(t, campaign_id)
        d = t.campaigns.load_draft(campaign_id, draft_id)
        if d is None:
            raise NotFound("draft not found")
        return service.draft_view(t, d)

    @r.post("/campaigns/{campaign_id}/drafts/{draft_id}/approve", operation_id="approve_draft")
    async def approve_draft(project_id: str, campaign_id: str, draft_id: str, body: DraftApproval):
        """Commit the draft: the narration as the GM left it, and only the changes in `accept`.
        A turn's `done` body, with `draft_id`."""
        segments = None if body.segments is None else [x.model_dump() for x in body.segments]
        return await service.approve(deps.tenant(project_id), deps.model(), campaign_id, draft_id, segments,
                                     body.accept, await context_for(deps, project_id), jobs=deps.jobs)

    @r.post("/campaigns/{campaign_id}/drafts/{draft_id}/reject", operation_id="reject_draft")
    async def reject_draft(project_id: str, campaign_id: str, draft_id: str):
        return {"ok": service.reject(deps.tenant(project_id), campaign_id, draft_id)}

    @r.post("/campaigns/{campaign_id}/cast/{member_id}", operation_id="change_cast")
    async def change_cast(project_id: str, campaign_id: str, member_id: str, body: CastChange):
        """Promote, demote, archive, restore, pin, set presence, link or make a template,
        rename, note, dismiss a suggestion, or merge into another member."""
        t = deps.tenant(project_id)
        out = service.change_cast(t, campaign_id, member_id, body)
        if body.action == "promote" and out["member"]["tier"] == "core":   # their catch-up, for their first turn
            deps.jobs.spawn(t, deps.model(), campaign_id, await context_for(deps, project_id))
        return out

    @r.post("/campaigns/{campaign_id}/scene", operation_id="change_scene")
    async def change_scene(project_id: str, campaign_id: str, body: SceneChange):
        """A new scene: place, date and who is in it."""
        return service.change_scene(deps.tenant(project_id), campaign_id, body)

    @r.post("/campaigns/{campaign_id}/drift/{event_id}", operation_id="settle_drift")
    async def settle_drift(project_id: str, campaign_id: str, event_id: str, body: DriftRequest):
        """Accept, fix or dismiss the standing warning that the story and the scene disagree (Whimsy
        #147): `event_id` is the warning's `state_update`, as the campaign view's `drift` gives it."""
        return service.settle_drift(deps.tenant(project_id), campaign_id, event_id, body)

    @r.get("/campaigns/{campaign_id}/checkpoints", operation_id="list_checkpoints")
    async def list_checkpoints(project_id: str, campaign_id: str):
        return {"items": service.checkpoints(deps.tenant(project_id), campaign_id)}

    @r.post("/campaigns/{campaign_id}/checkpoints", status_code=201, operation_id="keep_checkpoint")
    async def keep_checkpoint(project_id: str, campaign_id: str, body: CheckpointRequest):
        """Keep the current state for good, with a label."""
        return {"revision": service.checkpoint(deps.tenant(project_id), campaign_id, body.label)}

    @r.get("/campaigns/{campaign_id}/summaries", operation_id="list_summaries")
    async def list_summaries(project_id: str, campaign_id: str):
        """The story summary now and the earlier ones kept (the last 5), oldest first."""
        return service.summaries(deps.tenant(project_id), campaign_id)

    @r.post("/campaigns/{campaign_id}/summaries/{index}/restore", operation_id="restore_summary")
    async def restore_summary(project_id: str, campaign_id: str, index: int, body: SummaryRestoreRequest):
        """Put an earlier summary back. The current one is kept, so this can be undone; turns after
        the restored one's end are verbatim again until the next fold."""
        t = deps.tenant(project_id)
        await deps.jobs.stop(t, campaign_id)               # a fold running now would replace it again
        async with deps.jobs.lock(t, campaign_id):
            return service.restore_summary(t, campaign_id, index, body.expected_revision)

    @r.post("/campaigns/{campaign_id}/memory/rebuild", operation_id="rebuild_memory")
    async def rebuild_memory(project_id: str, campaign_id: str, body: RebuildRequest):
        """Make the campaign's memory again from its event log (the summary, member notes and scene
        records), as one revision; with `dry_run`, only report. Calls the model once per fold and
        per scene: minutes on a long campaign. 400 when it covers fewer turns than now (unless
        `force`), 409 when the campaign changed meanwhile."""
        t = deps.tenant(project_id)
        await deps.jobs.stop(t, campaign_id)
        async with deps.jobs.lock(t, campaign_id):
            return await service.rebuild_memory(t, deps.model(), campaign_id, await context_for(deps, project_id),
                                                dry_run=body.dry_run, force=body.force)

    @r.patch("/campaigns/{campaign_id}/options", operation_id="set_campaign_options")
    async def set_campaign_options(project_id: str, campaign_id: str, body: CampaignOptionsRequest):
        """How the campaign's turns are written (Whimsy #58): `reply_length` ("", short, paragraph, two or
        passage) and `guard` (off skips the judging call on the player's character). Only what is given
        changes. Returns the options."""
        return service.set_options(deps.tenant(project_id), campaign_id, body)

    @r.post("/campaigns/{campaign_id}/rollback", operation_id="rollback_campaign")
    async def rollback_campaign(project_id: str, campaign_id: str, body: RollbackRequest):
        """Back to an earlier revision; the later events are undone, not deleted."""
        t = deps.tenant(project_id)
        rev = service.rollback(t, campaign_id, body.revision, body.expected_revision)
        await deps.jobs.stop(t, campaign_id)               # it may be folding undone turns (Whimsy #86)
        return {"revision": rev, **service.view(t, campaign_id)}

    @r.post("/campaigns/{campaign_id}/move", operation_id="move_campaign")
    async def move_campaign(project_id: str, campaign_id: str, body: MoveRequest):
        """Play on in another world, or another story of this one: `{moved, on, revision, lore_missing,
        cast_missing}`. The cast, relationships, memories and story stay as they are. `lore_missing` names what
        someone here knows and that place doesn't have: 400 unless `force`. `cast_missing` names who isn't one of
        its characters; they stay. With `dry_run`, only report. It can't be rolled back, but a branch from before
        it plays in the old place."""
        t = deps.tenant(project_id)
        await service.settle(t, campaign_id)               # the last turn's late changes
        if body.dry_run:
            return service.move(t, campaign_id, body)
        await deps.jobs.stop(t, campaign_id)
        async with deps.jobs.lock(t, campaign_id):
            return service.move(t, campaign_id, body)

    @r.post("/campaigns/{campaign_id}/branch", status_code=201, operation_id="branch_campaign")
    async def branch_campaign(project_id: str, campaign_id: str, body: BranchRequest):
        """A new campaign from this one's state at a revision; the original is untouched. With
        `scenario_id` or `player_id`, the branch reads its own (e.g. copies) instead of the original's."""
        t = deps.tenant(project_id)
        p = service.branch(t, campaign_id, body.revision, body.name, body.scenario_id, body.player_id, body.players)
        made_by(t, p.campaign.id)                          # the branch is its maker's; players are asked again (D-51)
        return service.view(t, p.campaign.id)

    @r.get("/campaigns/{campaign_id}/scenario", operation_id="campaign_scenario")
    async def campaign_scenario(project_id: str, campaign_id: str, secrets: bool = False):
        """The scenario this campaign started from, kept when it started, and the one it names now:
        `{started_from, current, changed, deleted, secrets_included}`. The player's view unless
        `secrets`: no AI-only setup lines, only public lore, with counts of what was left out."""
        return service.scenario_view(deps.tenant(project_id), campaign_id, secrets)

    @r.get("/campaigns/{campaign_id}/export", operation_id="export_campaign")
    async def export_campaign(project_id: str, campaign_id: str, secrets: bool = False):
        """The `whimsy_cast` v1 file: the player's view unless `secrets`."""
        return service.export(deps.tenant(project_id), campaign_id, secrets)

    # --- imports (port phase 5b) -----------------------------------------------------
    @r.post("/imports/seed-pack", operation_id="import_seed_pack",
            openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {
                "schema": {"type": "string", "format": "binary"}}}}})
    async def import_seed_pack(project_id: str, request: Request, replace: bool = False, dry_run: bool = False):
        """A seed pack (the RPG brief's folder layout) sent as a zip. Items imported before are
        found by seed id and kept unless `replace`. `dry_run` reports without writing."""
        from campaign import seedpack
        data = await request.body()
        if len(data) > seedpack.MAX_ZIP:
            raise Refused("the zip is too large")
        pack, folder = seedpack.read_zip(data)
        try:
            return seedpack.import_pack(pack, deps.tenant(project_id), replace=replace, dry_run=dry_run)
        finally:
            folder.cleanup()

    @r.post("/imports/adventure", status_code=201, operation_id="import_adventure",
            openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {
                "schema": {"type": "string", "format": "binary"}}}}})
    async def import_adventure(project_id: str, request: Request, dry_run: bool = False):
        """A `whimsy_adventure` v1 fresh-start pack (from companion or this engine) as a new world, scenario,
        templates and, if it has one, player character, all with new ids. Only adds. `dry_run` says what it
        holds without writing."""
        from campaign import adventure
        data = await request.body()
        if len(data) > adventure.MAX_UPLOAD:
            raise Refused("the file is too large")
        t = deps.tenant(project_id)
        pack = adventure.read_pack(data)
        return adventure.describe(t, pack) if dry_run else adventure.import_pack(t, pack)

    @r.get("/scenarios/{scenario_id}/adventure", operation_id="export_adventure",
           responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
                            "description": "a `whimsy_adventure` v1 fresh-start pack"}})
    async def export_adventure(project_id: str, scenario_id: str, player: Optional[bool] = None,
                               player_secrets: Optional[bool] = None):
        """The scenario as a fresh-start adventure pack, for companion or another project: its world and every
        template either names, and with `player` its player character (their secrets too unless
        `player_secrets` is false). Without `player`, a scenario made into a pack exports as its pack says."""
        from campaign import adventure
        t = deps.tenant(project_id)
        if t.catalog.scenarios.get(scenario_id) is None:
            raise NotFound("scenario not found")
        data, manifest = adventure.export_scenario(t, scenario_id, player, player_secrets)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{adventure.filename(manifest)}"'})

    # --- content hubs (jp-parent docs/spec-content-hub.md) ------------------------
    async def hub_item(project_id: str, collection: str, item_id: str, body: HubItemRequest, preview: bool):
        from campaign import hub_out
        t = deps.tenant(project_id)
        if preview:
            return await asyncio.to_thread(hub_out.preview, t, collection, item_id, body)
        data, m = await asyncio.to_thread(hub_out.publish, t, collection, item_id, body)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{m.id}-{m.version}.zip"'})

    hub = deps.hub if deps.hub is not None else Hub(sources_from(os.environ.get("HUB_SOURCES")))

    @r.get("/hub/items", operation_id="list_hub_items")
    async def list_hub_items(project_id: str, kind: str = ""):
        """What the content hubs this server reads hold, the newest version of each item: `items` (`source`, and the
        item's manifest) and `problems` (`source`, `detail`), hubs or files that can't be read now. Not paged."""
        from campaign import hub_in
        deps.tenant(project_id)
        return await asyncio.to_thread(hub_in.listing, hub, kind)

    @r.get("/hub/items/{kind}/{hub_id}", operation_id="hub_item")
    async def get_hub_item(project_id: str, kind: str, hub_id: str, version: Optional[int] = None,
                           source: Optional[str] = None, full: bool = False):
        """One item before it is added. It tells no secrets, only how many there are: whoever asks may be about to
        play it. `full`: its whole content too, for a GM or an author."""
        from campaign import hub_in
        deps.tenant(project_id)
        return await asyncio.to_thread(hub_in.show, hub, kind, hub_id, version, source, full)

    @r.post("/hub/add", operation_id="hub_add")
    async def hub_add(project_id: str, body: HubAddRequest):
        """Add an era, a setting and characters from a content hub, each only if it is named, as the project's own
        copies. A secret of a character who wasn't picked waits for them (`waiting`), known to the narrator only. All
        or nothing. `dry_run`: what would be added and what is there already, with nothing written."""
        from campaign import hub_in
        return await asyncio.to_thread(hub_in.add, deps.tenant(project_id), hub, body)

    @r.get("/hub/updates", operation_id="list_hub_updates")
    async def list_hub_updates(project_id: str, owner: str = ""):
        """The project's copies whose hub has a newer version. `edited`: it was changed here, so it isn't updated in
        place; the new version can be added beside it. `owner`: only Mythwarden's items of that GM."""
        from campaign import hub_in
        mark = HubMark(key="mythwarden", value={"owner": owner}) if owner else None
        return {"items": await asyncio.to_thread(hub_in.updates, deps.tenant(project_id), hub, mark)}

    @r.post("/hub/update", operation_id="hub_update")
    async def hub_update(project_id: str, body: HubUpdateRequest):
        """Bring an unedited copy up to its hub's newest version, in place: its id, its cast, its portrait and who
        knows what stay."""
        from campaign import hub_in
        return await asyncio.to_thread(hub_in.update, deps.tenant(project_id), hub, body)

    hub_file = {200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
                      "description": "a `jp_hub_item` file; with `preview`, JSON"}}

    @r.post("/worlds/{world_id}/hub-item", operation_id="world_hub_item", responses=hub_file)
    async def world_hub_item(project_id: str, world_id: str, body: HubItemRequest, preview: bool = False):
        """The world or setting as a content hub item: its next version. It goes nowhere from here. `preview`: every
        text that would go out (`texts`) and what stays behind (`left_out`), with nothing saved."""
        return await hub_item(project_id, "worlds", world_id, body, preview)

    @r.post("/templates/{template_id}/hub-item", operation_id="template_hub_item", responses=hub_file)
    async def template_hub_item(project_id: str, template_id: str, body: HubItemRequest, preview: bool = False):
        """The character as a content hub item, with their portrait, their own lore and their secrets; as for a world."""
        return await hub_item(project_id, "templates", template_id, body, preview)

    @r.put("/scenarios/{scenario_id}/pack", operation_id="set_scenario_pack")
    async def set_scenario_pack(project_id: str, scenario_id: str, body: PackRequest):
        """Make the scenario an adventure pack, or change it (ADVENTURE_PACKS_PLAN.md): its name, a line or two
        about it, and whether its player character (and their secrets) go with every export."""
        from campaign import adventure
        return adventure.set_pack(deps.tenant(project_id), scenario_id, body.name, body.about, body.persona,
                                  body.persona_secrets).model_dump()

    @r.delete("/scenarios/{scenario_id}/pack", operation_id="unmark_scenario_pack")
    async def unmark_scenario_pack(project_id: str, scenario_id: str):
        """The scenario is no longer an adventure pack. The scenario itself stays."""
        from campaign import adventure
        return {"ok": adventure.unmark_pack(deps.tenant(project_id), scenario_id)}

    @r.delete("/imports/adventure/{import_id}", operation_id="delete_adventure_import")
    async def delete_adventure_import(project_id: str, import_id: str, dry_run: bool = False):
        """An imported adventure pack deleted as one: what it brought in and the campaigns started from it,
        except what something outside it still uses (`keep`, with the reason). `dry_run` only says."""
        from campaign import packs
        return packs.delete_import(deps.tenant(project_id), import_id, dry_run)

    @r.get("/packs", operation_id="list_packs")
    async def list_packs(project_id: str):
        """Adventure packs (ADVENTURE_PACKS_PLAN.md): `made`, the scenarios made into packs, and `imported`, one row
        per import (its `import_id` deletes it)."""
        from campaign import packs
        return packs.listing(deps.tenant(project_id))

    @r.get("/export", operation_id="export_project",
           responses={200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
                            "description": "a `narrative_engine_project` v2 file"}})
    async def export_project(project_id: str):
        """The project as one file for a clean start elsewhere: templates, player characters, worlds,
        scenarios, chat settings and each pairing's default relationship. No campaigns, chats or memories
        (D-30 of WHIMSY_CHAT_PLAN.md; history moves by backup and restore, #99)."""
        from campaign import projectfile
        t = deps.tenant(project_id)
        fd, path = tempfile.mkstemp(prefix="ne-export-", suffix=".zip")
        try:
            with os.fdopen(fd, "wb") as f:
                manifest = await asyncio.to_thread(projectfile.export_project, t, f)
        except BaseException:
            os.unlink(path)
            raise
        return FileResponse(path, media_type="application/zip", filename=projectfile.filename(manifest),
                            background=BackgroundTask(os.unlink, path))

    @r.post("/imports/project", status_code=201, operation_id="import_project",
            openapi_extra={"requestBody": {"required": True, "content": {"application/zip": {
                "schema": {"type": "string", "format": "binary"}}}}})
    async def import_project(project_id: str, request: Request, dry_run: bool = False):
        """A project file (from `GET …/export`) merged into this project. Never overwrites: an item whose id
        is already here is kept and reported as skipped; a pairing that exists here keeps its own
        relationship, and a new one starts at its default. Campaigns in an older (v1) file are left out
        and counted. `dry_run` reports without writing."""
        from campaign import projectfile
        t = deps.tenant(project_id)
        with tempfile.SpooledTemporaryFile(max_size=64 * 1024 ** 2) as f:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > projectfile.MAX_UPLOAD:
                    raise Refused("the file is too large")
                f.write(chunk)
            f.seek(0)
            contents = await asyncio.to_thread(projectfile.read_file, f)
        return await asyncio.to_thread(projectfile.import_file, t, contents, dry_run)

    @r.post("/imports/world-info", status_code=201, operation_id="import_world_info")
    async def import_world_info(project_id: str, data: dict = Body(...), name: str = ""):
        """A new world from a SillyTavern World Info file, a card's character_book (or a whole
        card), or a world exported from Whimsy or this engine. Names in access lists and the
        cast are matched to the project's templates."""
        from campaign import worldinfo
        t = deps.tenant(project_id)
        try:
            world, warnings = worldinfo.parse(data, {x.id: x for x in t.catalog.templates.list()}, name)
        except ValueError as exc:
            raise Refused(str(exc))
        layers.check(t, world)
        world.project_id = project_id
        return {"world": t.catalog.worlds.save(world).model_dump(), "warnings": warnings}

    @r.get("/worlds/{world_id}/world-info", operation_id="export_world_info")
    async def export_world_info(project_id: str, world_id: str):
        """The world as a SillyTavern World Info file that also carries the whole world, with the setting it
        builds on combined into it."""
        from campaign import worldinfo
        t = deps.tenant(project_id)
        world = t.catalog.worlds.get(world_id)
        if world is None:
            raise NotFound("world not found")
        return worldinfo.export_world(layers.whole(t, world), {x.id: x for x in t.catalog.templates.list()})

    @r.post("/imports/template", status_code=201, operation_id="import_template")
    async def import_template(project_id: str, data: dict = Body(...)):
        """A template from a V2/V3 character card (JSON) or an NPC seed in the brief's shape."""
        from campaign import convert
        try:
            t = convert.template_from_seed(data, str(data.get("id") or "") if not convert.is_card(data) else "")
        except ValueError as exc:
            raise Refused(str(exc))
        t.project_id = project_id
        return deps.tenant(project_id).catalog.templates.save(t).model_dump()

    @r.post("/imports/players", status_code=201, operation_id="import_players")
    async def import_players(project_id: str, data: dict = Body(...)):
        """Player characters from a Whimsy persona export, a persona seed in the brief's shape,
        or a SillyTavern persona backup (one per persona in it)."""
        from campaign import convert
        try:
            found = convert.players_from(data)
        except ValueError as exc:
            raise Refused(str(exc))
        coll = deps.tenant(project_id).catalog.players
        return {"items": [coll.save(p.model_copy(update={"project_id": project_id})).model_dump() for p in found]}

    @r.post("/imports/whimsy-cast", status_code=201, operation_id="import_whimsy_cast")
    async def import_whimsy_cast(project_id: str, data: dict = Body(...), player_id: str = "",
                                 world_id: str = "", name: str = ""):
        """A `whimsy_cast` v1 file (from Whimsy or this engine) as a new campaign. Without
        `player_id` / `world_id`, a player character and a world holding the file's facts are
        made for it (narrative_engine#7)."""
        from campaign import castimport
        t = deps.tenant(project_id)
        out = castimport.import_cast(t, data, player_id=player_id, world_id=world_id, name=name)
        made_by(t, out["campaign_id"])
        return out

    from chat.api import add_routes as add_chat_routes        # chat scenes (WHIMSY_CHAT_PLAN.md D-6)
    add_chat_routes(r, deps)
    return r


HEALTH_CACHE_S = 5.0          # a page and a healthcheck polling together cost one probe (WHIMSY_FRONTEND_PLAN.md D-3)
HEALTH_UNKNOWN = {"store": {"up": False}, "model": {"online": False, "model": "", "context": None, "engine": "",
                                                    "where": "", "leaves_machine": False}}


def health_router(deps: CampaignDeps) -> APIRouter:
    """`GET /api/v1/health`, for the whole app rather than a project."""
    r = APIRouter(prefix="/api/v1", tags=["health"])
    cache: dict = {"at": -1e9, "body": None}

    @r.get("/health", operation_id="health",
           responses={503: {"description": "The store can't be reached: nothing can be served."}})
    async def health():
        """Whether the store and the text model answer: `{ok, store: {up}, model: {online, model,
        context, engine, where, leaves_machine}}`. `leaves_machine` is true when the text is sent to a
        third party (Oracle's capabilities, ORACLE_API_PLAN.md D-7): say so to the user. 200 while the store is up (`ok` is false when the model is down, since reads still
        work); 503 when it isn't. Answers are kept for 5 seconds."""
        now = time.monotonic()
        if cache["body"] is None or now - cache["at"] >= HEALTH_CACHE_S:
            found = await deps.health() if deps.health is not None else HEALTH_UNKNOWN
            store = {"up": bool(found.get("store", {}).get("up"))}
            model = {**HEALTH_UNKNOWN["model"], **found.get("model", {})}
            cache["body"] = {"ok": store["up"] and model["online"], "store": store, "model": model}
            cache["at"] = now
        body = cache["body"]
        return JSONResponse(body, status_code=200 if body["store"]["up"] else 503)

    return r


def spec_app() -> FastAPI:
    """An app with only this router, for the committed OpenAPI spec."""
    app = FastAPI(title="narrative_engine campaigns", version="1")

    def no_tenant(project_id: str) -> Tenant:
        raise NotFound("no store")

    async def no_tokens() -> int:
        return 8192

    deps = CampaignDeps(tenant=no_tenant, model=lambda: None, context_tokens=no_tokens)
    app.include_router(build_router(deps))
    app.include_router(health_router(deps))
    install(app)
    return app


if __name__ == "__main__":
    print(json.dumps(spec_app().openapi(), indent=2, sort_keys=True))
