"""Chat scenes over a Tenant (WHIMSY_CHAT_PLAN.md): made, read, edited and cleared (S-2), and played (S-4).

Each change is made on a fresh read and saved at the revision it read; if a turn or the memory job
saved meanwhile, the change is made again on the newer chat (D-4). Errors are campaign.ports': NotFound
(404), Refused (400), RevisionClash (409).
"""
from __future__ import annotations

import asyncio
from typing import AsyncIterator, Callable, List, Optional

from muninn import context, episodic

from campaign import minors, narrator, ratings
from campaign.guard import remove_sentences
from campaign.models import OpeningLine, PlayerCharacter, Template
from campaign.narrator import clean_piece, split_ooc
from campaign.ports import Model, NoPlayer, NotFound, Refused, RevisionClash, SummaryMoved, Tenant
from chat import bond, guard, memory, prompt, recall
from chat import relationship as R
from chat.models import (Chat, ChatCreate, ChatMemoryEdit, ChatMessage, ChatOptionsPatch, ChatSettings, ChatSettingsPatch, ChatTurn,
                         Pairing, PairingContext, PairingMemoryEdit, RelationshipDefault, SceneRequest, Relationship, chat_owner,
                         pair_owner)

TRIES = 5                                # fresh reads before a change gives up with a 409
NO_PLAYER = "Choose a player character for the chat: this project has none, or more than one."
SCENE_RECALL_KINDS = ("turn", "story")   # a scenario chat's own recall rows (S-10)


# ---- settings (D-8) ----
def settings(t: Tenant) -> ChatSettings:
    return t.catalog.chat_settings.get("chat") or ChatSettings(project_id=t.project_id)


def change_settings(t: Tenant, patch: ChatSettingsPatch) -> ChatSettings:
    if patch.default_player_id and t.catalog.players.get(patch.default_player_id) is None:
        raise Refused("default_player_id names no player character in this project")
    s = settings(t).model_copy(update={**patch.model_dump(exclude_none=True), "project_id": t.project_id})
    return t.catalog.chat_settings.save(ChatSettings.model_validate(s.model_dump()))


# ---- reading ----
def load(t: Tenant, chat_id: str) -> Chat:
    chat = t.chats.load(chat_id)
    if chat is None:
        raise NotFound("chat not found")
    return chat


def view(chat: Chat, intimacy: bool = False, minor: bool = False, rating: str = "") -> dict:
    d = chat.model_dump()
    if chat.relationship is not None:                    # a scenario chat: its own relationship
        d["relationship_summary"] = bond.summary(bond.capped(chat.relationship, rating), intimacy, minor)
    return d


def has_minor(t: Tenant, template_id: str, player_id: str) -> bool:
    """Whether the character or the player's is under 18, or looks it (campaign/minors.py)."""
    template, player = t.catalog.templates.get(template_id), t.catalog.players.get(player_id)
    return (template is not None and minors.template(template)) or (player is not None and minors.player(player))


def rating_of(t: Tenant, template_id: str, scenario_id: str = "") -> str:
    """The content rating in force (campaign/ratings.py): the stricter of the character's and the scenario's."""
    template = t.catalog.templates.get(template_id)
    sc = t.catalog.scenarios.get(scenario_id) if scenario_id else None
    return ratings.strictest(ratings.of(template) if template else "", sc.content_rating if sc else "")


def shown(t: Tenant, chat: Chat) -> dict:
    """`view`, as this project and these two may see it."""
    return view(chat, settings(t).intimacy, has_minor(t, chat.template_id, chat.player_id),
                rating_of(t, chat.template_id, chat.scenario_id))


LAST_CHARS = 200          # of the newest message, in a chat's list row (WHIMSY_FRONTEND_PLAN.md D-7)


def summary(chat: Chat) -> dict:
    """A chat in a list, with the start of its newest message (notes only the player sees left out)."""
    last = next((m for m in reversed(chat.messages) if m.role != "system"), None)
    return {"id": chat.id, "title": chat.title, "template_id": chat.template_id, "player_id": chat.player_id,
            "scenario_id": chat.scenario_id, "updated_at": chat.updated_at, "messages": len(chat.messages),
            "last": {"role": last.role, "text": last.content[:LAST_CHARS]} if last is not None else None}


def change(t: Tenant, chat_id: str, fn: Callable[[Chat], object]) -> tuple:
    """`fn` on a fresh read, saved; again on a newer read if the chat moved on. (chat, fn's result)."""
    for _ in range(TRIES):
        chat = load(t, chat_id)
        result = fn(chat)
        try:
            return t.chats.save(chat, chat.revision), result
        except RevisionClash:
            continue
    raise RevisionClash("the chat kept changing; try again")


def change_pairing(t: Tenant, template_id: str, player_id: str, fn: Callable[[Pairing], bool]) -> Optional[Pairing]:
    """`fn` on a fresh read of the pairing; saved only when it returns True."""
    for _ in range(TRIES):
        p = t.chats.pairing(template_id, player_id)
        if not fn(p):
            return None
        try:
            return t.chats.save_pairing(p, p.revision)
        except RevisionClash:
            continue
    raise RevisionClash("the pairing kept changing; try again")


