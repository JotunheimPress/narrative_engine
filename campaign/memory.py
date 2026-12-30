"""A campaign's memory: the story summary and what each cast member remembers, both tied to
the events they came from. Ported from Whimsy's services/campaign_memory.py (companion
`5ecfd6c`, with merged members counted as the one they became).

- **Story summary.** Once FOLD_AFTER turns sit past the summary, the older ones (all but
  the last KEEP_RECENT) are folded into `WorldState.session_summary`, in context-sized
  passes. The summary **rolls** (Whimsy #97, `muninn.rolling`): each pass appends notes for
  its new turns, the oldest notes are condensed past `summary_budget`, a pass that carries
  on the story instead is refused, and notes naming someone the story never mentioned are
  dropped (#104). `muninn.fold.drive` commits whole turns only (#138): a turn too long for
  one pass is several pieces, and a refused piece leaves none of that turn folded. A refused
  pass keeps what the passes before it folded. `summary_through` records the last event seq
  folded, so the prompt shows only the turns after it verbatim.
- **Member notes.** For up to MEMBERS_PER_FOLD members, one call each writes what they will
  remember about the player, **from only the turns they witnessed**: present in the scene
  (the narration's `present`) or speaking. This is Rhapsode's `memory.witnessed`, which found
  that told "only what X saw", the model still gave X what was said after they left. Each
  note keeps the ids of the events it came from.
  **Nobody misses turns for good** (Whimsy #100): `WorldState.notes_through` says how far each
  member's notes reach, and a member left out of one fold (the core AI first, then side,
  associate, ephemeral; more turns witnessed first) catches up from there on a later one.
  Notes are cut at a sentence or word, and past NOTES_CAP the oldest auto notes are condensed
  (muninn.rolling's gate), with eviction only as the fallback.
  **Not shown what they remember** (#115): shown it, the model decides nothing is new and
  answers NONE; repeats, rewordings too, are dropped in code (`muninn.facts.match_facts`).
  **Capped calls** (#124): a call reads at most NOTES_CALL_CHARS of transcript, the transcript
  before the instruction (members who saw the same turns share it in KoboldCPP's cache), and
  an ephemeral's long backlog keeps only its newest part.

- **Scene records** (Whimsy #99, #114). When a scene change ends a scene, the memory job writes
  2–4 notes on it (`scene_record`) into `WorldState.scene_records`, as its own revision with a
  `scene_recorded` event. A core AI who wasn't there for the whole story gets the records of the
  scenes they were in (`scenes_seen`) in place of the narrator's summary.
- **Since you last spoke** (Whimsy #101). A core AI who last spoke before what the summary covers
  gets 2–4 notes on what they saw since (`catch_up`), from only the turns they were present or
  speaking for, in `WorldState.catch_up` until they speak again.
- **Summary history and rebuild** (Whimsy #103, #102). The summary a fold, rebuild or restore
  replaces is kept (the last SUMMARY_HISTORY) and can be put back; `rebuild` makes the whole
  memory again from the event log with the code as it is now. `python -m campaign.memory rebuild`
  asks a running server to do it.

Both are computed off a snapshot and applied by `apply_fold` onto a fresh state, only if
nobody else folded meanwhile. They're best-effort: a failure folds nothing.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Collection, Dict, List, Optional

from muninn import consolidate, facts, fold, names as mnames
from muninn import rolling
from muninn import summary as msummary
from muninn.checks import clean_memory
from muninn.fold import fold_budget, fold_chunks

from campaign.models import (CastMember, CatchUp, Event, MemberNote, PlayerCharacter, RelationshipEdge, SceneRecord,
                             SummaryVersion,
                             WorldState)

log = logging.getLogger(__name__)

FOLD_AFTER = 24               # turn events past the summary before a fold
KEEP_RECENT = 12              # turn events kept verbatim after a fold
MEMBERS_PER_FOLD = 4
NOTES_MAX_NEW = 3             # kept per member per fold, after repeats are dropped
NOTES_ASK = 5                 # asked for: some will repeat what they already remember
NOTES_CAP = 12                # per member; past it the oldest auto notes are condensed
NOTE_CHARS = 240
CONDENSE_KEEP = 6             # newest notes a condense leaves alone
CONDENSE_TO = 3               # lines the condensed part becomes
TIER_ORDER = {"core": 0, "side": 1, "associate": 2, "ephemeral": 3}
NOTES_CALL_CHARS = 24_000     # one notes call's transcript, ~6k tokens (Whimsy #124)
SUMMARY_MAX_TOKENS = 450     # one pass: notes for its turns (muninn.rolling.PASS_MAX_TOKENS)
SUMMARY_SHARE = 0.07         # of the context window, the summary's budget before it condenses
SUMMARY_MIN_TOKENS = 600
LABEL_MAX_CHARS = 60         # a speaker name in front of a split turn's later pieces
RENDER_NOTES = 3              # side characters: a member's few most important notes
RENDER_CHARS = 400
CORE_RENDER_NOTES = NOTES_CAP # the core AI: everything they remember, oldest first
CORE_RENDER_CHARS = 2000
TURN_TYPES = ("player_action", "narration")
# The memory job's own events: a turn or an approval that clashes only with these is composed again.
SUMMARY_HISTORY = 5           # earlier summaries kept (Whimsy #103)
MEMORY_EVENTS = frozenset({"memory_folded", "scene_recorded", "caught_up", "relation_updated",
                           "story_planned", "story_beat",        # the storyteller's (campaign/story.py)
                           "timeline_judged"})
SCENE_MAX_TOKENS = 300
SCENES_PER_JOB = 2            # a long-lived campaign catches up a few scenes per memory job
SCENE_PROMPT = (
    "Below is one finished scene of a role-playing campaign. Write 2 to 4 short notes on it: "
    "where it happened and who was there, what happened, and what changed for {player} and "
    "between the characters. Past tense; one line each, under 30 words, starting with \"- \"; "
    "no quotes from the story; never continue the story."
)

NOTES_PROMPT = (
    "From the events above, write what {npc} will remember about {player}: what {player} "
    "did to or for {npc}, promises or deals between them, and things {npc} learned about "
    "{player}. Only what the events show {npc} saw, heard or was told; nothing about other "
    "characters' business. Short notes in the past tense, one per line starting with \"- \", "
    "at most {max_new}. Start a note with \"!\" if it will matter for a long time. If {npc} "
    "has nothing new to remember about {player}, answer NONE."
)


@dataclass
class Fold:
    summary: str
    through: int                                  # last seq folded
    start: int                                    # summary_through it was computed from
    notes: Dict[str, List[MemberNote]] = field(default_factory=dict)   # member id -> new notes
    covered: Dict[str, int] = field(default_factory=dict)   # member id -> seq their notes now reach
    backlog: Dict[str, int] = field(default_factory=dict)   # left out this time: where to catch up from
    condensed: Dict[str, tuple] = field(default_factory=dict)   # member id -> (texts before, notes after)
    event_ids: tuple = ()                         # the turns folded, for checks against the timeline


def turns(events: List[Event]) -> List[Event]:
    return [e for e in events if e.type in TURN_TYPES and e.payload.get("text")]


def pending(state: WorldState, events: List[Event]) -> List[Event]:
    """Turn events the summary doesn't cover yet."""
    return [e for e in turns(events) if e.seq > state.summary_through]


