"""A chat's memory (WHIMSY_CHAT_PLAN.md S-8): the rolling summary, the job that writes it after a turn, and
the memory editor's merge rules. Companion's services/memory.py `summarize` and main.py `_memory_job`,
`_apply_memory`, `_summary_moved`, `_merged_summary`, `set_memory` and `put_character_memory` at 77cb735.

The summary ROLLS (`muninn.rolling`): each pass appends notes for its new turns only, and past the
summary's size its oldest notes are condensed. A refused pass (story-shaped, empty, the prompt echoed)
changes nothing. The passes are `muninn.fold.drive`'s: a turn too long for one pass is folded in pieces
and committed only whole.

The job runs after `done`, one per chat at a time (campaign.jobs.MemoryJobs, which a turn makes step
aside). It works on its own copy and writes only `summary` and `last_summarized_index`, onto a fresh read
at that read's revision, and only if neither moved since it started and the turns it folded are unchanged;
otherwise it drops its result and a later turn redoes it. The long-term fold (S-9) and a scenario chat's
own recall (S-10) join it later.
"""
from __future__ import annotations

from datetime import datetime
import asyncio
import re
from typing import List, Optional

from muninn import consolidate as _consolidate
from muninn import facts as _facts
from muninn import fold as _fold
from muninn import rolling as _rolling
from muninn.checks import clean_memory, keep_facts
from muninn.fold import FOLD_CONTEXT_TOKENS, fold_budget

from campaign.ports import NotFound, RevisionClash, SummaryMoved, Tenant
from chat import recall
from chat.models import CharacterMemory, Chat, ChatSettings, MemoryFact, Pairing, chat_owner, pair_owner
from chat.prompt import speaker, substitute_macros

# Companion's defaults; a project's chat settings (D-8) override them.
SUMMARIZE_AFTER = 24        # start summarizing once this many un-summarized messages accumulate
KEEP_RECENT = 12            # keep this many recent turns verbatim in the live prompt
SUMMARY_MAX_TOKENS = 400    # the summary's size before its oldest notes are condensed
LONGTERM_MAX_FACTS = 40     # hard cap on a pairing's stored facts
LONGTERM_FACT_MAX_CHARS = 200
LABEL_MAX_CHARS = 60        # a speaker name in front of a split turn's later pieces
TRIES = 5

SUMMARY_MOVED = ("was updated while the Memory window was open. Save again to keep "
                 "your text, or Cancel to keep the new one.")


async def _answer_full(model, prompt: str, params: dict) -> tuple:
    """(answer, hit the token cap). A model without generate_answer_full can't say, so it reports not-cut;
    the missing-stand-line repair still covers that case."""
    full = getattr(model, "generate_answer_full", None)
    if full is not None:
        return await full(prompt, params)
    return await model.generate_answer(prompt, params), False


def _log_dropped(where: str, lines: list) -> None:
    if lines:
        print(f"[memory] {where}: dropped {len(lines)} non-memory line(s), e.g. {lines[0][:80]!r}", flush=True)


def needs_summary(chat: Chat, summarize_after: int = SUMMARIZE_AFTER) -> bool:
    return len(chat.messages) - chat.memory.last_summarized_index >= summarize_after


def _transcript(messages, char_name: str, user_name: str) -> str:
    """Speaker-labelled transcript of `messages`, macros substituted. A note only the player sees isn't one."""
    return "\n".join(f"{speaker(m, char_name, user_name)}: {substitute_macros(m.content, char_name, user_name)}"
                     for m in messages if m.role != "system")


def _label(char_name: str, user_name: str):
    """Who a turn's later pieces are from ("Mira (continued): …"), muninn.fold `label=`."""
    return lambda m: speaker(m, char_name, user_name)[:LABEL_MAX_CHARS]


