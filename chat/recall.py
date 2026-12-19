"""Recall for chats (WHIMSY_CHAT_PLAN.md S-10): companion's semantic recall, story memory and lore found by
meaning, over the chat store's recall rows instead of companion's index files.

**The indexes.** A pairing (`pair_owner`) and a scenario chat (`chat_owner`) each have two, as store kinds:
- `turn`: the player's own turns (never the character's: her replies restate them and drag the gate's median
  up), and for a pairing its facts (re-indexed whole on every edit) and the long-term bullets evicted past
  the cap. At most MAX_VECTORS rows; past it the oldest turns go, never facts.
- `story` (D-26): per folded stretch, one short episode note (a model call) and the world lines (no call:
  narrator beats, and the character's sentences that name someone or something else). Its own index, so its
  own gate: at most STORY_MAX_ENTRIES, oldest world lines first, then episodes.
A row's key starts with the time it was added, so the store's key order is the order they were written.

**The search** is Muninn's `index_search` over rows already loaded: a query of at least 3 words, an index of
at least 3 rows, and a best hit at 0.45 standing 0.10 above the median; story hits need 8 rows and 0.55.

**Lore found by meaning** (companion #20): a keyless lorebook entry open at this stage is switched on for one
prompt when the recent messages are about it in other words: `campaign.recall.find_lore`'s gate, with its
vectors cached per chat (kind `lore`, keyed by each entry's text).

Best effort throughout: no embedder, or a failure, means nothing indexed and nothing found. The embedder is
sync and slow, so callers on the event loop run these in a thread.
"""
from __future__ import annotations

import dataclasses
import re
import time
from datetime import datetime
from typing import Iterable, List, Optional

import numpy as np
from muninn import consolidate as _consolidate
from muninn import embeddings
from muninn import fold as _fold
from muninn import recall as mrecall
from muninn.checks import clean_memory
from muninn.fold import FOLD_CONTEXT_TOKENS, fold_budget

from campaign import recall as crecall
from campaign.models import LoreEntry
from chat import prompt

TURN_KIND, STORY_KIND, LORE_KIND = "turn", "story", "lore"
TOP_K = mrecall.RECALL_TOP_K
MAX_VECTORS = mrecall.RECALL_MAX_VECTORS
MAX_CHARS = mrecall.RECALL_MAX_CHARS
MIN_TEXT = mrecall.RECALL_MIN_TEXT
RESERVE_CHARS = mrecall.RECALL_RESERVE_CHARS
STORY_TOP_K = 2              # story hits per turn, on top of the turn hits
STORY_MAX_ENTRIES = 800      # per owner; oldest world lines go first, then oldest episodes
STORY_MIN_ENTRIES = 8        # a smaller index makes the margin gate unreliable
STORY_MIN_SCORE = 0.55       # companion's probe: relevant 0.55-0.75, chit-chat up to 0.52
WORLD_MAX_PER_PASS = 12
EPISODE_MAX_TOKENS = 160
SCENE_RECALL_CHARS = 900     # a scenario chat's recall block (it has no long-term block to share)


def _log(what: str, exc: Exception) -> None:
    print(f"[recall] {what} skipped: {exc}", flush=True)


def available() -> bool:
    return crecall.available()


# ---- the index over the store's rows (muninn.recall's index_add / index_search) ----
_seq = [0]


def _key() -> str:
    _seq[0] = (_seq[0] + 1) % 10000
    return f"{time.time_ns():020d}-{_seq[0]:04d}"


def index_add(store, owner: str, kind: str, entries: List[dict], replace_kind: Optional[str] = None,
              max_vectors: Optional[int] = MAX_VECTORS, evict_kinds: tuple = ("turn",)) -> bool:
    """Embed `entries` ([{text, kind}]) and add them to `owner`'s `kind` index. `replace_kind`: drop every
    row of that entry kind first (facts). Past `max_vectors` the oldest rows of `evict_kinds` go, the first
    kind before the next; other kinds never do. True if it wrote. Never raises."""
    try:
        if not available():
            return False
        entries = [e for e in entries if (e.get("text") or "").strip()]
        if not entries and replace_kind is None:
            return False
        meta = [{"text": " ".join(e["text"].split())[:MAX_CHARS], "kind": e.get("kind", "turn"),
                 "created_at": datetime.now().isoformat()} for e in entries]
        fresh = embeddings.encode([m["text"] for m in meta]) if meta else []
        rows = store.recall_rows(owner, kind)
        if replace_kind:
            gone = [r["key"] for r in rows if r["meta"].get("kind") == replace_kind]
            store.recall_drop(owner, kind, gone)
            rows = [r for r in rows if r["key"] not in set(gone)]
        new = [{"key": _key(), "vector": crecall.to_bytes(v), "meta": m} for m, v in zip(meta, fresh)]
        if new:
            store.recall_add(owner, kind, new)
        drop = evicted(rows + new, max_vectors, evict_kinds)
        if drop:
            store.recall_drop(owner, kind, drop)
        return True
    except Exception as exc:  # noqa: BLE001 — best effort
        _log("index_add", exc)
        return False


