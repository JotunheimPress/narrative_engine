"""Stage B — expand one beat into a quest, on demand (§6).

Triggered when the player reaches beat N. The model sees the dossier, the whole
skeleton (continuity depends on it knowing where this is going), the compacted
ledger, the world-state slice, only the catalog subset in scope, and only the
verbs this beat permits — the last two enforced by grammar, not by asking.

Stage C runs on the result, and on failure the specific errors go back as a
repair block. Two retries, then a template quest: the arc must never stall
because generation failed three times.
"""

from dataclasses import dataclass, field
from typing import Optional

from .beats import beat
from .fallbacks.templates import template_quest
from .grammar import GrammarError, build_grammar
from .llm import Generation, KoboldLLM, LLMError, extract_json
from .models import Arc, Dossier, Quest, QuestOutcome, WorldCatalog, WorldDelta
from .scoping import Scope, scope_for_beat
from .validator import repair_block, validate
from . import prompts

PROMPT_VERSION = "expand.v2"
DEFAULT_PLAYER = "the player"
MAX_REPAIRS = 2
BASE_MAX_LENGTH = 900        # step 4 measured truncation at 600
TRUNCATION_GROWTH = 1.6


@dataclass
class ExpansionResult:
    quests: list[Quest]
    generations: list[Generation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    fell_back: bool = False          # a template quest stood in for a failed generation

    @property
    def repairs(self) -> int:
        return sum(1 for g in self.generations if g.attempt > 0)


# ---------------------------------------------------------------------------
# Prompt assembly
# ---------------------------------------------------------------------------
def format_skeleton(arc: Arc, current: int) -> str:
    if not arc.skeleton:
        return "(no skeleton — this arc was not planned)"
    return "\n".join(
        f"{'>' if s.beat == current else ' '} {s.beat}. {s.name}: {s.intent}"
        for s in arc.skeleton
    )


def format_ledger(arc: Arc, catalog: WorldCatalog) -> str:
    """Compacted record of beats already resolved — continuity, not a transcript."""
    entries = [e for e in arc.ledger if e.beat < arc.current_beat]
    if not entries:
        return "Nothing yet. This is the first thing the player has done for them."
    lines = []
    for e in entries:
        verb = {QuestOutcome.COMPLETED: "did",
                QuestOutcome.FAILED: "failed",
                QuestOutcome.ABANDONED: "walked away from"}[e.outcome]
        lines.append(f"- beat {e.beat}: the player {verb} it. {e.summary}".rstrip())
    return "\n".join(lines)


def format_catalog(scope: Scope) -> str:
    groups = (
        ("Places", scope.catalog.locations),
        ("People", scope.catalog.npcs),
        ("Things", scope.catalog.items),
        ("Creatures", scope.catalog.creatures),
    )
    out = []
    for label, group in groups:
        if not group:
            continue
        out.append(f"{label}:")
        for e in group:
            where = getattr(e, "location", "")
            detail = f"  (at {scope.catalog.name_of(where)})" if where else ""
            out.append(f"  {e.id} = {e.name}{detail}")
    return "\n".join(out)


def build_prompt(
    arc: Arc,
    dossier: Dossier,
    catalog: WorldCatalog,
    scope: Scope,
    beat_index: int,
    world_state: str = "",
    siblings: list[Quest] | None = None,
    player_name: str = DEFAULT_PLAYER,
) -> str:
    b = beat(beat_index)
    return prompts.load(
        PROMPT_VERSION,
        n=beat_index,
        beat_name=b.name,
        beat_job=b.job,
        allowed_verbs=", ".join(b.verb_values),
        max_objectives=b.max_objectives,
        npc_name=dossier.name,
        user=player_name,
        voice=dossier.voice or "plainly",
        voice_sample=f'They once said: "{dossier.voice_sample}"'
                     if dossier.voice_sample else "",
        want=dossier.want,
        need=dossier.need,
        constraints="; ".join(dossier.constraints) or "(nothing recorded)",
        skeleton=format_skeleton(arc, beat_index),
        ledger=format_ledger(arc, catalog),
        world_state=world_state or "Nothing unusual.",
        catalog=format_catalog(scope),
        siblings=_sibling_block(siblings or []),
    )


def assign_deltas(quest: Quest) -> Quest:
    """Attach the beat's relationship movement.

    Deliberately not generated. Under the core invariant the model does not own
    progression, and how much a quest shifts trust IS progression — letting it
    propose the numbers is how an arc ends up resolved at beat 3.
    """
    quest.world_deltas = [
        WorldDelta(key=f"rel.{axis}", op="add", value=value)
        for axis, value in beat(quest.beat).deltas
    ]
    return quest


def _sibling_block(siblings: list[Quest]) -> str:
    """Beat 4's fan-out is only a fan-out if the siblings differ.

    Given the same prompt and only a different seed, the model wrote the same
    quest twice — two "talk to Cotter Shaw at the Old Span" with different
    titles. Showing it what already exists is what makes the group a group.
    """
    if not siblings:
        return ""
    lines = ["## Other quests already written for this beat",
             "",
             "These exist. Write something different — a different problem, different "
             "people, different objectives. Do not restate or continue them.",
             ""]
    for q in siblings:
        objs = ", ".join(f"{o.verb.value} {o.target}" for o in q.objectives)
        lines.append(f'- "{q.title}" — {objs}')
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Stage B
# ---------------------------------------------------------------------------
async def expand_quest(
    llm: KoboldLLM,
    arc: Arc,
    dossier: Dossier,
    catalog: WorldCatalog,
    beat_index: int,
    *,
    scope: Optional[Scope] = None,
    sibling: int = 0,
    temperature: float = 0.85,
    world_state: str = "",
    siblings: list[Quest] | None = None,
    player_name: str = DEFAULT_PLAYER,
) -> ExpansionResult:
    """One quest for one beat, validated and repaired. Falls back to a template."""
    scope = scope or scope_for_beat(
        catalog, dossier, beat_index, skeleton=arc.skeleton, ledger=arc.ledger
    )
    generations: list[Generation] = []
    warnings: list[str] = list(scope.notes)

    def fallback(reason: str) -> ExpansionResult:
        quest = template_quest(beat_index, dossier, catalog, seed=arc.seed,
                               arc_id=arc.arc_id, sibling=sibling)
        return ExpansionResult(quests=[quest], generations=generations,
                               warnings=warnings, errors=[reason], fell_back=True)

    try:
        grammar = build_grammar(beat_index, scope)
    except GrammarError as e:
        return fallback(str(e))

    prompt = build_prompt(arc, dossier, catalog, scope, beat_index, world_state,
                          siblings=siblings, player_name=player_name)
    # §9.2: the same arc regenerates identically. Siblings must differ from each
    # other, or beat 4's fan-out is the same quest two to four times.
    seed = arc.seed + beat_index * 100 + sibling
    max_length = BASE_MAX_LENGTH
    errors: list[str] = []

    for attempt in range(MAX_REPAIRS + 1):
        this_prompt = prompt if attempt == 0 else (
            prompt + "\n\n## Your previous answer was rejected\n\n"
            + repair_block(errors) + "\n\nWrite the whole quest again, corrected."
        )
        try:
            gen = await llm.complete(
                this_prompt, grammar=grammar, max_length=max_length,
                temperature=temperature, seed=seed + attempt,
                stage="expand" if attempt == 0 else "repair",
                prompt_version=PROMPT_VERSION, attempt=attempt,
            )
        except LLMError as e:
            return fallback(f"generation failed: {e}")
        generations.append(gen)

        if gen.truncated:
            # A grammar keeps output well-formed only if allowed to finish.
            errors = [f"the answer was cut off at {max_length} tokens; be more concise"]
            max_length = int(max_length * TRUNCATION_GROWTH)
            continue

        try:
            payload = extract_json(gen.text, expect=dict)
        except LLMError as e:
            errors = [str(e)]
            continue

        quest, errors, quest_warnings = validate(
            payload, beat_index, scope, dossier, catalog, arc_id=arc.arc_id
        )
        warnings += quest_warnings
        if quest:
            assign_deltas(quest)
            return ExpansionResult(quests=[quest], generations=generations,
                                   warnings=warnings)

    return fallback("validation failed after "
                    f"{MAX_REPAIRS + 1} attempts: " + "; ".join(errors))


async def expand_beat(
    llm: KoboldLLM,
    arc: Arc,
    dossier: Dossier,
    catalog: WorldCatalog,
    beat_index: int,
    *,
    temperature: float = 0.85,
    world_state: str = "",
    player_name: str = DEFAULT_PLAYER,
) -> ExpansionResult:
    """Every quest for a beat — one, or beat 4's sibling group."""
    scope = scope_for_beat(
        catalog, dossier, beat_index, skeleton=arc.skeleton, ledger=arc.ledger
    )
    combined = ExpansionResult(quests=[])
    for sibling in range(beat(beat_index).min_quests):
        result = await expand_quest(
            llm, arc, dossier, catalog, beat_index, scope=scope, sibling=sibling,
            temperature=temperature, world_state=world_state,
            siblings=list(combined.quests), player_name=player_name,
        )
        combined.quests += result.quests
        combined.generations += result.generations
        combined.warnings += result.warnings
        combined.errors += result.errors
        combined.fell_back |= result.fell_back

    for quest in combined.quests:
        quest.min_completions = (beat(beat_index).min_completions
                                 if beat(beat_index).is_fan_out else 1)
    return combined