async def summarize(model, chat: Chat, char_name: str, user_name: str,
                    summarize_after: int = SUMMARIZE_AFTER, keep_recent: int = KEEP_RECENT,
                    max_tokens: int = SUMMARY_MAX_TOKENS, context_tokens: int = FOLD_CONTEXT_TOKENS) -> None:
    """Fold older turns into chat.memory.summary (mutates chat). `keep_recent` is capped below
    `summarize_after`, so a fold always covers at least one turn."""
    keep_recent = min(keep_recent, summarize_after - 1)
    if not needs_summary(chat, summarize_after):
        return
    char_name, user_name = char_name or "Companion", user_name or "User"
    start = chat.memory.last_summarized_index
    fold_end = len(chat.messages) - keep_recent
    if fold_end <= start:
        return
    who = f"{char_name} and {user_name}"
    speakers = [char_name, user_name, "Narrator"]

    async def full(prompt, params):
        return await _answer_full(model, prompt, params)

    def render(ms):
        return _transcript(ms, char_name, user_name)

    async def step(summary: str, p: _fold.Pass) -> Optional[str]:
        # The stand line is repaired only on the last pass: each pass replaces the one before.
        last = p.final and not render(chat.messages[p.end:fold_end]).strip()
        res = await _rolling.fold(full, summary, p.transcript, what="this roleplay", who=who, speakers=speakers,
                                  budget_tokens=max_tokens, repair=model.generate_answer if last else None)
        for why in res.refused:
            print(f"[memory] summary pass: {why}", flush=True)
        _log_dropped("summary (names not in the chat)", res.ungrounded)
        if res.summary is None or not res.summary.strip():
            return None      # refused: drive keeps the turns before this one, drops this one's pieces
        return res.summary

    run = await _fold.drive(chat.messages, start, fold_end, render, step, chat.memory.summary,
                            budget=fold_budget(context_tokens), label=_label(char_name, user_name),
                            clone=lambda s: s)
    if run.stopped:          # drive catches every exception, so a bug would otherwise stop each fold quietly
        print(f"[memory] summary of chat {chat.id} stopped at turn {run.end} of {fold_end} ({run.stopped}); "
              f"the rest waits for the next fold", flush=True)
    # The turns that landed stand: last_summarized_index records exactly them (or a system-only range, so
    # it isn't rescanned), and the turns after it stay verbatim until the next try.
    if run.units:
        chat.memory.summary = run.state.strip()
    if run.end > start:
        chat.memory.last_summarized_index = run.end


# ---- the job ----
def basis(chat: Chat) -> tuple:
    return (chat.memory.summary, chat.memory.last_summarized_index, tuple((m.id, m.content) for m in chat.messages))


def apply(t: Tenant, worked: Chat, was: tuple) -> bool:
    """Write the job's summary fields onto a fresh read, if they are still valid there."""
    summary0, index0, msgs0 = was
    summary1, index1 = worked.memory.summary, worked.memory.last_summarized_index
    if (summary1, index1) == (summary0, index0):
        return False
    for _ in range(TRIES):
        fresh = t.chats.load(worked.id)
        if fresh is None:
            return False
        if (fresh.memory.summary, fresh.memory.last_summarized_index) != (summary0, index0):
            return False         # an edit, truncate or clear moved it: theirs wins
        if tuple((m.id, m.content) for m in fresh.messages)[:index1] != msgs0[:index1]:
            return False         # a turn it folded was edited or deleted meanwhile
        fresh.memory.summary, fresh.memory.last_summarized_index = summary1, index1
        try:
            t.chats.save(fresh, fresh.revision)
            return True
        except RevisionClash:
            continue             # a turn landed: its messages don't touch what was folded, so try again
    return False


def chat_settings(t: Tenant) -> ChatSettings:
    return t.catalog.chat_settings.get("chat") or ChatSettings(project_id=t.project_id)


_pair_locks: dict = {}


def pair_lock(t: Tenant, template_id: str, player_id: str) -> asyncio.Lock:
    """One long-term fold per pairing at a time, after a turn or by the sweep, from any of its chats: two
    chats of one pairing folding from the same copy kept the first's history and marked the second's turns
    folded, so they never reached it. Taken after the chat's job lock, never before."""
    return _pair_locks.setdefault(f"{t.project_id}:{template_id}__{player_id}", asyncio.Lock())


def store_fold(t: Tenant, template_id: str, player_id: str, before: CharacterMemory, after: CharacterMemory) -> None:
    """A fold's result onto a fresh read of the pairing, keeping an edit made while it ran (merge_fold)."""
    from chat.service import change_pairing
    change_pairing(t, template_id, player_id, lambda p: merge_fold(p.memory, before, after) or True)