def evicted(rows: List[dict], limit: Optional[int], kinds: tuple) -> List[str]:
    """Keys to drop so `rows` fit `limit`: the oldest of kinds[0] first, then of kinds[1]; kinds not named never
    go, so the index may stay over (muninn.recall's `_evict`)."""
    if limit is None or len(rows) <= limit:
        return []
    order = [r["key"] for k in kinds for r in rows if r["meta"].get("kind") == k]
    return order[:len(rows) - limit]


def passes_gate(sims) -> bool:
    """Muninn's relevance gate over one query's scores: enough entries, and the best clears the score floor
    and stands the margin above the median (the pinned Muninn has it only inside index_search)."""
    if len(sims) < mrecall.RECALL_MIN_INDEX:
        return False
    best = float(sims.max())
    return best >= mrecall.RECALL_MIN_SCORE and best - float(np.median(sims)) >= mrecall.RECALL_MIN_MARGIN


def count(store, owner: str, kind: str) -> int:
    try:
        return len(store.recall_rows(owner, kind))
    except Exception:  # noqa: BLE001
        return 0


def search(store, owner: str, kind: str, query: str, top_k: int = TOP_K) -> List[dict]:
    """Muninn's index_search over `owner`'s `kind` rows. Never raises."""
    try:
        if not available() or len((query or "").split()) < mrecall.RECALL_MIN_QUERY_WORDS:
            return []
        rows = store.recall_rows(owner, kind)
        if len(rows) < mrecall.RECALL_MIN_INDEX:
            return []
        vectors = np.stack([crecall.from_bytes(r["vector"]) for r in rows])
        sims = vectors @ np.asarray(embeddings.encode([query], is_query=True)[0], dtype=np.float32)
        if not passes_gate(sims):
            return []
        return [{**rows[i]["meta"], "score": float(sims[i])} for i in np.argsort(-sims)[:top_k]
                if float(sims[i]) >= mrecall.RECALL_MIN_SCORE]
    except Exception as exc:  # noqa: BLE001
        _log("search", exc)
        return []


def search_story(store, owner: str, query: str) -> List[dict]:
    """Episodes and world lines: their own gate, on top of the turn index's."""
    if count(store, owner, STORY_KIND) < STORY_MIN_ENTRIES:
        return []
    return [h for h in search(store, owner, STORY_KIND, query, STORY_TOP_K) if h["score"] >= STORY_MIN_SCORE]


def drop_all(store, owner: str, kinds: Iterable[str]) -> None:
    for kind in kinds:
        try:
            store.recall_drop(owner, kind, [r["key"] for r in store.recall_rows(owner, kind)])
        except Exception as exc:  # noqa: BLE001
            _log("drop", exc)


block = mrecall.recall_block


# ---- what gets indexed ----
def shown(m) -> str:
    return m.swipes[m.swipe_index] if (m.role == "char" and m.swipes and 0 <= m.swipe_index < len(m.swipes)) \
        else (m.content or "")


def turn_entries(messages, user_name: str) -> List[dict]:
    """The player's own turns, as the turn index stores them."""
    return [{"text": f"{user_name}: {m.content}", "kind": "turn"} for m in messages
            if m.role == "user" and m.content and len(m.content.strip()) >= MIN_TEXT]


def fact_entries(facts) -> List[dict]:
    return [{"text": f.text, "kind": "fact"} for f in facts if (f.text or "").strip()]


