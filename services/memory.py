"""Rolling long-term memory — fold older turns into a summary.

When unsummarized history grows past a threshold, the oldest turns (keeping the
most recent verbatim) are folded into `session.memory.summary` via KoboldCPP, so
long adventures stay coherent within the context budget. Best-effort — never
blocks the story.

The fold passes, the stand line and the output checks are Muninn's (../muninn);
the prompt is Rhapsode's.
"""
from __future__ import annotations

from muninn import consolidate, episodic, names
from muninn import fold as muninn_fold
from muninn import summary as muninn_summary
from muninn.checks import clean_memory, keep_facts

from models.schema import StorySession

SUMMARIZE_AFTER = 24   # start folding once this many un-summarized messages accumulate
KEEP_RECENT = 12       # keep this many recent turns verbatim in the live prompt


def needs_summary(session: StorySession) -> bool:
    return len(session.messages) - session.memory.last_summarized_index >= SUMMARIZE_AFTER


def _player_name(session: StorySession) -> str:
    if session.persona and session.persona.name:
        return session.persona.name
    sc = session.scenario
    if sc:
        p = next((c for c in sc.characters if c.is_player), None)
        if p:
            return p.name
    return "The player"


def _speaker(role: str, player_name: str) -> str:
    from services.prompt_builder import speaker       # one labelling, events included
    return speaker(role, player_name)


async def summarize(kobold, session: StorySession,
                    context_tokens: int = muninn_fold.FOLD_CONTEXT_TOKENS) -> None:
    """Fold older turns into session.memory.summary (mutates session).

    In context-sized passes (muninn.fold), each folded into the summary the pass
    before it produced. One pass is the normal case; a backlog (failed jobs, a
    long imported story) renders a transcript that can exceed the window, and
    KoboldCPP cuts a prompt from the FRONT with no error, which would take the
    instructions below with it. `context_tokens` is the effective window.
    """
    if not needs_summary(session):
        return
    start = session.memory.last_summarized_index
    fold_end = len(session.messages) - KEEP_RECENT
    if fold_end <= start:
        return

    player = _player_name(session)
    render = lambda ms: "\n".join(
        f"{_speaker(m.role, player)}: {m.content}" for m in ms if m.role != "system")
    chunks = muninn_fold.fold_chunks(session.messages, start, fold_end, render,
                                     muninn_fold.fold_budget(context_tokens))
    if not chunks:
        # Nothing to fold in the range (system-only turns): still advance the mark so
        # it isn't rescanned on every later turn.
        session.memory.last_summarized_index = fold_end
        return

    # Notes in the past tense, not story prose. "A few paragraphs, third person,
    # present tense" produced a retelling that sat in every prompt as an example of
    # recapping, and the narrator recapped. The closing line marks the moment the
    # verbatim turns pick up from. Same change as Pantheon's memory.summarize(),
    # where replies drifting back to earlier places went 4/24 -> 1/24.
    instruction = (
        "Write the memory of this adventure as compact notes in the past tense: key events "
        "in order, facts established, character and relationship developments, promises, "
        "locations visited, items gained or lost, and unresolved threads. Plain notes, not a "
        "story: no scene-setting, no description for its own sake. End with ONE line that "
        f"starts \"Where things stand:\" saying where {player} is, who is with them, and what "
        "is happening at the last moment covered. If the existing memory already has that "
        "line, replace it — keep only one, describing the newest moment."
    )
    sc = session.scenario
    first_person = bool(sc and (sc.narrator.perspective or "").lower() == "first")
    params = {"max_length": 400, "temperature": 0.5, "top_p": 0.9, "rep_pen": 1.05}
    full = getattr(kobold, "generate_answer_full", None)

    lo = start
    for n, (end, transcript) in enumerate(chunks, start=1):
        prev = session.memory.summary
        prompt = (instruction + "\n\n"
                  + (f"Existing memory:\n{prev}\n\n" if prev else "")
                  + f"New events to fold in:\n{transcript}\n\nUpdated memory:")
        try:
            if full is not None:
                text, truncated = await full(prompt, params)
            else:
                text, truncated = await kobold.generate_answer(prompt, params), False
        except Exception:
            return  # best-effort; never block the story. Passes that already landed
                    # stand: last_summarized_index records exactly them.

        # The closing "Where things stand:" line is the first thing the 400-token cap
        # cuts, and the cut text used to be saved. muninn.summary drops the cut-off
        # last line, keeps one stand line, last, and on the final pass asks for it on
        # its own when the fold didn't produce one.
        notes, stand = muninn_summary.finish(text, truncated)
        # Untagged reasoning ("The narrator has provided new events… I need to write…"),
        # echoed rules and pasted transcript (muninn.checks). First-person notes are
        # real notes in a first-person story.
        notes, junk = clean_memory(notes, transcript=transcript, prompt=instruction,
                                   first_person_ok=first_person)
        if junk:
            print(f"[memory] summary: dropped {len(junk)} non-memory line(s), "
                  f"e.g. {junk[0][:80]!r}", flush=True)
        if stand is None and n == len(chunks):
            stand = await muninn_summary.repair_stand(kobold.generate_answer, transcript, player)
        summary = muninn_summary.join(notes, stand)
        if not summary.strip():
            return
        session.memory.summary = summary
        session.memory.last_summarized_index = end
        # What each NPC in this stretch will remember about the player. After the
        # summary pass landed, so a failed pass extracts nothing it didn't fold.
        await remember_npcs(kobold, session, session.messages[lo:end], player, first_person)
        lo = end