async def fold_pairing(t: Tenant, model, chat: Chat, char_name: str, user_name: str, st: ChatSettings,
                       context_tokens: int, upto: Optional[int] = None, review: bool = False) -> dict:
    """The pairing's long-term fold (and, for the sweep, the review), under its lock, on a fresh read."""
    async with pair_lock(t, chat.template_id, chat.player_id):
        mem = t.chats.pairing(chat.template_id, chat.player_id).memory
        mem.character_id, mem.persona_id = chat.template_id, chat.player_id
        before = mem.model_copy(deep=True)
        pending: dict = {}
        changed = await fold_into_longterm(
            model, mem, chat, char_name, user_name, upto=upto, max_tokens=st.summary_max_tokens,
            extract_facts=st.auto_facts_enabled, max_new_facts=st.auto_facts_max_new,
            context_tokens=context_tokens or FOLD_CONTEXT_TOKENS, consolidate=st.longterm_consolidate,
            story=st.story_memory and recall.available(), pending=pending)
        reviewed = False
        # The review: once per state of the memory, so a chat idle again with nothing new costs no call.
        if review and st.longterm_consolidate and mem.summary and mem.summary != mem.reviewed_summary:
            reviewed = await review_longterm(model, mem, char_name, user_name)
            mem.reviewed_summary = mem.summary
        if changed or mem.reviewed_summary != before.reviewed_summary:
            store_fold(t, chat.template_id, chat.player_id, before, mem)
        if pending:
            await asyncio.to_thread(index_pairing, t, chat.template_id, chat.player_id, pending)
        return {"swept": changed, "reviewed": reviewed}


def index_pairing(t: Tenant, template_id: str, player_id: str, pending: dict) -> None:
    """A stored fold's recall entries (S-10): its facts, its evicted bullets (still recalled when a later
    conversation touches them) and the player's turns into the turn index; its story into the story index."""
    owner = pair_owner(template_id, player_id)
    for part in ("facts", "evicted", "turns"):
        if pending.get(part):
            recall.index_add(t.chats, owner, recall.TURN_KIND, pending[part])
    recall.story_add(t.chats, owner, pending.get("story") or [])


async def record_scene(t: Tenant, model, chat: Chat, char_name: str, user_name: str, start: int, end: int,
                       context_tokens: int) -> int:
    """A scenario chat's own memory (it has no pairing's): turns [start, end), the ones the summary just
    folded out of the live prompt, into the chat's turn and story indexes. How many story entries."""
    if end <= start or not recall.available():
        return 0
    story = await recall.scene_story(model, chat.messages, start, end, char_name, user_name,
                                     lambda ms: _transcript(ms, char_name, user_name), _label(char_name, user_name),
                                     context_tokens or FOLD_CONTEXT_TOKENS)
    owner = chat_owner(chat.id)

    def write():
        recall.index_add(t.chats, owner, recall.TURN_KIND, recall.turn_entries(chat.messages[start:end], user_name))
        recall.story_add(t.chats, owner, story)
    await asyncio.to_thread(write)
    return len(story)


async def maintain(t: Tenant, model, chat_id: str, context_tokens: int) -> bool:
    """The memory work after a turn: the rolling summary, then (not in a scenario chat) the pairing's
    long-term fold of exactly what the summary just took out of the live prompt. Whether a summary was stored."""
    chat = t.chats.load(chat_id)
    if chat is None:
        return False
    template = t.catalog.templates.get(chat.template_id)
    player = t.catalog.players.get(chat.player_id)
    if template is None or player is None:
        return False
    st = chat_settings(t)
    was = basis(chat)
    folded_from = chat.memory.last_summarized_index
    await summarize(model, chat, template.name, player.name, summarize_after=st.summarize_after,
                    keep_recent=st.keep_recent, max_tokens=st.summary_max_tokens,
                    context_tokens=context_tokens or FOLD_CONTEXT_TOKENS)
    if chat.relationship is None:
        await fold_pairing(t, model, chat, template.name, player.name, st, context_tokens,
                           upto=chat.memory.last_summarized_index)
    applied = apply(t, chat, was)
    if applied and chat.relationship is not None and st.story_memory:
        # Only once that fold is stored: one a concurrent edit rejected runs again, and indexing now
        # would index those turns twice.
        await record_scene(t, model, chat, template.name, player.name, folded_from,
                           chat.memory.last_summarized_index, context_tokens)
    return applied