# ---- a pairing's relationship (S-6; companion's GET/PUT /api/relationship) ----
def _pair_parts(t: Tenant, template_id: str, player_id: str) -> Template:
    template = t.catalog.templates.get(template_id)
    if template is None:
        raise NotFound("template not found")
    if t.catalog.players.get(player_id) is None:
        raise NotFound("player character not found")
    return template


def pairing_view(t: Tenant, template_id: str, player_id: str) -> dict:
    """The relationship's summary with its power dynamic and social acceptance as the turn reads them
    (the pairing's own, else the card's), and the long-term memory, read only until S-9."""
    template = _pair_parts(t, template_id, player_id)
    p = t.chats.pairing(template_id, player_id)
    rel = p.relationship
    power, social = bond.context(rel, template)
    return {**bond.summary(bond.capped(rel, ratings.of(template)), settings(t).intimacy, has_minor(t, template_id, player_id)),
            "power_dynamic": power, "social_acceptance": social,
            "context_overridden": rel.power_dynamic is not None or rel.social_acceptance is not None,
            "milestones": list(rel.milestones), "memory": p.memory.model_dump(),
            "default": p.default.model_dump() if p.default else None, "revision": p.revision}


def set_pairing_context(t: Tenant, template_id: str, player_id: str, body: PairingContext) -> dict:
    _pair_parts(t, template_id, player_id)
    given = body.model_dump(include=body.model_fields_set)

    def fn(p: Pairing) -> bool:
        p.relationship = p.relationship.model_copy(update={**given, "character_id": template_id,
                                                           "persona_id": player_id})
        return True
    change_pairing(t, template_id, player_id, fn)
    return pairing_view(t, template_id, player_id)


def starting(default: Optional[RelationshipDefault], template_id: str, player_id: str) -> Relationship:
    """A pairing's relationship before anything happened: its default, else zero."""
    return (default or RelationshipDefault()).relationship(template_id, player_id)


def untouched(t: Tenant, p: Pairing) -> bool:
    """No chat of the pairing, and nothing remembered: where it starts can still change where it is."""
    if p.memory.summary or p.memory.facts or p.memory.moments:
        return False
    return not any(c.template_id == p.template_id and c.player_id == p.player_id and not c.scenario_id
                   for c in t.chats.list())


def set_pairing_default(t: Tenant, template_id: str, player_id: str,
                        default: Optional[RelationshipDefault]) -> dict:
    """Where the pairing's relationship starts (None: at zero). It applies at once while the pairing has
    no history; after that, only where a project file brings the pairing (S-11, D-30)."""
    _pair_parts(t, template_id, player_id)

    def fn(p: Pairing) -> bool:
        if untouched(t, p):
            p.relationship = starting(default, template_id, player_id)
        p.default = default
        return True
    change_pairing(t, template_id, player_id, fn)
    return pairing_view(t, template_id, player_id)


# ---- the memory editor (S-8, companion #75) ----
def chat_memory(t: Tenant, chat_id: str) -> dict:
    return load(t, chat_id).memory.model_dump()


def set_chat_memory(t: Tenant, chat_id: str, body: ChatMemoryEdit) -> dict:
    """Pinned facts and the summary, onto a fresh read: with `base`, only the editor's changes; a summary
    written since it loaded raises SummaryMoved (409) and nothing is saved."""
    given = body.model_dump(include=body.model_fields_set)
    base = given.get("base") or None

    def fn(c: Chat):
        if base and given.get("summary") is not None and memory.summary_moved(
                c.memory.summary, base.get("summary"), given["summary"]):
            raise SummaryMoved("The story so far " + memory.SUMMARY_MOVED)
        if given.get("pinned") is not None:
            c.memory.pinned = memory.merged_pinned(c.memory.pinned, given["pinned"], base.get("pinned") if base else None)
        if given.get("summary") is not None:
            c.memory.summary = memory.merged_summary(c.memory.summary, base.get("summary") if base else None,
                                                     given["summary"])
    return change(t, chat_id, fn)[0].memory.model_dump()


def set_pairing_memory(t: Tenant, template_id: str, player_id: str, body: PairingMemoryEdit) -> dict:
    """What the character remembers across chats, from the editor (companion's PUT /api/memories)."""
    _pair_parts(t, template_id, player_id)
    given = body.model_dump(include=body.model_fields_set)

    def fn(p: Pairing) -> bool:
        p.memory.character_id, p.memory.persona_id = template_id, player_id
        memory.edit_pairing(p, given)
        return True
    stored = change_pairing(t, template_id, player_id, fn)
    if "facts" in given:
        # Facts are editable and deletable: re-indexed whole rather than diffed (companion). Sync: the route
        # runs this in a thread.
        recall.index_add(t.chats, pair_owner(template_id, player_id), recall.TURN_KIND,
                         recall.fact_entries(stored.memory.facts), replace_kind="fact")
    return pairing_view(t, template_id, player_id)


