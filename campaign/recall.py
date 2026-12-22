"""Recall by meaning (WHIMSY_PARITY_PLAN.md phase 4): lore whose subject a turn is about in other
words (S-14, Whimsy #89), and earlier moments a turn calls back to (S-15). Muninn's embedder (the
int8 BGE model, D-6) turns text into vectors; the campaign store keeps them (D-5: a `recall` table
in Postgres, a file per kind in the file store), so they go with the campaign.

**Lore found by meaning.** A lore entry with no trigger keys used to do nothing. Now each one is
embedded, and each turn the few closest to what's happening (the player's input, the note, the last
turns, each its own query) are switched on for that prompt as if a key had matched; who may know
each is decided afterwards, the same way however it was found. Gated like companion's: a query's
best match must score LORE_MIN_SCORE and stand LORE_MIN_MARGIN above the median, so a turn about
nothing in particular brings in nothing. Vectors are cached per campaign keyed by each entry's text,
so editing an entry embeds only that entry and a removed one drops out.

**Earlier moments** (S-15; Whimsy #98, #133, #160). Every turn the summary covers is indexed, a
paragraph a piece labelled with who speaks, and so is each scene record; each prompt asks the index
about what's happening now (the input and note, then each of the last turns). The narrator may recall
any of it; a core AI only turns they were present or speaking for and scenes they were in
(`memory.witnessed`, named=False), the rule their notes follow, so recall can't leak what they never
saw. Entries carry their event id: a search considers only events on the timeline now, and `sync`
drops entries whose events a rollback undid. A branch has no entries yet; the next memory job
indexes it from its own events. The index has no cap (Whimsy #133). Hits are shown as past, with
where they happened, so the model doesn't answer them as just said (#160). The search's gate is
Muninn's (`muninn.recall.index_search`, its constants), over the campaign store's rows.

Best effort throughout: no embedder, or a failure, means nothing found.
"""
from __future__ import annotations

import hashlib
import logging
from typing import List, Optional

import numpy as np
from muninn import embeddings
from muninn import recall as mrecall

from campaign import memory
from campaign.models import CastMember, Event, LoreEntry, WorldState

log = logging.getLogger(__name__)

LORE_KIND = "lore"
LORE_TOP_K = 3                   # entries found per turn
LORE_PER_QUERY = 1               # from any one query
LORE_BUDGET_CHARS = 900          # of found entries per turn
# Measured with the real BGE model in companion ("Narrative #20"): a line about an entry in other
# words scored 0.55-0.80 and stood 0.15+ above the median; small talk topped out near 0.50-0.64.
LORE_MIN_SCORE = 0.53
LORE_MIN_MARGIN = 0.16
LORE_MARGIN_FROM = 4             # with 1-3 candidates the median says little: score only
LORE_QUERY_TURNS = 3             # recent turns, each a query of its own
LORE_QUERY_CHARS = 500
LORE_MIN_WORDS = 3
LORE_MAX_TEXT = 512              # characters of an entry that are embedded


def available() -> bool:
    try:
        return embeddings.available()
    except Exception:  # noqa: BLE001
        return False