async def sweep(t: Tenant, jobs, model, chat_id: str, context_tokens: int) -> dict:
    """The idle sweep (D-10): fold a finished conversation into the pairing's memory and review it. Run as
    the chat's memory job, so it waits for one running and a turn makes it step aside (storing nothing).
    Idempotent: the client may call it whenever a chat goes quiet."""
    chat = t.chats.load(chat_id)
    if chat is None:
        raise NotFound("chat not found")
    if chat.relationship is not None:
        return {"ok": True, "swept": False, "reviewed": False, "reason": "scenario chat"}
    template = t.catalog.templates.get(chat.template_id)
    player = t.catalog.players.get(chat.player_id)
    if template is None or player is None:
        return {"ok": True, "swept": False, "reviewed": False, "reason": "the chat's character is gone"}

    async def work(k):
        fresh = t.chats.load(chat_id)           # under the chat's job lock
        if fresh is None:
            return {"ok": True, "swept": False, "reviewed": False, "reason": "chat not found"}
        return {"ok": True, **await fold_pairing(t, k, fresh, template.name, player.name, chat_settings(t),
                                                 context_tokens, review=True)}
    yielded = {"ok": True, "swept": False, "reviewed": False, "reason": "yielded to a turn"}
    out = await jobs.run(job_key(t, chat_id), model, work, label=f"chat {chat_id[:8]} sweep", yielded=yielded)
    return out if out is not None else {"ok": False, "swept": False, "reviewed": False, "reason": "failed; see the log"}


def job_key(t: Tenant, chat_id: str) -> str:
    return f"{t.project_id}:chat:{chat_id}"


def spawn(jobs, t: Tenant, model, chat_id: str, context_tokens: int):
    """Start the chat's memory job in the shared MemoryJobs (D-18): one per chat at a time, and a turn of any
    chat or campaign makes it step aside."""
    return jobs.spawn_run(job_key(t, chat_id), model, lambda m: maintain(t, m, chat_id, context_tokens),
                          label=f"chat {chat_id[:8]}")


# ---- the memory editor (companion #75) ----
def summary_moved(stored: str, base, sent) -> bool:
    """A summary edit that would overwrite one written since the editor loaded it. Saving the text the
    editor loaded over a newer one also loses the turns that summary covered: they have left the verbatim
    window, and would be in neither."""
    if base is None or sent is None:
        return False
    sent, base = str(sent).strip(), str(base).strip()
    return sent != base and stored.strip() != base


def merged_summary(stored: str, base, sent) -> str:
    """The summary to store: the sent one only if it changes what the editor loaded."""
    sent = str(sent or "").strip()
    if base is not None and sent == str(base).strip():
        return stored            # untouched in the editor: keep whatever is stored now
    return sent


def merged_pinned(stored: List[str], sent: List[str], base: Optional[List[str]]) -> List[str]:
    sent = [str(x).strip() for x in sent if str(x).strip()]
    if base is None:
        return sent
    had = [str(x).strip() for x in base]
    gone = set(had) - set(sent)
    return [p for p in stored if p not in gone] + [p for p in sent if p not in had and p not in stored]


def merged_facts(stored: List[MemoryFact], sent: list, base: Optional[list]) -> List[MemoryFact]:
    """Facts round-trip by id, so an existing one keeps its `origin` and `created_at`. With `base` (what the
    editor loaded), only its own changes apply: a fact added meanwhile stays, one removed in the editor goes,
    and one a fold evicted meanwhile stays gone unless it was edited."""
    rows = []
    for item in sent:
        item = {"text": item} if isinstance(item, str) else item
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()[:LONGTERM_FACT_MAX_CHARS]
        if text:
            rows.append((str(item.get("id") or ""), text))
    if base is None:
        known = {f.id: f for f in stored}
        out = []
        for fid, text in rows:
            prev = known.get(fid)
            if prev is not None:
                out.append(prev.model_copy(update={"text": text}))
            else:
                out.append(MemoryFact(text=text, origin="user"))
        return out[-LONGTERM_MAX_FACTS:]           # newest wins past the cap: the store stays bounded
    had = {str(f.get("id") or ""): str(f.get("text") or "").strip() for f in base if isinstance(f, dict)}
    had.pop("", None)
    sent_known = {fid: text for fid, text in rows if fid in had}
    new_rows = [text for fid, text in rows if fid not in had]
    ids = {f.id for f in stored}
    out = []
    for f in stored:
        if f.id in had and f.id not in sent_known:
            continue                               # removed in the editor
        out.append(f.model_copy(update={"text": sent_known[f.id]}) if f.id in sent_known else f)
    new_rows += [text for fid, text in sent_known.items() if fid not in ids and text != had[fid]]
    out += [MemoryFact(text=text, origin="user") for text in new_rows]
    return out[-LONGTERM_MAX_FACTS:]


def kept_moments(stored: list, keep: List[str], base: Optional[List[str]]) -> list:
    """Review only: the editor can remove a moment, never write one. One recorded meanwhile stays."""
    keep = set(keep)
    if base is None:
        return [m for m in stored if m.id in keep]
    gone = set(base) - keep
    return [m for m in stored if m.id not in gone]