async def sweep(t: Tenant, model: Model, chat_id: str, context_tokens: int, jobs) -> dict:
    return await memory.sweep(t, jobs, model, chat_id, context_tokens)


# ---- making one ----
def _player(t: Tenant, player_id: str) -> PlayerCharacter:
    if player_id:
        p = t.catalog.players.get(player_id)
        if p is None:
            raise NotFound("player character not found")
        return p
    default = settings(t).default_player_id
    if default:
        p = t.catalog.players.get(default)
        if p is not None:
            return p
    found = t.catalog.players.list()
    if len(found) != 1:
        raise NoPlayer(NO_PLAYER)
    return found[0]


def _preset_relationship(preset: dict, template_id: str, player_id: str) -> Relationship:
    """companion's relationship.from_preset, from a scenario's kept preset fields (parity D-28)."""
    axes = {k: float(preset.get(k) or 0.0) for k in ("affection", "trust", "attraction", "tension",
                                                     "emotional_intimacy", "physical_willingness")}
    over = {k: (float(preset[k]) if isinstance(preset.get(k), (int, float)) else None)
            for k in ("power_dynamic", "social_acceptance")}
    return R.begun(Relationship(character_id=template_id, persona_id=player_id, **axes, **over))


def _open_scene(chat: Chat, opening: list, char: str, user: str) -> None:
    """A scenario's opening scene: a note only the player sees is a `system` message (no prompt
    reads that role); setup only the AI sees is a pinned fact, never summarised away."""
    for o in opening:
        text = prompt.substitute_macros(o.text.strip(), char, user)
        if o.kind == "note_ai":
            chat.memory.pinned.append("Scenario setup, for the story to build toward (never state it outright): " + text)
        else:
            role = {"narrator": "narrator", "char": "char", "note_user": "system"}[o.kind]
            chat.messages.append(ChatMessage(role=role, content=text))


def create(t: Tenant, body: ChatCreate) -> Chat:
    template: Optional[Template] = t.catalog.templates.get(body.template_id)
    if template is None:
        raise NotFound("template not found")
    player = _player(t, body.player_id)
    template = minors.clean(template)
    chat = Chat(project_id=t.project_id, title=template.name, template_id=template.id, player_id=player.id)
    chat.options.style = prompt.card_writing(template)["start_style"]
    chat.options.guard_user = bool(player.guard)

    scenario_note, opening = "", []
    if body.scenario_id:
        sc = t.catalog.scenarios.get(body.scenario_id)
        if sc is None:
            raise NotFound("scenario not found")
        preset = sc.extra.get("preset") if isinstance(sc.extra.get("preset"), dict) else {}
        chat.scenario_id = sc.id
        chat.relationship = _preset_relationship(preset, template.id, player.id)
        if preset.get("style") in prompt.STYLES:
            chat.options.style = preset["style"]
        opening = [o for o in sc.opening if isinstance(o, OpeningLine) and o.text.strip()]
        scenario_note = "" if opening else str(preset.get("scenario_note") or "")

    found = prompt.greetings(template)
    i = body.greeting_index
    greeting = found[i] if 0 <= i < len(found) else template.first_line
    if not greeting.strip():
        greeting = next((g for g in found if g.strip()), "")
    if not greeting.strip():
        greeting = f"*{template.name} looks up as you arrive, ready to talk.*"
    if scenario_note:
        greeting = f"*{scenario_note}*\n\n{greeting}"
    _open_scene(chat, opening, template.name, player.name)
    if not any(o.kind == "char" for o in opening):
        chat.messages.append(ChatMessage(role="char", content=prompt.substitute_macros(greeting, template.name,
                                                                                      player.name)))
    return t.chats.create(chat)


# ---- the pairing's fold mark (companion's _forget_swept_session, _shift_swept) ----
def _forget_swept(t: Tenant, chat: Chat) -> None:
    """Drop the chat's fold mark from its pairing: it indexes messages that are gone. What was folded stays."""
    if chat.relationship is not None:
        return                                           # a scenario chat is never swept
    change_pairing(t, chat.template_id, chat.player_id,
                   lambda p: p.memory.swept_sessions.pop(chat.id, None) is not None)


def _shift_swept(t: Tenant, chat: Chat, removed_from: int, count: int) -> None:
    """`count` messages from index `removed_from` were removed: pull the pairing's mark back so it
    still points at the same next unfolded message."""
    if count <= 0 or chat.relationship is not None:
        return

    def fn(p: Pairing) -> bool:
        mark = p.memory.swept_sessions.get(chat.id)
        if mark is None or mark <= removed_from:
            return False
        p.memory.swept_sessions[chat.id] = max(removed_from, mark - count)
        return True
    change_pairing(t, chat.template_id, chat.player_id, fn)


def _forget_scene(t: Tenant, chat: Chat) -> None:
    """A scenario chat's own recall rows: they describe turns that are gone."""
    for kind in SCENE_RECALL_KINDS:
        rows = t.chats.recall_rows(chat_owner(chat.id), kind)
        t.chats.recall_drop(chat_owner(chat.id), kind, [r["key"] for r in rows])