def needs_fold(state: WorldState, events: List[Event]) -> bool:
    return len(pending(state, events)) >= FOLD_AFTER


def _label(ev: Event, state: WorldState, player: str) -> str:
    if ev.type != "player_action":
        return "Narration"
    actor = ev.payload.get("actor")                  # one of several players' actions (#6)
    return state.cast[actor].display_name if actor and actor in state.cast else player


def party(state: WorldState, persona: PlayerCharacter) -> str:
    """Who the notes and the summary are about: the player character, or "Ana, Bo and Cy" (#6). From the
    cast, so a player who left, or whose record is gone, is no trouble."""
    names = [m.display_name for m in state.players()]
    if len(names) < 2:
        return persona.name or "the player"
    return ", ".join(names[:-1]) + " and " + names[-1]


def render(evs: List[Event], state: WorldState, player: str) -> str:
    return "\n".join(f"{_label(e, state, player)}: {e.payload.get('text', '')}" for e in evs)


def known_names(state: WorldState, persona: PlayerCharacter) -> List[str]:
    """Names a note may use besides what its turns say (Whimsy #104): the cast's names and
    aliases and the player character's own text (family, background: "Nimue", "Halden")."""
    out = [m.display_name for m in state.cast.values()] + [a for m in state.cast.values() for a in m.aliases]
    out += [persona.name or "", persona.description or "", getattr(persona, "family", "") or "",
            getattr(persona, "background", "") or "", getattr(persona, "origin", "") or ""]
    return [x for x in out if x]


def reads_as_story(text: str, player: str) -> bool:
    """Most lines open like the transcript (muninn.rolling.is_story)."""
    return rolling.is_story(text, [player])


def summary_budget(context_tokens: int) -> int:
    """Tokens the summary may reach before its oldest notes are condensed: a share of the
    window, so it fits the prompt's memory layer with room."""
    return max(SUMMARY_MIN_TOKENS, int(context_tokens * SUMMARY_SHARE))