def edit_pairing(p: Pairing, given: dict) -> None:
    """Apply a pairing-memory edit (`given`: the fields sent) to `p`. Raises SummaryMoved."""
    mem = p.memory
    base = given.get("base")
    if base and "summary" in given and summary_moved(mem.summary, base.get("summary"), given.get("summary")):
        raise SummaryMoved("The history across chats " + SUMMARY_MOVED)
    if "facts" in given and given["facts"] is not None:
        mem.facts = merged_facts(mem.facts, given["facts"], base.get("facts") if base else None)
    if "summary" in given and given["summary"] is not None:
        mem.summary = merged_summary(mem.summary, base.get("summary") if base else None, given["summary"])
    if "moments" in given and given["moments"] is not None:
        mem.moments = kept_moments(mem.moments, given["moments"], base.get("moments") if base else None)
    mem.updated_at = datetime.now().isoformat()


# ---- what the character remembers across chats (S-9; companion's fold_into_longterm and friends) ----
# The pairing's long-term memory: `summary` (bullets), auto and hand-written `facts`, and the fold mark per
# chat (`swept_sessions`). Folded after the rolling summary (what it just folded out of the live prompt) and
# by the idle sweep (a finished conversation). Never for a scenario chat (D-5). Recall indexing (the turns,
# facts and evicted bullets) and story memory are S-10's.
LONGTERM_BUDGET_CHARS = 2400  # ceiling on the injected block, at 8192 context
LONGTERM_SUMMARY_SHARE = 0.6  # of that budget, the share the cumulative history may take
LONGTERM_MAX_BULLETS = 10
LONGTERM_KEEP_BULLETS = 16    # stored; oldest evicted past this
AUTO_FACT_MAX_NEW = 3
AUTO_FACT_DEDUPE_SIM = 0.86   # cosine above this against an existing fact -> drop
EXTRACT_MIN_CHARS = 1000      # an extraction pass reads at least this much, however long Known is

# Every rule below is one companion's 9B model broke (services/memory.py's notes): an essay instead of
# bullets, padding to the cap with invented traits, its own replies recorded, a cancellation kept beside
# the plan it cancelled.
LONGTERM_PROMPT = (
    "You maintain {char}'s durable memory of {user} across all their conversations.\n\n"
    "Rewrite the memory below so it also covers the new events.\n\n"
    "Keep it SHORT. Most conversations add only one or two bullets. Never pad to reach "
    "the limit of {max_bullets}; a four-bullet memory is a good memory.\n\n"
    "- Terse bullets, one line each. No preamble, no closing sentence, no headings.\n"
    "- Record only what was explicitly said, decided, or promised, and only if it stays "
    "true after the conversation ends. Do not infer traits, preferences, or patterns.\n"
    "- Do NOT record {char}'s own replies, acknowledgements, or offers — that {char} "
    "noted, stored, remembered, agreed, or offered something is not a memory.\n"
    "- If the new events change, resolve, or contradict an existing bullet, REPLACE that "
    "bullet. Never keep both versions; drop anything finished or no longer true.\n"
    "- No interpretation, no significance, no scene description, no small talk.\n"
    "- Third person, present tense."
)

# Consolidation (muninn.consolidate): a fold asks only for NEW bullets and appends them; the review runs once
# a chat is finished (the sweep) and may only delete bullets, by number. The pass is NOT shown the memory so
# far: asked for "only the new bullets", the model compared, decided nothing was new and answered NONE.
LONGTERM_NEW_PROMPT = (
    "List what this conversation tells {char} about {user} that will still be true "
    "after it ends: who {user} is, their work, the people and animals in their life, "
    "what they do, like, avoid or fear, and plans or promises still standing (or that "
    "something planned is now off).\n\n"
    "- One terse bullet per thing, third person, present tense. Start with \"- \".\n"
    "- Only what was said outright. Do not infer traits, moods, or patterns.\n"
    "- Nothing {char} said, offered, noted, or agreed to.\n"
    "- No small talk, no scene description, no commentary about the list.\n"
    "- If the conversation contains nothing like that, answer NONE."
)