# ---- changing one ----
def delete(t: Tenant, chat_id: str) -> bool:
    chat = load(t, chat_id)
    _forget_swept(t, chat)
    return t.chats.delete(chat_id)


def clear(t: Tenant, chat_id: str) -> Chat:
    """Back to the opening message; the chat's memory starts over. Long-term memory keeps what it folded."""
    def fn(c: Chat):
        c.messages = c.messages[:1]
        c.memory.summary, c.memory.last_summarized_index = "", 0
    chat, _ = change(t, chat_id, fn)
    _forget_scene(t, chat)
    _forget_swept(t, chat)
    return chat


def _find(chat: Chat, message_id: str) -> int:
    for i, m in enumerate(chat.messages):
        if m.id == message_id:
            return i
    raise NotFound("message not found")


def edit_message(t: Tenant, chat_id: str, message_id: str, content: str) -> ChatMessage:
    """One message's text; on a reply, the take being shown."""
    text = (content or "").strip()
    if not text:
        raise Refused("a message cannot be empty — delete it instead")

    def fn(c: Chat) -> ChatMessage:
        m = c.messages[_find(c, message_id)]
        m.content = text
        if m.swipes and 0 <= m.swipe_index < len(m.swipes):
            m.swipes[m.swipe_index] = text
        return m
    return change(t, chat_id, fn)[1]


def delete_message(t: Tenant, chat_id: str, message_id: str) -> None:
    """One message; never the opening one (clearing the chat keeps it too)."""
    def fn(c: Chat) -> int:
        i = _find(c, message_id)
        if i == 0:
            raise Refused("the opening greeting stays — clear the chat to start over")
        del c.messages[i]
        if i < c.memory.last_summarized_index:
            c.memory.last_summarized_index -= 1
        return i
    chat, i = change(t, chat_id, fn)
    _shift_swept(t, chat, i, 1)


def truncate(t: Tenant, chat_id: str, message_id: str) -> int:
    """Every message after this one goes. A cut below what the summary covers resets it, as clearing does."""
    def fn(c: Chat) -> tuple:
        keep = _find(c, message_id) + 1
        removed = len(c.messages) - keep
        reset = removed > 0 and keep < c.memory.last_summarized_index
        if removed > 0:
            c.messages = c.messages[:keep]
            if reset:
                c.memory.summary, c.memory.last_summarized_index = "", 0
        return keep, removed, reset
    chat, (keep, removed, reset) = change(t, chat_id, fn)
    if reset:
        _forget_scene(t, chat)
    _shift_swept(t, chat, keep, removed)
    return max(removed, 0)


def swipe(t: Tenant, chat_id: str, index: int) -> Chat:
    """Which take of the last reply is shown."""
    def fn(c: Chat):
        for m in reversed(c.messages):
            if m.role == "char":
                if 0 <= index < len(m.swipes):
                    m.swipe_index, m.content = index, m.swipes[index]
                break
    return change(t, chat_id, fn)[0]


def set_options(t: Tenant, chat_id: str, patch: ChatOptionsPatch) -> Chat:
    if patch.style is not None and patch.style not in prompt.STYLES:
        raise Refused(f"style must be one of {', '.join(prompt.STYLES)}")
    if patch.reply_length is not None and patch.reply_length not in prompt.REPLY_LENGTHS:
        raise Refused(f"reply_length must be empty or one of {', '.join(k for k in prompt.REPLY_LENGTHS if k)}")

    def fn(c: Chat):
        c.options = c.options.model_copy(update=patch.model_dump(exclude_none=True))
    return change(t, chat_id, fn)[0]


# ---- a turn (S-4) ----
EMPTY_TURN = "say something, or leave a (( note ))"


def prepare(t: Tenant, chat_id: str, req: ChatTurn) -> tuple:
    """(the request as the turn plays it, the note taken off), checked before the stream starts (404,
    400): a last line `(( note ))` is taken off the text and joins the direction; a message that is only
    a note is a Continue."""
    chat = load(t, chat_id)
    if minors.crosses(f"{req.text}\n{req.direction}") and has_minor(t, chat.template_id, chat.player_id):
        raise Refused(minors.REFUSED)
    req, note = req.model_copy(), ""
    if not req.regenerate and not req.continue_turn:
        text, note = split_ooc(req.text)
        if note:
            req.text = text
            req.continue_turn = not text.strip()
            req.direction = " ".join(x for x in (req.direction.strip(), note) if x)
        if not req.continue_turn and not req.text.strip():
            raise Refused(EMPTY_TURN)
    return req, note


def scene_card(t: Tenant, chat: Chat, template: Template) -> prompt.Card:
    """The card as this chat's prompts see it: its scenario's lore and people beside the card's (D-15).
    A deleted scenario just drops out."""
    sc = t.catalog.scenarios.get(chat.scenario_id) if chat.scenario_id else None
    return prompt.card_view(template, sc)


