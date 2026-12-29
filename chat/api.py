"""Chat routes under the project API (WHIMSY_CHAT_PLAN.md D-6): `/api/v1/projects/{project_id}/chats…`.

Added to campaign/api.py's router, so they share its tenant (the auth seam), its problem responses and
its committed spec.
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from chat import service
from chat.models import (ChatCreate, ChatMemoryEdit, ChatOptionsPatch, ChatSettingsPatch, ChatTurn, MessageEdit,
                         PairingContext, PairingMemoryEdit, RelationshipDefault, SceneRequest, SwipeRequest)


def add_routes(r: APIRouter, deps) -> None:
    from campaign.api import PAGE_DEFAULT, PAGE_MAX, Page, context_for, turn_stream
    t = deps.tenant

    @r.get("/chat-settings", operation_id="get_chat_settings", tags=["chats"])
    async def get_chat_settings(project_id: str):
        """The project's chat memory settings (D-8)."""
        return service.settings(t(project_id)).model_dump()

    @r.patch("/chat-settings", operation_id="change_chat_settings", tags=["chats"])
    async def change_chat_settings(project_id: str, body: ChatSettingsPatch):
        return service.change_settings(t(project_id), body).model_dump()

    @r.get("/pairings/{template_id}/{player_id}", operation_id="get_pairing", tags=["chats"])
    async def get_pairing(project_id: str, template_id: str, player_id: str):
        """A template and a player character's relationship (as the next turn reads it, with the power
        dynamic and social acceptance it uses) and what the character remembers (read only for now)."""
        return service.pairing_view(t(project_id), template_id, player_id)

    @r.put("/pairings/{template_id}/{player_id}", operation_id="set_pairing_context", tags=["chats"])
    async def set_pairing_context(project_id: str, template_id: str, player_id: str, body: PairingContext):
        """The pairing's own power dynamic and social acceptance; a field left out is unchanged, null goes
        back to the card's."""
        return service.set_pairing_context(t(project_id), template_id, player_id, body)

    @r.put("/pairings/{template_id}/{player_id}/default", operation_id="set_pairing_default", tags=["chats"])
    async def set_pairing_default(project_id: str, template_id: str, player_id: str, body: RelationshipDefault):
        """Where the relationship starts: family starts close, strangers at zero. It applies at once while the
        pairing has no chats and remembers nothing; after that it is kept for the project file, which
        brings the pairing to a new project at this point, with no history."""
        return await asyncio.to_thread(service.set_pairing_default, t(project_id), template_id, player_id, body)

    @r.delete("/pairings/{template_id}/{player_id}/default", operation_id="clear_pairing_default", tags=["chats"])
    async def clear_pairing_default(project_id: str, template_id: str, player_id: str):
        """No default: the relationship starts at zero (at once, while the pairing has no history)."""
        return await asyncio.to_thread(service.set_pairing_default, t(project_id), template_id, player_id, None)

    @r.put("/pairings/{template_id}/{player_id}/memory", operation_id="set_pairing_memory", tags=["chats"])
    async def set_pairing_memory(project_id: str, template_id: str, player_id: str, body: PairingMemoryEdit):
        """Edit what the character remembers across chats. With `base` (what the editor loaded), only its own
        changes apply; a history written since it loaded answers 409 `summary-moved`."""
        return await asyncio.to_thread(service.set_pairing_memory, t(project_id), template_id, player_id, body)

    @r.get("/chats/{chat_id}/memory", operation_id="get_chat_memory", tags=["chats"])
    async def get_chat_memory(project_id: str, chat_id: str):
        """The chat's rolling summary, how far it covers, and its pinned facts."""
        return service.chat_memory(t(project_id), chat_id)

    @r.put("/chats/{chat_id}/memory", operation_id="set_chat_memory", tags=["chats"])
    async def set_chat_memory(project_id: str, chat_id: str, body: ChatMemoryEdit):
        """Edit the chat's pinned facts and summary. With `base` (what the editor loaded), only its own
        changes apply; a summary written since it loaded answers 409 `summary-moved`."""
        return service.set_chat_memory(t(project_id), chat_id, body)

    @r.post("/chats/{chat_id}/sweep", operation_id="sweep_chat", tags=["chats"])
    async def sweep_chat(project_id: str, chat_id: str):
        """Fold a finished conversation into what the character remembers across chats, and review that memory
        (D-10: the client calls it when a chat has been idle 5 minutes). Idempotent; never for a scenario
        chat. A turn makes it step aside, storing nothing: `swept` false, `reason` "yielded to a turn"."""
        return await service.sweep(t(project_id), deps.model(), chat_id, await context_for(deps, project_id), deps.jobs)

    @r.get("/chats", response_model=Page, operation_id="list_chats", tags=["chats"])
    async def list_chats(project_id: str, limit: int = Query(PAGE_DEFAULT, ge=1, le=PAGE_MAX),
                         cursor: Optional[str] = None, template_id: Optional[str] = None):
        """Chats in id order, each as a summary: no messages, but the newest one's role and first 200
        characters (`last`, null when there is none). `template_id` lists only that character's chats."""
        items = sorted((c for c in t(project_id).chats.list() if not template_id or c.template_id == template_id),
                       key=lambda c: c.id)
        if cursor:
            items = [c for c in items if c.id > cursor]
        shown = items[:limit]
        return {"items": [service.summary(c) for c in shown],
                "next_cursor": shown[-1].id if len(items) > limit and shown else None}

    @r.post("/chats", status_code=201, operation_id="create_chat", tags=["chats"])
    async def create_chat(project_id: str, body: ChatCreate):
        """A new chat with a template and a player character (without one, the one in use, `chat-settings`
        `default_player_id`, else the project's only one),
        opening with the card's greeting; with a scenario, its relationship, style and opening scene."""
        tt = t(project_id)
        return service.view(service.create(tt, body), service.settings(tt).intimacy)

    @r.get("/chats/{chat_id}", operation_id="get_chat", tags=["chats"])
    async def get_chat(project_id: str, chat_id: str):
        tt = t(project_id)
        return service.view(service.load(tt, chat_id), service.settings(tt).intimacy)

    @r.delete("/chats/{chat_id}", operation_id="delete_chat", tags=["chats"])
    async def delete_chat(project_id: str, chat_id: str):
        return {"ok": service.delete(t(project_id), chat_id)}

    @r.patch("/chats/{chat_id}/options", operation_id="change_chat_options", tags=["chats"])
    async def change_chat_options(project_id: str, chat_id: str, body: ChatOptionsPatch):
        return service.set_options(t(project_id), chat_id, body).options.model_dump()

    @r.delete("/chats/{chat_id}/messages", operation_id="clear_chat", tags=["chats"])
    async def clear_chat(project_id: str, chat_id: str):
        """Back to the opening message, with the chat's memory reset."""
        tt = t(project_id)
        return service.view(service.clear(tt, chat_id), service.settings(tt).intimacy)

    @r.put("/chats/{chat_id}/messages/{message_id}", operation_id="edit_chat_message", tags=["chats"])
    async def edit_chat_message(project_id: str, chat_id: str, message_id: str, body: MessageEdit):
        return {"message": service.edit_message(t(project_id), chat_id, message_id, body.content).model_dump()}

    @r.delete("/chats/{chat_id}/messages/{message_id}", operation_id="delete_chat_message", tags=["chats"])
    async def delete_chat_message(project_id: str, chat_id: str, message_id: str):
        service.delete_message(t(project_id), chat_id, message_id)
        return {"ok": True}

    @r.post("/chats/{chat_id}/messages/{message_id}/truncate", operation_id="truncate_chat", tags=["chats"])
    async def truncate_chat(project_id: str, chat_id: str, message_id: str):
        """Every message after this one goes."""
        return {"removed": service.truncate(t(project_id), chat_id, message_id)}

    @r.put("/chats/{chat_id}/swipe", operation_id="swipe_chat", tags=["chats"])
    async def swipe_chat(project_id: str, chat_id: str, body: SwipeRequest):
        """Which take of the last reply is shown."""
        tt = t(project_id)
        return service.view(service.swipe(tt, chat_id, body.swipe_index), service.settings(tt).intimacy)

    @r.post("/chats/{chat_id}/turn", operation_id="chat_turn", tags=["chats"],
            responses={200: {"content": {"text/event-stream": {}},
                             "description": "SSE: `text` events ({delta}); `retry` ({empty} or {copied}) drops the text so "
                                            "far and starts again; then `done` ({message_id, mood, valence, "
                                            "relationship, revision, content when what was saved isn't what "
                                            "streamed, tidied when the guard took sentences out, note when a (( note )) steered it}) or `error`"}})
    async def chat_turn(project_id: str, chat_id: str, body: ChatTurn):
        """One reply from the character: to `text`, or Another take on the last reply (`regenerate`), or
        Continue (`continue_turn`). `direction` steers this reply only and is never saved. A client that
        leaves before `done` cancels the turn, and nothing is saved."""
        tenant = t(project_id)
        req, note = service.prepare(tenant, chat_id, body)          # 404, 400 before the stream
        if deps.before_turn is not None:
            await deps.before_turn()
        events = service.turn(tenant, deps.model(), chat_id, req, await context_for(deps, project_id),
                              jobs=deps.jobs, note=note)
        return StreamingResponse(turn_stream(events), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def stream(events):
        return StreamingResponse(turn_stream(events), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @r.post("/chats/{chat_id}/narrate", operation_id="chat_narrate", tags=["chats"],
            responses={200: {"content": {"text/event-stream": {}},
                             "description": "SSE: `text` events ({delta}), then `done` ({message_id, text, "
                                            "revision}) or `error`"}})
    async def chat_narrate(project_id: str, chat_id: str, body: SceneRequest):
        """A beat from the narrator, who runs the world and voices everyone but the character and the
        player, saved as a `narrator` message. `direction` steers it; `replace` re-rolls a trailing
        narration. A client that leaves before `done` saves nothing."""
        tenant = t(project_id)
        service.scene_parts(tenant, chat_id)                           # 404, 400 before the stream
        if deps.before_turn is not None:
            await deps.before_turn()
        return stream(service.narrate(tenant, deps.model(), chat_id, body, jobs=deps.jobs,
                                      context_tokens=await context_for(deps, project_id)))

    @r.post("/chats/{chat_id}/draft", operation_id="chat_draft", tags=["chats"],
            responses={200: {"content": {"text/event-stream": {}},
                             "description": "SSE: `text` events ({delta}), then `done` ({text}) or `error`"}})
    async def chat_draft(project_id: str, chat_id: str, body: SceneRequest):
        """Write for me: the player's next message, in their own style, for the composer. Never saved."""
        tenant = t(project_id)
        service.scene_parts(tenant, chat_id)
        if deps.before_turn is not None:
            await deps.before_turn()
        return stream(service.draft(tenant, deps.model(), chat_id, body, jobs=deps.jobs))

    @r.post("/chats/{chat_id}/suggest", operation_id="chat_suggest", tags=["chats"])
    async def chat_suggest(project_id: str, chat_id: str):
        """Up to three things the player could do next ({actions}), when the chat's `suggest_actions` is
        on and the character or the narrator spoke last. Never saved."""
        return await service.suggest(t(project_id), deps.model(), chat_id, jobs=deps.jobs)