def witnessed(evs: List[Event], member_id: str, name: str, also: tuple = (),
              named: bool = True) -> List[int]:
    """Indices of the turns a member took part in: narrations they were present for, spoke
    in or are named in, plus the player's action just before each (what they reacted to).
    `also`: ids merged into this member, which older events still carry. `named=False`:
    present or speaking only (a core AI's turns: talked about isn't there; Whimsy #114)."""
    pat = mnames.pattern(name)
    ids = {member_id, *also}
    keep = set()
    for i, e in enumerate(evs):
        if e.type != "narration":
            continue
        if (ids & set(e.participants) or ids & set(e.payload.get("present") or [])
                or (named and pat.search(e.payload.get("text", "")))):
            keep.add(i)
            j = i - 1
            while j >= 0 and evs[j].type == "player_action":     # every player's action it answered (#6)
                keep.add(j)
                j -= 1
    return sorted(keep)


def saw_everything(state: WorldState, events: List[Event], member_id: str, also: tuple = ()) -> bool:
    """Whether `member_id` was present or speaking for every narration the summary covers. The
    summary is the narrator's, of the whole story, so only then may a core AI read it; otherwise
    it tells them what happened where they weren't (Whimsy #114)."""
    ids = {member_id, *also}
    return all(ids & (set(e.participants) | set(e.payload.get("present") or []))
               for e in turns(events) if e.type == "narration" and e.seq <= state.summary_through)


async def compute(model, state: WorldState, events: List[Event], persona: PlayerCharacter,
                  context_tokens: int) -> Optional[Fold]:
    """The fold for the turns now due, or None. Calls the model; writes nothing."""
    due = pending(state, events)
    if len(due) < FOLD_AFTER:
        return None
    folded = due[:len(due) - KEEP_RECENT]
    if not folded:
        return None
    player = party(state, persona)
    speakers = [player] + [m.display_name for m in state.cast.values()]
    names_ok = known_names(state, persona)

    async def step(summary: str, p: fold.Pass) -> Optional[str]:
        res = await rolling.fold(model.generate_answer_full, summary, p.transcript,
                                 what="this role-playing campaign", who=player, speakers=speakers,
                                 known=names_ok, budget_tokens=summary_budget(context_tokens),
                                 max_tokens=SUMMARY_MAX_TOKENS, repair=model.generate_answer)
        for why in res.refused:
            log.info("campaign memory: a summary pass was refused: %s", why)
        for line in res.ungrounded:
            log.info("campaign memory: dropped a note naming someone not in the story: %r", line[:100])
        return res.summary              # None = refused: what's folded so far stands, the rest waits

    run = await fold.drive(folded, 0, len(folded), lambda evs: render(list(evs), state, player),
                           step, state.session_summary, budget=fold_budget(context_tokens),
                           clone=lambda x: x, label=lambda e: _label(e, state, player)[:LABEL_MAX_CHARS])
    if run.stopped:
        log.info("campaign memory: the fold stopped at turn %s of %s (%s); the rest waits",
                 run.end, len(folded), run.stopped)
    if not run.units or not (run.state or "").strip():
        return None
    folded = folded[:run.end]
    out = Fold(summary=run.state, through=folded[-1].seq, start=state.summary_through,
               event_ids=tuple(e.id for e in folded))

    # Who to write notes for: everyone who witnessed turns their notes don't cover yet, the
    # core AI first, then by tier, then the most involved. The rest catch up later.
    upto = [e for e in turns(events) if e.seq <= out.through]
    cands: Dict[str, tuple] = {}
    for mid, m in state.cast.items():
        if m.role == "player" or m.status == "archived":
            continue
        since = state.notes_through.get(mid, state.summary_through)
        window = [e for e in upto if e.seq > since]
        idx = witnessed(window, mid, m.display_name, tuple(k for k, v in state.merged.items() if v == mid),
                        named=False)
        if idx:
            cands[mid] = (since, window, idx)
    order = sorted(cands, key=lambda x: (TIER_ORDER.get(state.cast[x].tier, 9), -len(cands[x][2])))
    for mid in order[MEMBERS_PER_FOLD:]:
        out.backlog[mid] = cands[mid][0]
    budget = min(fold_budget(context_tokens), NOTES_CALL_CHARS)
    for mid in order[:MEMBERS_PER_FOLD]:
        m = state.cast[mid]
        since, window, idx = cands[mid]
        evs, covered = [], out.through
        if m.tier == "ephemeral":
            # A minor character's long backlog: only the newest part. The summary holds the rest.
            for i in reversed(idx):
                if evs and len(render([window[i]] + evs, state, player)) > budget:
                    break
                evs.insert(0, window[i])
        else:
            for i in idx:                          # a long backlog: the oldest part this time
                if evs and len(render(evs + [window[i]], state, player)) > budget:
                    covered = evs[-1].seq
                    break
                evs.append(window[i])
        # An event longer than the budget on its own is read in pieces, each naming its speaker.
        pieces = [t for _end, t in fold_chunks(
            evs, 0, len(evs), lambda x: render(list(x), state, player), budget,
            label=lambda e: _label(e, state, player)[:LABEL_MAX_CHARS])]
        instruction = NOTES_PROMPT.format(npc=m.display_name, player=player, max_new=NOTES_ASK)
        if len(state.players()) > 1:
            instruction += " Each note names which of them it is about."
        known = [n.text for n in state.memories.get(mid, [])]
        answers = []
        try:
            for transcript in pieces:
                prompt = f"Events:\n{transcript}\n\n{instruction}\n\nWhat {m.display_name} remembers:"
                answers.append((transcript, await model.generate_answer(prompt, {
                    "max_length": 260, "temperature": 0.3, "top_p": 0.9, "rep_pen": 1.05})))
        except Exception:
            out.backlog[mid] = since               # none of it: the whole stretch is tried again
            continue
        out.covered[mid] = covered                 # NONE counts: nothing to remember is an answer
        lines = []
        for transcript, raw in answers:
            kept, _ = clean_memory(raw or "", transcript=transcript, prompt=instruction)
            kept, invented = rolling.grounded_lines(kept, rolling.vocabulary([transcript, *names_ok, *known]))
            for line in invented:
                log.info("campaign memory: %s: dropped a note naming someone not in the story: %r",
                         m.display_name, line[:100])
            lines += [l.strip().lstrip("-*•").strip() for l in kept.splitlines()
                      if l.strip().startswith(("-", "*", "•"))]
        new = []
        for line in lines:
            important = line.startswith("!")
            text = trim_note(" ".join(line.lstrip("!").split()))
            if not text or text.upper().startswith("NONE") or not consolidate.is_note(text):
                continue
            new.append(MemberNote(text=text, salience=2 if important else 1,
                                  event_ids=[e.id for e in evs if e.type == "narration"][-12:]))
        matches = facts.match_facts([n.text for n in new], known)       # rewordings too
        new = [n for n, mt in zip(new, matches) if mt.new][:NOTES_MAX_NEW]
        if new:
            out.notes[mid] = new
        existing = state.memories.get(mid, [])
        if len(existing) + len(new) > NOTES_CAP:
            after = await condense_notes(model, existing + new, m.display_name, player)
            if after is not None:
                out.condensed[mid] = ([n.text for n in existing], after)
    return out