def relationship_of(t: Tenant, chat: Chat) -> Relationship:
    """A scenario chat's own relationship, else the pairing's; without attraction when one of them is a minor."""
    rel = chat.relationship if chat.relationship is not None else \
        t.chats.pairing(chat.template_id, chat.player_id).relationship
    return bond.plain(rel) if has_minor(t, chat.template_id, chat.player_id) else rel


def save_bond(t: Tenant, chat: Chat, rel: Relationship, had: List[episodic.Moment],
              held: Optional[List[episodic.Moment]]) -> None:
    """A finished turn's move of the pairing, onto a fresh read: the turn's axes, the overrides as stored
    (a PUT made while the reply streamed stays), the milestones of both, and only this turn's change to
    the moments: the new one, and any it pushed out at the cap (companion: one removed meanwhile in the
    Memory modal stays gone)."""
    def fn(p: Pairing) -> bool:
        stored = p.relationship
        p.relationship = rel.model_copy(update={
            "character_id": chat.template_id, "persona_id": chat.player_id,
            "power_dynamic": stored.power_dynamic, "social_acceptance": stored.social_acceptance,
            "milestones": stored.milestones + [m for m in rel.milestones if m not in stored.milestones]})
        if held is not None:
            was, kept = {x.id for x in had}, {x.id for x in held}
            p.memory.moments = [x for x in p.memory.moments if x.id not in was - kept] \
                + [x for x in held if x.id not in was]
        return True
    change_pairing(t, chat.template_id, chat.player_id, fn)


def save_turn(t: Tenant, chat: Chat, started_with: List[str]) -> Chat:
    """A finished turn, saved onto a fresh read (D-4, companion #76 and #85): the messages the turn removed
    (Another take's old reply) go and the ones it added come after the stored list, so an edit, delete or
    truncate made while the reply streamed stays; the stored memory and options always win. NotFound if
    the chat was deleted meanwhile."""
    had = set(started_with)
    gone = had - {m.id for m in chat.messages}
    added = [m for m in chat.messages if m.id not in had]
    for _ in range(TRIES):
        fresh = load(t, chat.id)
        out = fresh.model_copy(update={
            "messages": [m for m in fresh.messages if m.id not in gone] + added,
            "mood": chat.mood, "relationship": chat.relationship, "pending_milestone": chat.pending_milestone})
        try:
            return t.chats.save(out, fresh.revision)
        except RevisionClash:
            continue
    raise RevisionClash("the chat kept changing; try again")


def recalled(t: Tenant, chat: Chat, st: ChatSettings, last_user: str) -> tuple:
    """(pairing hits, scenario-chat hits) for what the player just said (companion's chat(), S-10). A pairing
    recalls its turns, facts and evicted bullets, and its story with `story_memory`; a scenario chat, which has
    no pairing memory, recalls from its own past, only with `story_memory`. Sync: run it in a thread."""
    if not st.recall_enabled or not last_user:
        return [], []
    if chat.relationship is None:
        owner = pair_owner(chat.template_id, chat.player_id)
        hits = recall.search(t.chats, owner, recall.TURN_KIND, last_user, st.recall_top_k)
        if st.story_memory:
            hits += recall.search_story(t.chats, owner, last_user)
        return hits, []
    if not st.story_memory:
        return [], []
    owner = chat_owner(chat.id)
    return [], (recall.search(t.chats, owner, recall.TURN_KIND, last_user, st.recall_top_k)
                + recall.search_story(t.chats, owner, last_user))


def remembered(pairing: Optional[Pairing], char: str, user: str, hits: List[dict], scene_hits: List[dict]) -> str:
    """The long-term block and the recall block, as one note. The long-term block makes room for recall only
    on a turn that found something, and gets it back when every hit was already in it."""
    lt_budget = memory.LONGTERM_BUDGET_CHARS - (recall.RESERVE_CHARS if hits else 0)
    longterm = memory.longterm_block(pairing.memory, char, user, lt_budget) if pairing else ""
    note = recall.block(hits, memory.LONGTERM_BUDGET_CHARS - len(longterm), longterm) if hits else ""
    if scene_hits:
        note = recall.block(scene_hits, recall.SCENE_RECALL_CHARS)
    if hits and not note and pairing is not None:
        longterm = memory.longterm_block(pairing.memory, char, user)
    return "\n\n".join(p for p in (longterm, note) if p)


CAP_SHARE = 0.7             # a reply this near its token cap may have been cut off by it (tokens are estimated)


def clean_reply(raw: str, char: str, max_tokens: int) -> str:
    """The reply without what isn't the character's: another turn the model went on to write, and a leading
    "Mira:". One the token cap cut off ends at its last whole sentence; a shorter one is left as it ends,
    since a chat line may well end in "~" or an emoji."""
    text = clean_piece(narrator.cut_next_turn(raw), list(dict.fromkeys([char, *char.split()[:1]])))
    if context.message_tokens({"content": text}) >= CAP_SHARE * max_tokens:
        # Closed even when it ends in "...": the cap can fall there with a quote still open.
        text = narrator._close(narrator.drop_unfinished(text))
    return text