LONGTERM_REVIEW_PROMPT = (
    "Below is {char}'s numbered memory of {user}, oldest first.\n\n"
    "Which bullets should be deleted? Delete a bullet only if:\n"
    "- a LATER bullet shows it is no longer true (a plan that was cancelled, a situation "
    "that changed) — delete the earlier one, keep the later one. A cancelled plan's "
    "details go with it: its date, its preparations, who was bringing what; or\n"
    "- it says the same thing as another bullet — delete the less complete one.\n"
    "Everything else stays, however old or minor. Most of the time nothing should be "
    "deleted.\n\n"
    "You may think it through first. Then end with exactly one line in this form:\n"
    "DELETE: 3, 5\n"
    "or, if nothing should go:\n"
    "DELETE: NONE"
)

# A wrong auto-fact is worse than a missing one: it persists into every future conversation until someone
# deletes it. So this is reluctant: NONE is a good answer, the cap is small, near-duplicates go in code.
AUTO_FACT_PROMPT = (
    "Extract durable facts about {user} from the conversation below.\n\n"
    "A durable fact stays true for months or years: names, relationships, possessions, "
    "where they live or work, allergies and health constraints, firm preferences and "
    "dislikes, skills, standing commitments.\n\n"
    "Do NOT extract:\n"
    "- anything scheduled, planned, or upcoming. If it has a date, a season, or words "
    "like next, soon, visiting, coming, or planning, it is NOT durable — skip it, even "
    "if it sits in the same sentence as a durable fact.\n"
    "- moods or one-off reactions\n"
    "- anything {char} said, offered, or promised\n"
    "- anything you inferred rather than were plainly told\n"
    "- anything already in Known facts below, in any wording\n\n"
    "One fact per line. No bullets, no numbering, no commentary. Each fact must stand "
    "alone without the conversation. Third person, using the name {user}.\n"
    "At most {max_new}. Fewer is better, and NONE is a good answer — output exactly "
    "NONE if there are no new durable facts."
)


def _dedupe_facts(candidates: List[str], existing: List[str]) -> List[str]:
    """Drop candidates that restate something already stored (muninn.facts; exact match without an embedder)."""
    return _facts.dedupe_facts(candidates, existing, AUTO_FACT_DEDUPE_SIM)


def _known_block(mem: CharacterMemory) -> str:
    known = [f.text for f in mem.facts if f.text.strip()]
    return ("Known facts:\n" + "\n".join(f"- {k}" for k in known) + "\n\n") if known else ""


async def extract_auto_facts(model, mem: CharacterMemory, transcript: str, char_name: str, user_name: str,
                             max_new: int = AUTO_FACT_MAX_NEW) -> List[str]:
    """Durable facts stated in `transcript` and not already stored. [] on any problem."""
    if not transcript.strip():
        return []
    known = [f.text for f in mem.facts if f.text.strip()]
    prompt = (AUTO_FACT_PROMPT.format(char=char_name, user=user_name, max_new=max_new) + "\n\n"
              + _known_block(mem) + f"Conversation:\n{transcript}\n\nNew durable facts:")
    try:
        raw = await model.generate_answer(prompt, {"max_length": 220, "temperature": 0.2, "top_p": 0.9,
                                                   "rep_pen": 1.05})
    except Exception:  # noqa: BLE001
        return []
    candidates = []
    for line in (raw or "").splitlines():
        line = re.sub(r"^\d+[.)]\s*", "", line.strip().lstrip("-*•").strip())
        if not line or line.upper().startswith("NONE") or len(line) < 8:
            continue
        candidates.append(line[:LONGTERM_FACT_MAX_CHARS])
    # Junk lines go before the cap, so they can't take a real fact's slot.
    kept = keep_facts(candidates, prompt=AUTO_FACT_PROMPT.format(char=char_name, user=user_name, max_new=max_new))
    _log_dropped("auto-facts", [c for c in candidates if c not in kept])
    return _dedupe_facts(kept[:max_new], known)