EPISODE_PROMPT = (
    "Below is part of an ongoing roleplay between {char} and {user}. You are not in the story; "
    "you are noting what happened in it.\n\nStory:\n{transcript}\n\n"
    # Restated after the transcript: with it only above, the model carried on the scene instead.
    "[Do not continue the story. In one or two plain sentences, in the past tense and the third "
    "person, write what happened in the part above: who did what, where, and what changed. Name "
    "people, places and things exactly as the story does. No dialogue, no quotation marks, no "
    "*actions*, no commentary.]\nWhat happened:"
)
# An answer that is story, not a note about it: a speaker label, an *action*, quoted speech.
_NOT_EPISODE = re.compile(r"^\s*[\w .'’-]{1,40}:\s|\*|[\"“”]")
_SENT = re.compile(r"(?<=[.!?…])[\"”’*]*\s+")
_CAP = re.compile(r"[A-Z][\w'’-]+")
# Capitalised words that are not names: openers, pronouns, titles of address.
_NOT_NAME = {
    "i", "a", "an", "the", "he", "she", "they", "it", "we", "you", "his", "her", "their", "its",
    "our", "your", "my", "this", "that", "these", "those", "there", "here", "then", "when",
    "after", "before", "but", "and", "or", "so", "if", "yes", "no", "oh", "ah", "well", "not",
    "what", "why", "how", "who", "where", "mr", "mrs", "ms", "sir", "madam", "miss", "lord", "lady",
}


def _names_other_than(sentence: str, own: set) -> bool:
    """Does the sentence name someone or something besides the two of them? A capitalised word counts when
    it isn't the sentence's first word or a common opener."""
    first = (re.match(r"[^A-Za-z]*([A-Za-z][\w'’-]*)", sentence) or [None, ""])[1]
    for w in _CAP.findall(sentence):
        lw = re.sub(r"['’]s?$", "", w.lower())
        # "I'm", "We've": a pronoun with a contraction, not a name.
        if w == first or lw in _NOT_NAME or re.split(r"['’]", lw)[0] in _NOT_NAME or lw in own:
            continue
        return True
    return False


def world_lines(messages, char_name: str, user_name: str) -> List[str]:
    """Story details worth recalling, no model call: narrator beats whole, and the sentences of her replies
    that name someone or something other than the two of them."""
    own = {w.lower() for n in (char_name, user_name) for w in (n or "").split()}
    out: List[str] = []
    for m in messages:
        text = prompt.substitute_macros(shown(m), char_name, user_name).strip()
        if m.role == "narrator" and len(text) >= MIN_TEXT:
            out.append(f"Narrator: {text}")
        elif m.role == "char":
            for s in _SENT.split(text.replace("*", "")):
                s = " ".join(s.split()).strip('"“”')
                if len(s) >= MIN_TEXT and _names_other_than(s, own):
                    out.append(f"{char_name}: {s}")
    return out[-WORLD_MAX_PER_PASS:]


def _unwrap_summary(line: str) -> str:
    """`*Mira and Jonah hired Pell…*` -> the sentence; `*She glances at the map.*` stays (and is dropped as
    story): a summary names who acted, an action opens with a pronoun."""
    t = line.strip()
    if len(t) > 2 and t[0] == t[-1] == "*" and t.count("*") == 2:
        inner = t[1:-1].strip()
        first = (re.match(r"[A-Za-z][\w'’-]*", inner) or [""])[0]
        if first[:1].isupper() and first.lower() not in _NOT_NAME:
            return inner
    return line