# ---------------------------------------------------------------------------
# NPC memory: notes (muninn.episodic)
# ---------------------------------------------------------------------------
# The rolling summary is the narrator's; an NPC needs their own view of the player
# to call back to: the debt paid, the promise made, the lie told. Extracted from
# the same stretch the summary just folded, for the NPCs named in it.
NPC_NOTES_PER_PASS = 3       # NPCs read per fold pass, in order of first mention
NPC_NOTES_MAX_NEW = 3        # new notes per NPC per pass

NPC_NOTES_PROMPT = (
    "From the events below, write what {npc} will remember about {player}: what {player} "
    "did to or for {npc}, promises or deals between them, and things {npc} learned about "
    "{player}. Only what the events show {npc} saw, heard or was told; nothing about other "
    "characters' business. Short notes in the past tense, one per line starting with \"- \", "
    "at most {max_new}. If {npc} has nothing new to remember about {player}, answer NONE."
)


def witnessed(turns, name: str) -> list[int]:
    """Indices of the turns an NPC was part of: those that name them (or that they
    speak, in chat mode), plus the player's turn just before each, which is what
    they were reacting to. Everything else is left out of their extraction.

    Told "only what {npc} saw" in the prompt, the model gave an NPC who had left to
    check the horses the lie told while she was gone, and had another NPC "see" a
    rescue he was nowhere near, in every run. Leaving out something an NPC did see
    is the safe direction; knowing what they couldn't is a story bug."""
    pat = names.pattern(name)
    keep = set()
    for i, m in enumerate(turns):
        if m.role == "system":
            continue
        if pat.search(m.content or "") or m.role == f"character:{name}":
            keep.add(i)
            if i > 0 and turns[i - 1].role == "player":
                keep.add(i - 1)
    return sorted(keep)


async def remember_npcs(kobold, session: StorySession, turns, player: str,
                        first_person: bool = False) -> None:
    """Add notes to session.npc_memory for the NPCs who took part in `turns` (the
    messages a fold pass just covered), each from only the turns they witnessed.
    Best-effort: a failed call leaves that NPC's memory as it was."""
    sc = session.scenario
    if not sc or not turns:
        return
    npcs = {c.id: c for c in sc.characters if not c.is_player and c.name}
    seen = {}
    for cid, c in npcs.items():
        idx = witnessed(turns, c.name)
        if idx:
            seen[cid] = idx
    for cid in sorted(seen, key=lambda c: seen[c][0])[:NPC_NOTES_PER_PASS]:
        transcript = "\n".join(f"{_speaker(turns[i].role, player)}: {turns[i].content}"
                               for i in seen[cid])
        mem = session.npc_memory.setdefault(cid, episodic.PersonMemory())
        instruction = NPC_NOTES_PROMPT.format(npc=npcs[cid].name, player=player,
                                              max_new=NPC_NOTES_MAX_NEW)
        # Shown what the NPC already remembers. Without it the model spent its few notes
        # restating them and dropped the new one (eval, known-and-new: missed 6/6 vs 1/6).
        # Pantheon's long-term fold is the opposite case: no cap, and the list made it
        # answer NONE.
        known = [n.text for n in mem.notes]
        prompt = (instruction + "\n\n"
                  + ("Already remembered (don't repeat):\n" + "\n".join(f"- {k}" for k in known)
                     + "\n\n" if known else "")
                  + f"Events:\n{transcript}\n\nWhat {npcs[cid].name} remembers:")
        try:
            raw = await kobold.generate_answer(prompt, {
                "max_length": 200, "temperature": 0.3, "top_p": 0.9, "rep_pen": 1.05})
        except Exception:
            continue
        kept, junk = clean_memory(raw or "", transcript=transcript, prompt=instruction,
                                  first_person_ok=first_person)
        lines = [l.strip().lstrip("-*•").strip() for l in kept.splitlines()
                 if l.strip().startswith(("-", "*", "•"))]
        # Reasoning written as notes, stray tags, invented dialogue (muninn.consolidate).
        lines = [l for l in lines if l and not l.upper().startswith("NONE")
                 and consolidate.is_note(l)]
        added = episodic.add_notes(mem, keep_facts(lines, prompt=instruction)[:NPC_NOTES_MAX_NEW])
        if added:
            print(f"[memory] {npcs[cid].name}: +{len(added)} note(s)", flush=True)