def earlier_lines(chat: Chat) -> List[str]:
    """The turns the prompt shows, but for the message being answered (quoting it back isn't copying)."""
    turns = [m for m in chat.messages[chat.memory.last_summarized_index:] if m.role != "system"]
    if turns and turns[-1].role == "user":
        turns = turns[:-1]
    return [prompt.shown(m) for m in turns]


async def turn(t: Tenant, model: Model, chat_id: str, req: ChatTurn, context_tokens: int,
               jobs=None, note: str = "") -> AsyncIterator[dict]:
    """One reply, streamed as {"token"} items, then {"done"} or {"error"}. `req` comes from `prepare`;
    `note` is the (( note )) it took off, echoed in `done`. {"retry"} means the text so far is dropped and the
    reply starts again. Nothing is saved until the reply is whole, so
    a client that leaves mid-stream cancels the turn unsaved. Once the reply is whole, mood, the relationship
    and its moments move, never on Another take (S-6); recall and long-term memory are S-9 and S-10's."""
    chat = load(t, chat_id)
    template = t.catalog.templates.get(chat.template_id)
    if template is None:
        raise Refused("this chat's character was deleted")
    player = _player(t, chat.player_id)
    card = scene_card(t, chat, template)
    if jobs is not None:
        await jobs.step_aside()             # a memory job running now would delay the reply

    started_with = [m.id for m in chat.messages]
    retake_of: List[str] = []
    if req.regenerate:
        if chat.messages and chat.messages[-1].role == "char":
            last = chat.messages.pop()
            retake_of = list(last.swipes or [last.content])
    elif not req.continue_turn:
        chat.messages.append(ChatMessage(role="user", content=req.text))
    # What this reply answers, for the guard; Continue and a narration answer nobody's message.
    player_said = chat.messages[-1].content if chat.messages and chat.messages[-1].role == "user" else ""

    minor = card.minor or minors.player(player)              # SHARED_SECRETS_PLAN.md S-8
    intimacy = settings(t).intimacy and not minor
    scenario = chat.relationship is not None
    pairing = None if scenario else t.chats.pairing(chat.template_id, chat.player_id)
    rel = chat.relationship if scenario else pairing.relationship
    if minor:
        rel = bond.plain(rel)
        if minors.unsuited(chat.pending_milestone):
            chat.pending_milestone = ""
    power, social = bond.context(rel, template)
    rel_note, boundary = bond.notes(bond.capped(rel, card.rating), card.name, player.name, power, social, bond.pronouns(template),
                                  intimacy, minor)
    if not req.regenerate and chat.pending_milestone:
        rel_note += " MILESTONE MOMENT — " + chat.pending_milestone
        chat.pending_milestone = ""
    had = list(pairing.memory.moments) if pairing else []
    moment = bond.moment_note(had, card.name, player.name)
    if moment:
        rel_note += " " + moment
    # What the character remembers of the player from earlier chats (S-9), and what of it, or of a scenario
    # chat's own past, is about what was just said (S-10). Recall shares the long-term block's budget.
    st = settings(t)
    last_user = next((m.content for m in reversed(chat.messages) if m.role == "user" and m.content), "")
    hits, scene_hits = await asyncio.to_thread(recalled, t, chat, st, last_user)
    stage = R._stage_rank(rel)
    lore_card = recall.with_found_lore(card, await asyncio.to_thread(
        recall.find_lore, t.chats, chat_owner(chat.id), card.lore, chat.messages, stage, req.direction))
    longterm = remembered(pairing, card.name, player.name, hits, scene_hits)
    trimmed: list = []
    cut: list = []
    messages = prompt.build_messages(lore_card, player, chat, relationship_note=rel_note, boundary_note=boundary,
                                     longterm_note=longterm,
                                     stage_rank=stage,
                                     context_tokens=context_tokens, trimmed=trimmed, cut=cut,
                                     retake_of=retake_of or None, direction=req.direction)
    if trimmed and trimmed[0]:
        print(f"[context] dropped {trimmed[0]} oldest turn(s) of chat {chat.id[:8]} to fit {context_tokens} tokens",
              flush=True)
    if cut:
        print(f"[context] system block of chat {chat.id[:8]} too big for {context_tokens} tokens; left out: "
              f"{', '.join(cut)}", flush=True)
    params = prompt.kobold_params(chat, card, messages, [player.name, card.name, *(p["name"] for p in card.people)])
    # Stop if the model starts writing the player's turn.
    params["stop"] = list(params.get("stop") or []) + [f"\n{player.name}:", f"\n{player.name} —"]

    # A reply that comes up empty or plays an earlier one again is written once more, as a campaign's turn is
    # (campaign.service.generate; D-31). A copied line or two is only cut.
    earlier = earlier_lines(chat)
    prompted, retried, copied_before = messages, False, False
    while True:
        acc = ""
        try:
            async for tok in model.chat_generate_stream(prompted, params):
                acc += tok
                if minor and minors.crosses(acc):          # stopped here, and nothing of it is saved
                    print(f"[chat] a reply in chat {chat.id[:8]} with a minor in it was stopped", flush=True)
                    yield {"error": minors.REFUSED}
                    return
                yield {"token": tok}
        except Exception as exc:  # noqa: BLE001 — the backend's failure goes to the client
            yield {"error": str(exc)}
            return
        reply = clean_reply(acc, card.name, params["max_tokens"])
        if not reply:
            if retried:
                yield {"error": "the model wrote nothing; try again"}
                return
            retried = True
            print(f"[chat] the reply in chat {chat.id[:8]} came up empty, writing it once more", flush=True)
            yield {"retry": {"empty": True}}
            continue
        run = narrator.copied_run(reply, earlier)
        if not run:
            break
        # With a speaker on the segment, cut_copies never reads the campaign's state.
        copies = narrator.cut_copies([{"speaker": card.name, "text": reply}], earlier, None)
        rest = copies.segments[0]["text"].strip() if copies.segments else ""
        if rest and not copies.replay:
            reply = rest
            break
        if copied_before:                   # the second take copies too: keep it, don't loop
            if rest and len(rest.split()) * 2 >= len(reply.split()):
                reply = rest
            break
        retried = copied_before = True
        print(f"[chat] the reply in chat {chat.id[:8]} copies an earlier one, writing it once more", flush=True)
        yield {"retry": {"copied": run}}
        prompted = narrator.retry_note(messages, run, player.name)
    # Guard the player's character: the option read fresh, so a box ticked mid-reply counts.
    tidied = False
    live = t.chats.load(chat.id)
    if live is None:
        yield {"error": "chat not found"}
        return
    if live.options.guard_user:
        drop = await guard.guard_sentences(model, reply, player, writer=card.name,
                                           writer_pronouns=template.pronouns, action=player_said)
        guarded = remove_sentences(reply, drop) or reply
        tidied, reply = guarded != reply, guarded
    swipes = retake_of + [reply]
    msg = ChatMessage(role="char", content=reply, swipes=swipes, swipe_index=len(swipes) - 1)

    # The feeling that moves mood and the relationship; none of it on Another take (no double count).
    toasts: List[str] = []
    held: Optional[List[episodic.Moment]] = None
    if not req.regenerate:
        feel = await bond.feel_of(model, reply)
        if minor and feel == "desire":
            feel = "neutral"
        bond.move_mood(chat.mood, feel)
        before = episodic.axes(rel)
        fired = await bond.advance(model, rel, feel, reply, power, social, intimacy, minor, card.rating)
        for m in fired:
            toasts.append(bond.fill(m["toast"], card.name, player.name))
            beat = bond.fill(m["beat"], card.name, player.name)
            chat.pending_milestone = (chat.pending_milestone + " " + beat).strip()
        if scenario:
            chat.relationship = rel             # saved with the chat; a scenario chat keeps no moments
        else:
            # A reply that moved the relationship sharply, or crossed a milestone, is kept as a moment.
            said = "" if req.continue_turn else next(
                (m.content for m in reversed(chat.messages) if m.role == "user" and m.content), "")
            mem = episodic.PersonMemory(moments=list(had))
            episodic.record_moment(mem, before, rel, emotion=feel or "", said=said, reply=reply, name=card.name,
                                   at=len(chat.messages), milestone=",".join(m["id"] for m in fired))
            held = mem.moments
    chat.messages.append(msg)
    try:
        saved = save_turn(t, chat, started_with)
        if pairing is not None and not req.regenerate:
            save_bond(t, chat, rel, had, held)
    except (NotFound, RevisionClash) as exc:
        yield {"error": str(exc)}
        return
    if jobs is not None:                    # the summary runs after `done`, never holding it (S-8)
        memory.spawn(jobs, t, model, chat.id, context_tokens)
    done = {"message_id": msg.id, "mood": saved.mood.mood, "valence": saved.mood.valence,
            "relationship": bond.summary(bond.capped(rel, card.rating), intimacy, minor), "revision": saved.revision}
    if toasts:
        done["milestones"] = toasts
    if reply != acc.strip():                # the client swaps the streamed text for what was saved
        done["content"] = reply
    if tidied:
        done["tidied"] = True
    if note:
        done["note"] = note
    yield done