def _whole_sentences(text: str, limit: int) -> str:
    """At most `limit` characters, ending at a sentence end; a first sentence already too long ends at a
    word, with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    out = ""
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if len(out) + len(sent) + 1 > limit:
            break
        out = f"{out} {sent}".strip()
    return out or text[:limit - 1].rsplit(" ", 1)[0] + "…"


async def episode_note(model, transcript: str, char_name: str, user_name: str, when: str = "") -> str:
    """One short "what happened in this stretch" note, or "" (nothing happened, or junk)."""
    ask = EPISODE_PROMPT.format(char=char_name, user=user_name, transcript=transcript)
    try:
        text = await model.generate_answer(ask, {"max_length": EPISODE_MAX_TOKENS, "temperature": 0.4,
                                                 "top_p": 0.9, "rep_pen": 1.05})
    except Exception:  # noqa: BLE001
        return ""
    if _consolidate.says_none(text):
        return ""
    text = "\n".join(_unwrap_summary(ln) for ln in (text or "").splitlines())
    text, junk = clean_memory(text, transcript=transcript, prompt=ask, speakers=[char_name, user_name])
    lines = [ln.strip(" -•") for ln in text.splitlines() if ln.strip(" -•")]
    lines = [ln for ln in lines if not ln.lower().startswith("where things stand") and not ln.rstrip().endswith(":")]
    story = [ln for ln in lines if _NOT_EPISODE.search(ln)]
    if junk or story:
        print(f"[memory] episode: dropped {len(junk) + len(story)} line(s)", flush=True)
    note = _whole_sentences(" ".join(ln for ln in lines if ln not in story), MAX_CHARS - 24)
    if note and note[-1] not in ".!?…":
        note = " ".join(re.split(r"(?<=[.!?…])\s+", note)[:-1])   # a fragment: the finished sentences before it
    if len(note) < MIN_TEXT:
        return ""
    return (f"Earlier ({when}): " if when else "Earlier: ") + note


async def story_entries(model, messages, char_name: str, user_name: str, transcript: str) -> List[dict]:
    """One fold pass's story: its world lines and one episode note. Returned, not written: a fold a turn
    interrupts stores nothing and runs again, so writing as it went would index a pass twice."""
    entries = [{"text": t, "kind": "world"} for t in world_lines(messages, char_name, user_name)]
    note = await episode_note(model, transcript, char_name, user_name, when=datetime.now().strftime("%b %-d"))
    if note:
        entries.append({"text": note, "kind": "episode"})
    return entries


def story_add(store, owner: str, entries: List[dict]) -> bool:
    """index_add for a story index, capped at STORY_MAX_ENTRIES, world lines evicted first."""
    if not entries:
        return False
    return index_add(store, owner, STORY_KIND, entries, max_vectors=STORY_MAX_ENTRIES,
                     evict_kinds=("world", "episode"))


def fit(text: str, budget: int) -> str:
    """`text` in `budget` characters: whole, or its start and end (an episode note on a whole turn)."""
    if len(text) <= budget:
        return text
    half = max(budget // 2 - 3, 1)
    return text[:half] + "\n[…]\n" + text[-half:]


async def scene_story(model, messages, start: int, end: int, char_name: str, user_name: str, render,
                      label, context_tokens: int = FOLD_CONTEXT_TOKENS) -> List[dict]:
    """A scenario chat's story of turns [start, end): one pass at a time, one episode per turn however many
    pieces it takes."""
    if end <= start:
        return []
    budget = fold_budget(context_tokens)

    async def step(story: list, p: _fold.Pass) -> list:
        if p.final:
            story += await story_entries(model, p.messages, char_name, user_name, fit(p.text, budget))
        return story
    run = await _fold.drive(messages, start, end, render, step, [], budget=budget, clone=list, label=label)
    return run.state


# ---- lore found by meaning (companion's services/lore_recall, #20) ----
QUERY_TURNS = crecall.LORE_QUERY_TURNS
QUERY_CHARS = crecall.LORE_QUERY_CHARS


def lore_candidates(entries: Iterable[LoreEntry], stage_rank: int = 99) -> List[LoreEntry]:
    """Keyless entries open at this relationship stage."""
    out = []
    for e in entries:
        stage = prompt._min_stage(e)
        if stage and (prompt.STAGE_ORDER.index(stage) if stage in prompt.STAGE_ORDER else 0) > stage_rank:
            continue
        if crecall.keyless(e):
            out.append(e)
    return out


def queries(messages, extra: str = "") -> List[str]:
    """`extra` (a note, a direction), then the last few messages newest first, each its own query: joined,
    her long replies drowned the line that was about something."""
    said = [m for m in messages if m.role != "system" and (m.content or "").strip()]
    out = [" ".join((extra or "").split())]
    out += [" ".join(shown(m).split())[:QUERY_CHARS] for m in reversed(said[-QUERY_TURNS:])]
    return [q for q in out if len(q.split()) >= crecall.LORE_MIN_WORDS]


def find_lore(store, owner: str, entries: Iterable[LoreEntry], messages, stage_rank: int = 99,
              extra: str = "") -> List[str]:
    """Ids of the keyless entries the recent conversation is about, best first. Never raises."""
    try:
        cands = lore_candidates(entries, stage_rank)
        if not cands or not available():
            return []
        return crecall.find_lore(store, owner, cands, queries(messages, extra))
    except Exception as exc:  # noqa: BLE001 — lore is never worth a failed turn
        _log("lore", exc)
        return []


def with_found_lore(card: prompt.Card, found: List[str]) -> prompt.Card:
    """An unsaved copy of the card with the found entries switched on for this prompt."""
    if not found:
        return card
    ids = set(found)
    return dataclasses.replace(card, lore=[e.model_copy(update={"constant": True}) if e.id in ids else e
                                           for e in card.lore])