def keep_summary(state: WorldState, source: str) -> None:
    """Put the current summary in `summary_history` before it's replaced: the last SUMMARY_HISTORY
    of them, so a bad fold, rebuild or restore can be undone (Whimsy #103)."""
    if state.session_summary.strip():
        state.summary_history = (list(state.summary_history) + [SummaryVersion(
            summary=state.session_summary, through=state.summary_through, source=source)])[-SUMMARY_HISTORY:]


def restore_summary(state: WorldState, index: int) -> SummaryVersion:
    """Put an earlier summary back; the one it replaces goes into the history, so this can be undone
    too. Turns after the restored summary's end are verbatim again until the next fold covers them.
    Raises IndexError for a version that isn't there."""
    old = list(state.summary_history)
    version = old.pop(index) if 0 <= index < len(old) else None
    if version is None:
        raise IndexError(index)
    state.summary_history = old
    keep_summary(state, "restore")
    state.session_summary, state.summary_through = version.summary, version.through
    return version


def trim_note(text: str, limit: int = NOTE_CHARS) -> str:
    """At most `limit` characters, cut after a sentence, else a clause, else a word."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    for pat in (r"^(.*[.!?])[\"')]?\s", r"^(.*[;,])\s", r"^(.*\S)\s"):
        m = re.match(pat, head + " ", re.S)
        if m and len(m.group(1)) >= limit // 2:
            cut = m.group(1).rstrip(";,")
            return cut if cut.endswith((".", "!", "?")) else cut + "…"
    return head.rstrip() + "…"


async def condense_notes(model, notes: List[MemberNote], name: str, player: str) -> Optional[List[MemberNote]]:
    """Past NOTES_CAP: the oldest auto notes (all but the newest CONDENSE_KEEP) become
    CONDENSE_TO lines, through muninn.rolling's gate; hand-written notes are never touched.
    None on any failure: add_notes evicts instead."""
    keep_from = max(len(notes) - CONDENSE_KEEP, 0)
    old = [n for n in notes[:keep_from] if n.origin != "user"]
    if len(old) < 2:
        return None
    what = f"what {name} remembers about {player}"
    prompt = (rolling.CONDENSE_PROMPT.format(what=what, lines=CONDENSE_TO) + "\n\nNotes:\n"
              + "\n".join(f"- {n.text}" for n in old) + "\n\nShorter notes:")
    try:
        text, truncated = await model.generate_answer_full(prompt, {
            "max_length": 300, "temperature": 0.3, "top_p": 0.9, "rep_pen": 1.05})
    except Exception:
        return None
    kept, _ = rolling.check(text, prompt=rolling.CONDENSE_PROMPT)
    if kept is None:
        return None
    body, _ = msummary.finish(kept, truncated)
    lines = [trim_note(re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", l).strip()) for l in body.splitlines()]
    lines = [l for l in lines if l][:CONDENSE_TO]
    if not lines or sum(map(len, lines)) >= sum(len(n.text) for n in old):
        return None
    ids = [i for n in old for i in n.event_ids][-12:]
    merged = [MemberNote(text=l, salience=max(n.salience for n in old), event_ids=ids) for l in lines]
    return [n for n in notes[:keep_from] if n.origin == "user"] + merged + notes[keep_from:]


def add_notes(existing: List[MemberNote], new: List[MemberNote], cap: int = NOTES_CAP) -> List[MemberNote]:
    """Append, then evict over the cap: hand-written notes last, then important ones, oldest
    first within each."""
    notes = list(existing) + list(new)
    while len(notes) > cap:
        victim = min(range(len(notes)),
                     key=lambda i: (notes[i].origin == "user", notes[i].salience, i))
        notes.pop(victim)
    return notes


def apply_fold(state: WorldState, fold: Fold, events: Optional[List[Event]] = None) -> bool:
    """Write a fold onto a (fresh) state. False when someone folded meanwhile, or when a turn it
    folded is no longer on `events` (the timeline now): a rollback undid it while the fold ran, and
    the summary would describe what didn't happen (Whimsy #86)."""
    if state.summary_through != fold.start:
        return False
    if events is not None and not set(fold.event_ids) <= {e.id for e in events}:
        return False
    keep_summary(state, "fold")
    state.session_summary = fold.summary
    state.summary_through = fold.through
    for mid in set(fold.notes) | set(fold.condensed):
        if mid not in state.cast:
            continue
        now = state.memories.get(mid, [])
        before, after = fold.condensed.get(mid, (None, None))
        if after is not None and [n.text for n in now] == before:
            state.memories[mid] = after            # condensed from exactly what's stored
        else:                                      # edited meanwhile, or nothing to condense
            state.memories[mid] = add_notes(now, fold.notes.get(mid, []))
    for mid, seq in fold.covered.items():
        state.notes_through[mid] = max(state.notes_through.get(mid, 0), seq)
    for mid, since in fold.backlog.items():
        state.notes_through.setdefault(mid, since)
    return True