async def fold_into_longterm(model, mem: CharacterMemory, chat: Chat, char_name: str, user_name: str,
                             upto: Optional[int] = None, max_tokens: int = 500, extract_facts: bool = False,
                             max_new_facts: int = AUTO_FACT_MAX_NEW, context_tokens: int = FOLD_CONTEXT_TOKENS,
                             consolidate: bool = False, story: bool = False, pending: Optional[dict] = None) -> bool:
    """Fold the chat's turns up to `upto` (default: all of them, the sweep) into `mem` (mutates it). True if
    it changed. Idempotent: `mem.swept_sessions[chat.id]` is the mark already folded. The passes are
    muninn.fold.drive's, on a copy, committing whole turns only.

    `story`: each turn's story too (an episode note, a model call, and its world lines). `pending`: filled with
    what to index (S-10), from what drive committed: `turns` (the player's), `facts` (new ones that survived
    the cap), `evicted` bullets and `story`. Written by the caller once the fold is stored, so a fold that
    stops or is dropped indexes nothing twice."""
    start = mem.swept_sessions.get(chat.id, 0)
    upto = len(chat.messages) if upto is None else upto
    if upto <= start:
        return False
    char_name, user_name = char_name or "Companion", user_name or "User"
    budget = fold_budget(context_tokens)
    label = _label(char_name, user_name)

    def render(ms):
        return _transcript(ms, char_name, user_name)

    async def step(work: dict, p: _fold.Pass) -> Optional[dict]:
        m = work["mem"]
        instruction = (LONGTERM_NEW_PROMPT.format(char=char_name, user=user_name) if consolidate else
                       LONGTERM_PROMPT.format(char=char_name, user=user_name, max_bullets=LONGTERM_MAX_BULLETS))
        if consolidate:
            prompt = instruction + "\n\n" + f"Conversation:\n{p.transcript}\n\nWhat stays true about {user_name}:"
        else:
            prompt = (instruction + "\n\n" + (f"Existing memory:\n{m.summary}\n\n" if m.summary else "")
                      + f"New events:\n{p.transcript}\n\nUpdated memory:")
        # Raises on a backend error: drive stops and keeps the turns that already landed.
        summary = await model.generate_answer(prompt, {"max_length": max_tokens, "temperature": 0.5, "top_p": 0.9,
                                                       "rep_pen": 1.05})
        nothing_new = consolidate and _consolidate.says_none(summary)
        summary, junk = clean_memory(summary, transcript=p.transcript, prompt=instruction,
                                     speakers=[char_name, user_name])
        _log_dropped("long-term", junk)
        if consolidate:
            new, junk = ([], []) if nothing_new else _consolidate.notes(summary)
            _log_dropped("long-term", junk)
            if not new and not nothing_new:
                return None
            kept, _, out = _consolidate.append(_consolidate.bullets(m.summary), new, LONGTERM_KEEP_BULLETS)
            m.summary = _consolidate.render(kept)
            work["evicted"] += out
        else:
            if not summary.strip():
                return None
            m.summary = summary.strip()
        if not p.final:
            return work           # the rest is per turn: once, on the turn's last piece
        if story:
            work["story"] += await recall.story_entries(model, p.messages, char_name, user_name,
                                                        recall.fit(p.text, budget))
        if extract_facts and work["left"] > 0:
            new_facts: List[str] = []
            # In passes that fit the window, with room for the Known-facts list.
            room = max(budget - len(_known_block(m)), EXTRACT_MIN_CHARS)
            for _end, said in _fold.fold_chunks(p.messages, 0, len(p.messages), render, room, label=label):
                if len(new_facts) >= work["left"]:
                    break
                got = await extract_auto_facts(model, m, said, char_name, user_name,
                                               max_new=work["left"] - len(new_facts))
                new_facts += _dedupe_facts(got, new_facts)
            m.facts += [MemoryFact(text=t, origin="auto") for t in new_facts]
            if new_facts:
                work["left"] -= len(new_facts)
                work["facts"] += new_facts
                print(f"[auto-facts] +{len(new_facts)} for {m.character_id[:8]}", flush=True)
            # Past the cap the oldest AUTO facts go: a hand-written one is never pushed out by one the app chose.
            if len(m.facts) > LONGTERM_MAX_FACTS:
                over = len(m.facts) - LONGTERM_MAX_FACTS
                drop = set(sorted(i for i, f in enumerate(m.facts) if f.origin == "auto")[:over])
                m.facts = [f for i, f in enumerate(m.facts) if i not in drop] if drop else m.facts[-LONGTERM_MAX_FACTS:]
        return work

    work = {"mem": mem, "left": max_new_facts, "evicted": [], "facts": [], "story": []}
    run = await _fold.drive(chat.messages, start, upto, render, step, work, budget=budget, label=label,
                            clone=lambda w: {**w, "mem": w["mem"].model_copy(deep=True),
                                             **{k: list(w[k]) for k in ("evicted", "facts", "story")}})
    if run.stopped:
        print(f"[memory] long-term fold of chat {chat.id} stopped at turn {run.end} of {upto} ({run.stopped}); "
              f"the rest waits for the next fold", flush=True)
    if run.end <= start:
        return False
    if run.units:                 # what was committed, into the caller's object
        for name in type(mem).model_fields:
            setattr(mem, name, getattr(run.state["mem"], name))
    mem.swept_sessions[chat.id] = run.end
    mem.updated_at = datetime.now().isoformat()
    if pending is not None:
        # The facts that SURVIVED the cap: one dropped there would otherwise be recalled while the editor
        # shows no such fact to correct or delete.
        alive = {f.text for f in mem.facts if f.origin == "auto"}
        pending.update(turns=recall.turn_entries(chat.messages[start:run.end], user_name),
                       facts=[{"text": x, "kind": "fact"} for x in run.state["facts"] if x in alive],
                       evicted=[{"text": b, "kind": "memory"} for b in run.state["evicted"]],
                       story=list(run.state["story"]))
    return True