# ---- the narrator, Write for me and suggestions (S-5) ----
NARRATOR_NAMES = ["Narrator", "Narration", "Game Master", "GM"]


def _scene(t: Tenant, chat_id: str):
    """(chat, card, player, stage rank) for a scene prompt."""
    chat = load(t, chat_id)
    template = t.catalog.templates.get(chat.template_id)
    if template is None:
        raise Refused("this chat's character was deleted")
    return chat, scene_card(t, chat, template), _player(t, chat.player_id), R._stage_rank(relationship_of(t, chat))


async def with_lore(t: Tenant, chat: Chat, card: prompt.Card, stage: int, extra: str = "") -> prompt.Card:
    """The card with the lore the recent conversation is about switched on (S-10); never saved."""
    return recall.with_found_lore(card, await asyncio.to_thread(
        recall.find_lore, t.chats, chat_owner(chat.id), card.lore, chat.messages, stage, extra))


def scene_parts(t: Tenant, chat_id: str, direction: str = ""):
    """Checked before a stream starts: 404, 400."""
    parts = _scene(t, chat_id)
    if minors.crosses(direction) and (parts[1].minor or minors.player(parts[2])):
        raise Refused(minors.REFUSED)
    return parts


async def _stream(model: Model, messages: list, params: dict, acc: list, minor: bool = False) -> AsyncIterator[dict]:
    acc.append("")
    async for tok in model.chat_generate_stream(messages, params):
        acc[0] += tok
        if minor and minors.crosses(acc[0]):
            raise Refused(minors.REFUSED)
        yield {"token": tok}