def render_notes(state: WorldState, member_id: str, limit: int = RENDER_NOTES,
                 chars: int = RENDER_CHARS, unsaid: Collection[str] = ()) -> str:
    """Up to `limit` of what a member remembers, picked important and newest first, shown
    in the order they happened. Not what came mostly from the turns in `unsaid`."""
    notes = [n for n in state.memories.get(member_id) or []
             if not n.event_ids or 2 * sum(i in unsaid for i in n.event_ids) <= len(n.event_ids)]
    order = sorted(range(len(notes)), key=lambda i: (-notes[i].salience, -i))[:limit]
    picked = [notes[i].text for i in sorted(order)]
    out = "; ".join(picked)
    return out[:chars]


# --------------------------------------------------------------------------
# Scene records (Whimsy #99, #114)
# --------------------------------------------------------------------------
@dataclass
class FinishedScene:
    scene: int
    location: str
    date: str
    turns: List[Event]
    closer: Event                                 # the scene_changed that ended it


def finished_scenes(state: WorldState, events: List[Event]) -> List[FinishedScene]:
    """Scenes a later scene_changed ended that have no record yet, oldest first. A scene_changed
    describes the scene it starts, so a scene's place is the change before."""
    done = {r.event_id for r in state.scene_records}
    out, start, where, n = [], 0, ("", ""), 1
    for ev in events:
        if ev.type != "scene_changed":
            continue
        span = [e for e in turns(events) if start < e.seq < ev.seq]
        if span and ev.id not in done:
            out.append(FinishedScene(scene=n, location=where[0], date=where[1], turns=span, closer=ev))
        start, where = ev.seq, (ev.payload.get("location", ""), ev.payload.get("date", ""))
        n = ev.payload.get("scene") or n + 1
    return out


def scene_present(fs: FinishedScene) -> List[str]:
    ids = []
    for e in fs.turns:
        for mid in list(e.participants) + list(e.payload.get("present") or []):
            if mid not in ids:
                ids.append(mid)
    return ids