async def review_longterm(model, mem: CharacterMemory, char_name: str, user_name: str, max_tokens: int = 300) -> bool:
    """The consolidation review: delete bullets a later one made untrue, or that repeat another. Once a chat
    is finished (the sweep), never per fold. Only deletes, by number. Any failure leaves the memory as it was."""
    items = _consolidate.bullets(mem.summary)
    if len(items) < 2:
        return False
    prompt = (LONGTERM_REVIEW_PROMPT.format(char=char_name or "Companion", user=user_name or "User") + "\n\n"
              + _consolidate.review_prompt(items))
    try:
        answer = await model.generate_answer(prompt, {"max_length": max_tokens, "temperature": 0.2, "top_p": 0.9})
    except Exception:  # noqa: BLE001
        return False
    kept, gone = _consolidate.drop(items, _consolidate.parse_drops(answer, len(items)))
    if not gone:
        return False
    print(f"[memory] review dropped {len(gone)} bullet(s), e.g. {gone[0][:80]!r}", flush=True)
    mem.summary = _consolidate.render(kept)
    mem.updated_at = datetime.now().isoformat()
    return True


def longterm_block(mem: Optional[CharacterMemory], char_name: str, user_name: str,
                   budget_chars: int = LONGTERM_BUDGET_CHARS) -> str:
    """`mem` as a system-prompt block, or "". The history is cut to its share, whole lines oldest first (it
    is appended to, so its end is newest), and facts are dropped oldest first: an oversized entry costs
    only itself."""
    if mem is None:
        return ""
    facts = [f for f in mem.facts if f.text and f.text.strip()]
    summary = (mem.summary or "").strip()
    if not facts and not summary:
        return ""
    header = f"What {char_name} remembers about {user_name} from previous conversations:"
    budget = max(0, budget_chars - len(header) - (len("Earlier history:\n") if summary else 0))
    if summary:
        cap = int(budget * LONGTERM_SUMMARY_SHARE)
        lines = summary.splitlines()
        while len(lines) > 1 and len("\n".join(lines)) > cap:
            lines.pop(0)
        summary = "\n".join(lines)
        if len(summary) > cap:
            summary = summary[:cap].rsplit(" ", 1)[0].rstrip(",.;:") + " …"
    remaining = budget - len(summary)
    kept: List[str] = []
    for f in reversed(facts):                     # newest first; the oldest are the ones dropped
        line = f"- {f.text.strip()}"
        if len(line) + 1 > remaining:
            continue                              # skip THIS one, don't stop
        kept.append(line)
        remaining -= len(line) + 1
    kept.reverse()
    parts = [header]
    if kept:
        parts.append("\n".join(kept))
    if summary:
        parts.append(f"Earlier history:\n{summary}")
    return "\n".join(parts) if (kept or summary) else ""


def merge_fold(fresh: CharacterMemory, before: CharacterMemory, after: CharacterMemory) -> None:
    """Apply only what a fold changed onto `fresh` (companion's _store_fold): the facts it added or evicted
    (by id), the history and the review mark only if nobody edited them meanwhile, and its fold marks."""
    if fresh.summary == before.summary:
        fresh.summary = after.summary
    if after.reviewed_summary != before.reviewed_summary:
        fresh.reviewed_summary = after.reviewed_summary
    had, has = {x.id for x in before.facts}, {x.id for x in after.facts}
    fresh.facts = [x for x in fresh.facts if x.id not in had - has] + [x for x in after.facts if x.id not in had]
    for sid, idx in after.swept_sessions.items():
        fresh.swept_sessions[sid] = max(fresh.swept_sessions.get(sid, 0), idx)
    fresh.updated_at = after.updated_at
    fresh.character_id = fresh.character_id or after.character_id
    fresh.persona_id = fresh.persona_id or after.persona_id
