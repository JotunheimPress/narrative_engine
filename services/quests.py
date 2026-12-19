"""The quest ledger, told to the story.

The narrative engine (rhapsode/) records each quest outcome in its own ledger, in
SQLite, and the narrator's prompt never saw it: a finished quest survived only if
the narrator had happened to mention it and the rolling summary kept that. When an
outcome is recorded, `record` (the engine's `on_outcome` hook, wired in main.py)
copies it into the session:

  * `StorySession.quest_log`, which `log_block` renders into the system turn;
  * a note in the questgiver's own memory (muninn.episodic, origin "quest", which
    extracted notes can't push out), so they remember what was done for them.

Pure functions on the session: no IO, no model call.
"""
from __future__ import annotations

from muninn import episodic

from models.schema import QuestRecord, StorySession

LOG_MAX_ITEMS = 8        # newest outcomes shown in the prompt
LOG_BUDGET = 900         # characters for the whole block; oldest entries drop first
_VERB = {"completed": "completed", "failed": "failed", "abandoned": "abandoned"}


def player_name(session: StorySession) -> str:
    if session.persona and session.persona.name and session.persona.name != "You":
        return session.persona.name
    sc = session.scenario
    p = next((c for c in (sc.characters if sc else []) if c.is_player), None)
    return p.name if p else "the player"


def _describe(rec: QuestRecord) -> str:
    who = f" for {rec.npc_name}" if rec.npc_name else ""
    line = f"{_VERB.get(rec.outcome, rec.outcome)} \"{rec.title}\"{who}"
    if rec.summary and rec.summary.strip() != rec.title.strip():
        line += f": {rec.summary.strip()}"
    return line


def record(session: StorySession, arc, quest, entry) -> QuestRecord | None:
    """Copy one recorded outcome into the session. Idempotent per quest."""
    if any(r.quest_id == quest.quest_id for r in session.quest_log):
        return None
    sc = session.scenario
    npc = next((c for c in (sc.characters if sc else []) if c.id == arc.character_id), None)
    outcome = getattr(entry.outcome, "value", entry.outcome)
    rec = QuestRecord(
        quest_id=quest.quest_id, arc_id=arc.arc_id, npc_id=arc.character_id or "",
        npc_name=npc.name if npc else "", title=quest.title, outcome=outcome,
        summary=entry.summary or "", beat=entry.beat, at=len(session.messages))
    session.quest_log.append(rec)
    if npc is not None:
        mem = session.npc_memory.setdefault(npc.id, episodic.PersonMemory())
        episodic.add_notes(mem, [f"{player_name(session)} {_describe(rec)}"], origin="quest")
    return rec


def log_block(session: StorySession) -> str:
    """The quest log for the system turn, or "". Newest last; whole entries drop,
    oldest first, to fit LOG_BUDGET."""
    if not session.quest_log:
        return ""
    who = player_name(session)
    head = (f"QUEST LOG (what {who} has done — established, stay consistent with it; "
            "don't retell it):")
    lines = [f"- {who} {_describe(r)}" for r in session.quest_log[-LOG_MAX_ITEMS:]]
    while lines and len(head) + sum(len(l) + 1 for l in lines) > LOG_BUDGET:
        lines.pop(0)
    return head + "\n" + "\n".join(lines) if lines else ""