def short_notes(text: str, truncated: bool, prompt: str, transcript: str, speakers: List[str],
                most: int = 4, known: List[str] = ()) -> List[str]:
    """"- " lines from a short notes call, through muninn.rolling's gate; a last line without the
    stop every other line has is dropped (the backend doesn't always say it cut a reply)."""
    kept, _ = rolling.check(text, transcript=transcript, prompt=prompt, speakers=speakers)
    if kept is None:
        return []
    kept, _ = rolling.grounded_lines(kept, rolling.vocabulary([transcript, *speakers, *known]))
    notes, _ = msummary.finish(kept, truncated)
    rows = [l for l in notes.splitlines() if l.strip()]
    end = r"[.!?\"')]\s*$"
    if len(rows) > 1 and all(re.search(end, l) for l in rows[:-1]) and not re.search(end, rows[-1]):
        rows = rows[:-1]
    bodies = (re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", l).strip() for l in rows)
    return [f"- {b}" for b in bodies if b][:most]


async def scene_record(model, fs: FinishedScene, state: WorldState, persona: PlayerCharacter,
                       context_tokens: int) -> Optional[SceneRecord]:
    """One short call: the scene in a few notes, through muninn.rolling's gate. A long scene is
    read from its start and its end. None on any failure: it is tried again."""
    player = party(state, persona)
    budget = fold_budget(context_tokens)
    transcript = render(fs.turns, state, player)
    if len(transcript) > budget:
        half = budget // 2
        transcript = transcript[:half] + "\n[…]\n" + transcript[-half:]
    where = ", ".join(x for x in (fs.location, fs.date) if x)
    prompt = (SCENE_PROMPT.format(player=player) + (f"\n\nThe scene: {where}." if where else "")
              + f"\n\nThe scene's events:\n{transcript}\n\nNotes on the scene:")
    try:
        text, truncated = await model.generate_answer_full(prompt, {
            "max_length": SCENE_MAX_TOKENS, "temperature": 0.4, "top_p": 0.9, "rep_pen": 1.05})
    except Exception:
        return None
    lines = short_notes(text, truncated, SCENE_PROMPT, transcript,
                        [player] + [m.display_name for m in state.cast.values()],
                        known=known_names(state, persona))
    if not lines:
        return None
    return SceneRecord(scene=fs.scene, location=fs.location, date=fs.date, from_seq=fs.turns[0].seq,
                       through_seq=fs.turns[-1].seq, present=scene_present(fs), text="\n".join(lines),
                       event_id=fs.closer.id)


def scenes_seen(state: WorldState, events: List[Event], member_id: str, also: tuple = ()) -> List[tuple]:
    """(label, text) for each finished scene on the timeline `member_id` was in, oldest first: what
    a core AI who didn't see the whole story has of it in place of the summary."""
    ids = {member_id, *also}
    timeline = {e.id for e in events}
    out = []
    for r in state.scene_records:
        if r.event_id not in timeline or not ids & set(r.present):
            continue
        where = ", ".join(x for x in (r.location, r.date) if x)
        out.append((f"scene:{r.scene}", f"Scene {r.scene}" + (f" ({where})" if where else "")
                    + f", which you were in:\n{r.text}"))
    return out


# --------------------------------------------------------------------------
# Core AI catch-up (Whimsy #101)
# --------------------------------------------------------------------------
CATCH_UP_MAX_TOKENS = 300
CATCH_UP_PROMPT = (
    "{name} has not spoken in this role-playing campaign since an earlier turn. Below are "
    "the events {name} was present for since then. Write 2 to 4 short notes on what {name} "
    "saw and heard happen, above all with {player}, so {name} can pick up where things are. "
    "Past tense; one line each, under 30 words, starting with \"- \"; no quotes from the "
    "story; never continue the story."
)


def _ids(state: WorldState, member: CastMember) -> set:
    return {member.id, *(k for k, v in state.merged.items() if v == member.id)}


def last_spoke(events: List[Event], state: WorldState, member: CastMember) -> int:
    """The seq of the last narration with a paragraph in `member`'s voice, or 0."""
    ids = _ids(state, member)
    for e in reversed(events):
        if e.type == "narration" and any(s.get("member_id") in ids for s in e.payload.get("segments") or []):
            return e.seq
    return 0


def catch_up_due(state: WorldState, events: List[Event], member: CastMember) -> Optional[tuple]:
    """(since, turns) when `member` last spoke before what the summary covers and was there for
    turns since, which they would otherwise have only as notes and scene records. None when nothing
    is owed or the catch-up for this gap is written already."""
    since = last_spoke(events, state, member)
    if since >= state.summary_through:
        return None                     # everything since is in their prompt verbatim
    done = state.catch_up.get(member.id)
    if done is not None and done.from_seq == since and done.through_seq >= state.summary_through:
        return None
    window = [e for e in turns(events) if since < e.seq <= state.summary_through]
    idx = witnessed(window, member.id, member.display_name, tuple(_ids(state, member) - {member.id}),
                    named=False)
    return (since, [window[i] for i in idx]) if idx else None


async def catch_up(model, state: WorldState, member: CastMember, since: int, evs: List[Event],
                   persona: PlayerCharacter, context_tokens: int) -> Optional[CatchUp]:
    """One short call over the turns they saw, read from the start and the end when long."""
    player = party(state, persona)
    budget = fold_budget(context_tokens)
    transcript = render(evs, state, player)
    if len(transcript) > budget:
        half = budget // 2
        transcript = transcript[:half] + "\n[…]\n" + transcript[-half:]
    prompt = (CATCH_UP_PROMPT.format(name=member.display_name, player=player)
              + f"\n\nEvents:\n{transcript}\n\nWhat {member.display_name} saw:")
    try:
        text, truncated = await model.generate_answer_full(prompt, {
            "max_length": CATCH_UP_MAX_TOKENS, "temperature": 0.4, "top_p": 0.9, "rep_pen": 1.05})
    except Exception:
        return None
    lines = short_notes(text, truncated, CATCH_UP_PROMPT, transcript,
                        [player] + [m.display_name for m in state.cast.values()],
                        known=known_names(state, persona))
    if not lines:
        return None
    return CatchUp(from_seq=since, through_seq=state.summary_through, text="\n".join(lines))


# --------------------------------------------------------------------------
# Rebuild (Whimsy #102)
# --------------------------------------------------------------------------
REBUILT_FIELDS = ("session_summary", "summary_through", "memories", "notes_through", "scene_records", "catch_up")


async def rebuild(model, state: WorldState, events: List[Event], persona: PlayerCharacter,
                  context_tokens: int, say=log.info) -> WorldState:
    """A campaign's memory made again from its event log with the code as it is now: every fold
    redone in order, as the memory job would have after each narration, then a record for each finished
    scene. Hand-written notes are kept, first. Writes nothing; the caller commits. A fold or record
    that fails is skipped (and said), so check the result."""
    st = state.model_copy(deep=True)
    history = list(st.summary_history)
    hand = {mid: [n for n in ns if n.origin == "user"] for mid, ns in st.memories.items()}
    st.session_summary, st.summary_through = "", 0
    st.memories, st.notes_through, st.scene_records, st.catch_up = {}, {}, [], {}
    # After each narration, where the memory job runs (after a turn, a GM's narration); after every
    # event, a fold could start between a player's action and its reply and cut a turn short.
    for at in sorted({e.seq for e in events if e.type == "narration"}):
        seen = [e for e in events if e.seq <= at]
        if not needs_fold(st, seen):
            continue
        fold = await compute(model, st, seen, persona, context_tokens)
        if fold is None:
            say(f"fold at turn {at}: refused or failed, its turns wait for the next")
            continue
        apply_fold(st, fold, seen)
        say(f"fold at turn {at}: summary through {st.summary_through}")
    for fs in finished_scenes(st, events):
        rec = await scene_record(model, fs, st, persona, context_tokens)
        say(f"scene {fs.scene}: " + ("recorded" if rec else "failed, the memory job tries again"))
        if rec is not None:
            st.scene_records.append(rec)
    for mid, ns in hand.items():
        if ns and mid in st.cast:
            st.memories[mid] = ns + st.memories.get(mid, [])
    st.summary_history = history        # not the rebuild's own steps; the caller keeps the old one
    return st


def _main(argv: Optional[List[str]] = None) -> int:
    """`python -m campaign.memory rebuild CAMPAIGN_ID`: ask a running server to rebuild a campaign's
    memory (the server holds the campaign's memory job, its store and the model)."""
    import argparse
    import json
    import os
    import sys
    import urllib.error
    import urllib.request

    ap = argparse.ArgumentParser(prog="python -m campaign.memory",
                                 description="Make a campaign's memory again from its event log.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rb = sub.add_parser("rebuild", help="the summary, member notes and scene records, as one revision")
    rb.add_argument("campaign_id")
    rb.add_argument("--project", default="local")
    rb.add_argument("--url", default=os.environ.get("NARRATIVE_ENGINE_URL", "http://127.0.0.1:7866"),
                    help="the narrative_engine server (NARRATIVE_ENGINE_URL)")
    rb.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    rb.add_argument("--force", action="store_true", help="write even if it covers fewer turns than now")
    a = ap.parse_args(argv)
    url = f"{a.url.rstrip('/')}/api/v1/projects/{a.project}/campaigns/{a.campaign_id}/memory/rebuild"
    body = json.dumps({"dry_run": a.dry_run, "force": a.force}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as r:          # no timeout: a long campaign takes minutes
            out = json.loads(r.read())
    except urllib.error.HTTPError as exc:
        print(json.loads(exc.read() or b"{}").get("detail") or f"HTTP {exc.code}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"Can't reach the server at {a.url}: {exc.reason}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())


# --------------------------------------------------------------------------
# How a member stands with the player, from their memories (WHIMSY_PARITY_PLAN.md S-19, Whimsy #151)
# --------------------------------------------------------------------------
RELATION_MIN_NOTES = 2        # fewer memories than this: too little to say
RELATION_PER_JOB = 2
RELATION_MAX_TOKENS = 80
RELATION_WORDS = 30
RELATION_PROMPT = (
    "Below is everything {npc} remembers about {player}, oldest first{current}.\n\n{notes}\n\n"
    "In one line of at most {words} words, say how {npc} stands with {player} now: what they are to each other "
    "(friends, courting, rivals, teacher and student, family…) and the few facts that define it. Use only what "
    "these memories say; invent nothing. Keep a family tie if it is there. If the memories show nothing between "
    "them, answer NONE.\n\nHow {npc} stands with {player}:")


def _basis(notes) -> str:
    import hashlib
    return hashlib.sha1("\n".join(n.text for n in notes).encode()).hexdigest()[:16]


def relations_due(state: WorldState) -> List[str]:
    """Members whose standing with the player should be worked out again: a side or core member with
    enough memories, whose memories changed since it was last done. Present ones first, a few a job."""
    player = state.player()
    if player is None:
        return []
    due = []
    for mid, m in state.cast.items():
        notes = state.memories.get(mid, [])
        if m.role == "player" or m.status == "archived" or m.tier not in ("core", "side") \
                or len(notes) < RELATION_MIN_NOTES:
            continue
        e = state.edge(mid, player.id)
        if e is None or e.relation_basis != _basis(notes):
            due.append(mid)
    due.sort(key=lambda x: (state.cast[x].presence != "present", TIER_ORDER.get(state.cast[x].tier, 9)))
    return due[:RELATION_PER_JOB]


async def relation_from_memories(model, state: WorldState, member_id: str, persona: PlayerCharacter) -> Optional[tuple]:
    """(relation, basis) for one member, or None when the model failed or named someone the memories
    and the cast don't. The relation is "" when the memories show nothing between them."""
    m, notes = state.cast[member_id], state.memories.get(member_id, [])
    player = persona.name or "the player"
    pl = state.player()
    e = state.edge(member_id, pl.id) if pl else None
    current = f' (it was last put as: "{e.relation}")' if e is not None and e.relation else ""
    prompt = RELATION_PROMPT.format(npc=m.display_name, player=player, words=RELATION_WORDS, current=current,
                                    notes="\n".join(f"- {n.text}" for n in notes))
    try:
        raw = await model.generate_answer(prompt, {"max_length": RELATION_MAX_TOKENS, "temperature": 0.2,
                                                   "top_p": 0.9, "rep_pen": 1.05})
    except Exception as exc:  # noqa: BLE001 — tried again on the next job
        log.warning("relation for %s failed: %s", m.display_name, exc)
        return None
    line = " ".join((raw or "").strip().strip('"').split("\n")[0].split())
    line = re.sub(r"^(?:how .{0,60}? stands with .{0,40}?:\s*)", "", line, flags=re.I).strip(' "')
    if not line or line.upper().startswith("NONE"):
        return "", _basis(notes)
    vocab = rolling.vocabulary([*(n.text for n in notes), *known_names(state, persona),
                                e.relation if e is not None else ""])
    kept, invented = rolling.grounded_lines(line, vocab)
    if invented:
        log.info("%s: dropped a relation naming someone not remembered: %r", m.display_name, line[:100])
        return None
    return " ".join(kept.split()[:RELATION_WORDS + 5]).rstrip(",;")[:300], _basis(notes)


def apply_relation(state: WorldState, member_id: str, relation: str, basis: str) -> bool:
    """Write a worked-out relation onto a fresh state: onto the tie when the engine owns it (or nobody wrote
    one), as a suggestion when the player does. False when the memories changed meanwhile."""
    pl = state.player()
    if pl is None or member_id not in state.cast or _basis(state.memories.get(member_id, [])) != basis:
        return False
    e = state.edge(member_id, pl.id)
    if e is None:
        e = RelationshipEdge(source=member_id, target=pl.id, has_met=True)
        state.edges.append(e)
    e.relation_basis = basis
    if e.relation_by == "player":
        e.relation_suggested = relation if relation and relation != e.relation else ""
    elif relation:
        e.relation, e.relation_by = relation, "engine"
    return True