def key_of(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def to_bytes(v) -> bytes:
    return np.asarray(v, dtype=np.float32).tobytes()


def from_bytes(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype=np.float32)


# --------------------------------------------------------------------------
# Lore found by meaning (S-14, Whimsy #89)
# --------------------------------------------------------------------------
def keyless(e: LoreEntry) -> bool:
    """Found by meaning: enabled, with content, no keys, not always on."""
    return e.enabled and bool((e.content or "").strip()) and not e.constant and not any(k.strip() for k in e.keys)


def entry_text(e: LoreEntry) -> str:
    """What is embedded: its name (if any) and content."""
    body = " ".join((e.content or "").split())
    return ((e.name.strip() + ": ") if e.name.strip() else "") + body[:LORE_MAX_TEXT]


def lore_vectors(store, campaign_id: str, texts: List[str]) -> np.ndarray:
    """Vectors for `texts`, from the campaign's cache; the missing ones embedded and stored, and
    cached entries no longer asked for dropped."""
    rows = {r["key"]: from_bytes(r["vector"]) for r in store.recall_rows(campaign_id, LORE_KIND)}
    keys = [key_of(t) for t in texts]
    missing = [(k, t) for k, t in dict(zip(keys, texts)).items() if k not in rows]
    if missing:
        vecs = embeddings.encode([t for _, t in missing])
        store.recall_add(campaign_id, LORE_KIND, [{"key": k, "vector": to_bytes(v), "meta": {"text": t[:80]}}
                                                 for (k, t), v in zip(missing, vecs)])
        rows.update({k: np.asarray(v, dtype=np.float32) for (k, _), v in zip(missing, vecs)})
    stale = sorted(set(rows) - set(keys))
    if stale:
        store.recall_drop(campaign_id, LORE_KIND, stale)
    return np.stack([rows[k] for k in keys])


def find_lore(store, campaign_id: str, entries: List[LoreEntry], texts: List[str]) -> List[str]:
    """Ids of keyless entries the texts are about in other words, best first, within LORE_TOP_K and
    LORE_BUDGET_CHARS. Each text is its own query. Never raises."""
    try:
        cands = [e for e in entries if keyless(e)]
        cands = list({e.id: e for e in cands}.values())
        qs = [q for q in (" ".join((t or "").split())[:LORE_QUERY_CHARS] for t in texts)
              if len(q.split()) >= LORE_MIN_WORDS]
        if not cands or not qs or not available():
            return []
        vectors = lore_vectors(store, campaign_id, [entry_text(e) for e in cands])
        sims_all = vectors @ np.asarray(embeddings.encode(qs, is_query=True), dtype=np.float32).T
        best: dict = {}
        for q in range(sims_all.shape[1]):
            sims = sims_all[:, q]
            top = float(sims.max())
            if top < LORE_MIN_SCORE:
                continue
            if len(cands) >= LORE_MARGIN_FROM and top - float(np.median(sims)) < LORE_MIN_MARGIN:
                continue
            for j in np.argsort(-sims)[:LORE_PER_QUERY]:
                if float(sims[j]) >= LORE_MIN_SCORE:
                    best[int(j)] = max(best.get(int(j), 0.0), float(sims[j]))
        chosen, used = [], 0
        for j in sorted(best, key=lambda j: -best[j])[:LORE_TOP_K]:
            size = len(cands[j].content)
            if used + size > LORE_BUDGET_CHARS:
                continue
            chosen.append(cands[j].id)
            used += size
        return chosen
    except Exception as exc:  # noqa: BLE001 — lore is never worth a failed turn
        log.warning("lore by meaning skipped: %s", exc)
        return []


# --------------------------------------------------------------------------
# Earlier moments (S-15, Whimsy #98, #133, #160)
# --------------------------------------------------------------------------
TURN_KIND = "turn"                # turns and scene records, one index: the gate's median is over both
CHUNK_CHARS = 600                 # one indexed piece: a paragraph or a few short ones
QUERY_TURNS = 2                   # recent turns asked about, each its own query, plus the input
QUERY_CHARS = 500
INPUT_HITS = 3                    # slots for what the player just said (and their note)
RECENT_HITS = 1                   # slots for the last turns
BLOCK_CHARS = 1600
MIN_MARGIN = 0.10                 # Muninn's chat gate; tuned on Whimsy's eval/campaign_memory


def chunks(ev: Event, names: dict, player: str) -> List[str]:
    """A turn as indexed pieces, each labelled with who speaks."""
    if ev.type == "player_action":
        text = " ".join((ev.payload.get("text") or "").split())
        who = names.get(ev.payload.get("actor") or "") or player       # one of several players (#6)
        return [f"{who}: {text[:CHUNK_CHARS]}"] if text else []
    segs = ev.payload.get("segments") or [{"text": ev.payload.get("text", "")}]
    out, cur = [], ""
    for sg in segs:
        body = " ".join((sg.get("text") or "").split())
        if not body:
            continue
        who = names.get(sg.get("member_id")) or sg.get("speaker") or ""
        piece = f"[{who}] {body}" if who else body
        if cur and len(cur) + 1 + len(piece) > CHUNK_CHARS:
            out.append(cur)
            cur = ""
        cur = f"{cur} {piece}".strip() if cur else piece
        while len(cur) > CHUNK_CHARS:
            out.append(cur[:CHUNK_CHARS])
            cur = cur[CHUNK_CHARS:]
    if cur:
        out.append(cur)
    return out


def sync(store, campaign_id: str, state: WorldState, events: List[Event], player: str) -> int:
    """Index every turn the summary covers that isn't indexed yet, and each scene record, and drop
    entries whose events left the timeline. Returns how many pieces were added. Never raises."""
    try:
        if not available():
            return 0
        rows = store.recall_rows(campaign_id, TURN_KIND)
        on_timeline = {e.id for e in events}
        gone = [r["key"] for r in rows if r["meta"].get("event_id") not in on_timeline]
        store.recall_drop(campaign_id, TURN_KIND, gone)
        have = {r["meta"].get("event_id") for r in rows if r["key"] not in set(gone)}
        names = {mid: m.display_name for mid, m in state.cast.items()}
        entries = []
        for ev in memory.turns(events):
            if ev.seq > state.summary_through or ev.id in have:
                continue
            speaker = "player" if ev.type == "player_action" else "narration"
            for i, text in enumerate(chunks(ev, names, player)):
                entries.append((f"{ev.id}:{i}", {"text": text, "kind": "turn", "event_id": ev.id, "seq": ev.seq,
                                                 "speaker": speaker}))
        for r in state.scene_records:
            if r.event_id in on_timeline and r.event_id not in have:
                where = ", ".join(x for x in (r.location, r.date) if x)
                text = (f"Scene {r.scene}" + (f" ({where})" if where else "") + ": "
                        + " ".join(l.lstrip("- ") for l in r.text.splitlines()))
                entries.append((f"scene:{r.event_id}", {"text": text[:CHUNK_CHARS], "kind": "scene",
                                                        "event_id": r.event_id, "seq": r.through_seq,
                                                        "present": list(r.present), "speaker": "scene"}))
        if not entries:
            return 0
        vecs = embeddings.encode([m["text"] for _, m in entries])
        store.recall_add(campaign_id, TURN_KIND, [{"key": k, "vector": to_bytes(v), "meta": m}
                                                  for (k, m), v in zip(entries, vecs)])
        return len(entries)
    except Exception as exc:  # noqa: BLE001 — best effort
        log.warning("recall sync skipped for %s: %s", campaign_id, exc)
        return 0


def queries(events: List[Event], player_input: str, direction: str = "") -> tuple:
    """(input queries, recent-turn queries): the input and note, then each of the last QUERY_TURNS
    turns, all separate: joined, a long narration drowns the line that's about something."""
    said = [x.strip()[:QUERY_CHARS] for x in (player_input, direction) if x and x.strip()]
    recent = [" ".join(ev.payload.get("text", "").split())[-QUERY_CHARS:]
              for ev in memory.turns(events)[-QUERY_TURNS:]]
    return said, [q for q in recent if q]


def gate(vectors: np.ndarray, meta: List[dict], query: str, top_k: int, min_margin: float) -> List[dict]:
    """Muninn's `index_search` over rows already loaded: [] unless the query is long enough, there
    are enough entries, and the best match clears both the score floor and the margin above the
    median; then the top_k over the floor."""
    if len((query or "").split()) < mrecall.RECALL_MIN_QUERY_WORDS or len(meta) < mrecall.RECALL_MIN_INDEX:
        return []
    qv = np.asarray(embeddings.encode([query], is_query=True)[0], dtype=np.float32)
    sims = vectors @ qv
    best = float(sims.max())
    if best < mrecall.RECALL_MIN_SCORE or best - float(np.median(sims)) < min_margin:
        return []
    return [{**meta[i], "score": float(sims[i])} for i in np.argsort(-sims)[:top_k]
            if float(sims[i]) >= mrecall.RECALL_MIN_SCORE]


def _best(vectors, meta, qs: List[str], k: int, taken: dict) -> List[dict]:
    found = {}
    for q in qs:
        for h in gate(vectors, meta, q, k + len(taken), MIN_MARGIN):
            if h["text"] in taken:
                continue
            if h["text"] not in found or h["score"] > found[h["text"]]["score"]:
                found[h["text"]] = h
    return sorted(found.values(), key=lambda h: -h["score"])[:k]


def _with_reply(hits: List[dict], meta: List[dict]) -> List[dict]:
    """A recalled player action brings the first piece of the turn that answered it: the action
    alone leaves out what happened."""
    by_seq = {}
    for m in meta:
        by_seq.setdefault(m.get("seq"), []).append(m)
    out, shown = [], {h["text"] for h in hits}
    for h in hits:
        out.append(h)
        seq = (h.get("seq") or 0) + 1
        while by_seq.get(seq) and by_seq[seq][0].get("speaker") == "player":   # the other players' actions (#6)
            seq += 1
        reply = by_seq.get(seq)
        if h.get("speaker") == "player" and reply and reply[0]["text"] not in shown:
            out.append({**reply[0], "score": h["score"]})
            shown.add(reply[0]["text"])
    return out


def allowed_ids(state: WorldState, events: List[Event], viewer: Optional[CastMember]) -> set:
    """Event ids `viewer` (None = the narrator) may recall: turns the summary covers that they were
    present or speaking for, and scenes on the timeline they were in."""
    older = [e for e in memory.turns(events) if e.seq <= state.summary_through]
    if viewer is None:
        ids = {e.id for e in older}
    else:
        also = tuple(k for k, v in state.merged.items() if v == viewer.id)
        ids = {older[i].id for i in memory.witnessed(older, viewer.id, viewer.display_name, also, named=False)}
    timeline = {e.id for e in events}
    me = None if viewer is None else {viewer.id, *(k for k, v in state.merged.items() if v == viewer.id)}
    return ids | {r.event_id for r in state.scene_records if r.event_id in timeline
                  and r.through_seq <= state.summary_through and (me is None or me & set(r.present))}


def search(store, campaign_id: str, state: WorldState, events: List[Event], viewer: Optional[CastMember],
           player_input: str, direction: str = "") -> List[dict]:
    """Earlier turns about what's happening now that `viewer` (None = the narrator) may recall,
    oldest first. Only turns the summary covers: later ones are in the prompt. Never raises."""
    try:
        if not available() or state.summary_through <= 0:
            return []
        allowed = allowed_ids(state, events, viewer)
        rows = [r for r in store.recall_rows(campaign_id, TURN_KIND) if r["meta"].get("event_id") in allowed]
        if not rows:
            return []
        vectors = np.stack([from_bytes(r["vector"]) for r in rows])
        meta = [r["meta"] for r in rows]
        said, recent = queries(events, player_input, direction)
        hits = _best(vectors, meta, said, INPUT_HITS, {})
        hits += _best(vectors, meta, recent, RECENT_HITS + (INPUT_HITS - len(hits) if not said else 0),
                      {h["text"]: h for h in hits})
        hits = _with_reply(hits, meta)
        return sorted(hits, key=lambda h: (h.get("seq", 0), h["text"]))
    except Exception as exc:  # noqa: BLE001 — best effort
        log.warning("recall search skipped for %s: %s", campaign_id, exc)
        return []


def _where(events: List[Event], seq: int) -> str:
    """The scene a turn happened in, from the scene change before it: "the pier, Dusk"."""
    ev = next((e for e in reversed(events or []) if e.type == "scene_changed" and e.seq <= seq), None)
    if ev is None:
        return ""
    return ", ".join(x for x in ((ev.payload.get("location") or "").strip(),
                                 (ev.payload.get("date") or "").strip()) if x)


def block(hits: List[dict], events: Optional[List[Event]] = None, player: str = "") -> str:
    """The prompt block: earlier moments, oldest first, within BLOCK_CHARS, each saying where it
    happened, under a heading that says they're past: unmarked, right before the player's line, a
    recalled line was answered instead of the player's newest words (Whimsy #160)."""
    lines, used = [], 0
    for h in hits:
        where = _where(events, h.get("seq", 0)) if events else ""
        line = f"- (earlier, {'at ' + where if where else 'in an earlier scene'}) {h['text']}"
        if used + len(line) > BLOCK_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    who = player or "the player"
    head = (f"Earlier in the story (these happened before, not just now: never answer them as if they had just "
            f"been said; answer {who}'s newest words):")
    return (head + "\n" + "\n".join(lines)) if lines else ""