async def narrate(t: Tenant, model: Model, chat_id: str, req: SceneRequest, jobs=None,
                  context_tokens: int = 0) -> AsyncIterator[dict]:
    """A narrator's beat, streamed, then saved as a `narrator` message onto a fresh read; `replace`
    re-rolls a trailing narration. Mood and the relationship are never touched. A client that leaves
    mid-stream saves nothing."""
    chat, card, player, stage = _scene(t, chat_id)
    if jobs is not None:
        await jobs.step_aside()
    replace_id = ""
    if req.replace and chat.messages and chat.messages[-1].role == "narrator":
        replace_id = chat.messages.pop().id              # the narration it replaces
    messages = prompt.build_narrator_messages(await with_lore(t, chat, card, stage, req.direction), player, chat,
                                              req.direction, stage)
    # No blank-line stop: a side character's line usually opens its own paragraph (that stop cut 7
    # of 8 of them); trim_narration drops a later paragraph that writes her or the player instead.
    params = prompt.scene_params(chat, 220, [f"\n{card.name}:", f"\n{player.name}:"])
    acc: list = []
    try:
        async for item in _stream(model, messages, params, acc, card.minor or minors.player(player)):
            yield item
    except Exception as exc:  # noqa: BLE001
        yield {"error": str(exc)}
        return
    text = prompt.trim_narration(clean_piece(narrator.cut_next_turn(acc[0]), NARRATOR_NAMES), card.name, player.name)
    live = t.chats.load(chat.id)
    if live is not None and not live.options.allow_side_characters:
        text = prompt.strip_dialogue(text)
    if not text:
        yield {"error": "the narrator came up empty — try again"}
        return
    msg = ChatMessage(role="narrator", content=text)

    def fn(c: Chat):
        if replace_id and c.messages and c.messages[-1].id == replace_id:
            c.messages.pop()
        c.messages.append(msg)
    try:
        saved, _ = change(t, chat.id, fn)
    except (NotFound, RevisionClash) as exc:
        yield {"error": "that chat no longer exists" if isinstance(exc, NotFound) else str(exc)}
        return
    if jobs is not None:
        memory.spawn(jobs, t, model, chat.id, context_tokens)
    yield {"message_id": msg.id, "text": text, "revision": saved.revision}


async def draft(t: Tenant, model: Model, chat_id: str, req: SceneRequest, jobs=None) -> AsyncIterator[dict]:
    """The player's next message, written for the composer in their own style. Nothing is saved."""
    chat, card, player, stage = _scene(t, chat_id)
    if jobs is not None:
        await jobs.step_aside()
    messages = prompt.build_draft_messages(await with_lore(t, chat, card, stage, req.direction), player, chat,
                                           req.direction, stage)
    # One paragraph: past a blank line the model moved on to the character's side of the scene.
    params = prompt.scene_params(chat, 200, [f"\n{card.name}:", "\nNarrator:", "\n\n"])
    acc: list = []
    try:
        async for item in _stream(model, messages, params, acc, card.minor or minors.player(player)):
            yield item
    except Exception as exc:  # noqa: BLE001
        yield {"error": str(exc)}
        return
    yield {"text": clean_piece(narrator.cut_next_turn(acc[0]), [player.name])}


async def suggest(t: Tenant, model: Model, chat_id: str, jobs=None) -> dict:
    """Up to three things the player could do next: only with the chat's `suggest_actions` on and the
    character's reply or a narration last. Nothing is saved; a failed call gives none."""
    chat, card, player, stage = _scene(t, chat_id)
    shown = [m for m in chat.messages if m.role != "system"]
    if not chat.options.suggest_actions or not shown or shown[-1].role not in ("char", "narrator"):
        return {"actions": []}
    if jobs is not None:
        await jobs.step_aside()
    try:
        out = await model.generate_answer(prompt.build_suggest_prompt(await with_lore(t, chat, card, stage),
                                                                      player, chat, stage),
                                          {"max_length": 80, "temperature": 0.8, "top_p": 0.95, "rep_pen": 1.05})
    except Exception:  # noqa: BLE001
        return {"actions": []}
    minor = card.minor or minors.player(player)
    return {"actions": [a for a in prompt.parse_suggestions(out, card.name, player.name)
                        if not (minor and minors.crosses(a))]}

