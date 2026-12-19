"""Stage A — plan the arc once.

One LLM call per arc. In: the dossier plus a *thin* world summary. Out: eight
beat intents, one line each, no mechanics. Cheap and freely regenerable, since
nothing downstream exists yet.

The summary is deliberately thin (§6 Stage A): location and faction names, and
the questgiver's own faction relations. No creatures, no items, no counts. Stage
A is forbidden from inventing tasks, and the surest way to enforce that is not
to show it the things tasks are made of.
"""

import re
from dataclasses import dataclass, field
from typing import Optional

from .beats import ARC_LENGTH, BEATS
from .llm import Generation, KoboldLLM, LLMError, extract_json
from .models import Dossier, SkeletonBeat, WorldCatalog
from . import prompts

PROMPT_VERSION = "plan.v2"
REPLAN_VERSION = "replan.v2"
# What to call the person doing the quests when the caller has no persona.
DEFAULT_PLAYER = "the player"
MAX_REPAIRS = 2
MAX_INTENT_WORDS = 40


@dataclass
class PlanResult:
    skeleton: list[SkeletonBeat]
    generations: list[Generation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def repairs(self) -> int:
        return max(0, len(self.generations) - 1)


# ---------------------------------------------------------------------------
# The thin world summary
# ---------------------------------------------------------------------------
def world_summary(catalog: WorldCatalog, dossier: Dossier) -> str:
    """Places, powers, and people — no mechanics."""
    lines: list[str] = []

    if catalog.locations:
        lines.append("Places:")
        for loc in catalog.locations:
            tags = f" ({', '.join(loc.tags)})" if loc.tags else ""
            lines.append(f"  - {loc.name}{tags}")

    own = next((f for f in catalog.factions if f.id == dossier.faction), None)
    if catalog.factions:
        lines.append("Powers:")
        for fac in catalog.factions:
            note = ""
            if own and fac.id != own.id:
                stance = own.relations.get(fac.id)
                if stance:
                    note = f" — {own.name} is {stance} to them"
            lines.append(f"  - {fac.name}{note}")

    others = [n for n in catalog.npcs if n.id != dossier.npc_id]
    if others:
        lines.append("People:")
        for npc in others:
            where = catalog.name_of(npc.location) if npc.location else ""
            faction = catalog.name_of(npc.faction) if npc.faction else ""
            detail = ", ".join(p for p in (npc.role, faction, where) if p)
            lines.append(f"  - {npc.name}" + (f" ({detail})" if detail else ""))

    return "\n".join(lines)


def allowed_vocabulary(catalog: WorldCatalog, dossier: Dossier,
                       player_name: str = "") -> set[str]:
    """Every proper-noun word Stage A is permitted to use."""
    words: set[str] = set()
    for name in (
        dossier.name,
        # The planner is told to name the player, so their name is quoted
        # vocabulary rather than an invention.
        player_name or "",
        *(loc.name for loc in catalog.locations),
        *(fac.name for fac in catalog.factions),
        *(npc.name for npc in catalog.npcs),
        # Roles and tags appear in the world summary too, so "Sergeant" and
        # "Quartermaster" are quoted vocabulary, not invention.
        *(npc.role for npc in catalog.npcs),
        *(tag for loc in catalog.locations for tag in loc.tags),
    ):
        words.update(re.findall(r"[A-Za-z']+", name.title()))
    words.update(b.name for b in BEATS)
    # Words that legitimately open a sentence or appear mid-line in any setting.
    words.update({"The", "A", "An", "She", "He", "They", "It", "When", "After",
                  "Her", "His", "Their", "Only", "But", "And", "In", "On", "At"})
    return words


_WORD = re.compile(r"\b[A-Z][a-z]+(?:['\u2019]s)?\b")


def _stem(word: str) -> str:
    """Strip a possessive so `Solvig's` is recognised as `Solvig`."""
    return re.sub(r"['\u2019]s$", "", word)


def _known(word: str, vocabulary: set[str]) -> bool:
    """Vocabulary membership, tolerant of possessives and simple plurals.

    Without this the check reports `Warden` against a catalog that lists
    "The Wardens", and every real invention is lost in that noise.
    """
    stem = _stem(word)
    return (
        stem in vocabulary
        or f"{stem}s" in vocabulary          # Warden -> Wardens
        or stem.rstrip("s") in vocabulary    # Wardens -> Warden
    )


def unknown_proper_nouns(intent: str, vocabulary: set[str]) -> list[str]:
    """Capitalised words the world summary never mentioned.

    Reported, not rejected. An invented place name is a strong signal that the
    summary is too thin or the rules are not landing, and that judgement wants a
    human reading twenty skeletons — not an automatic retry.
    """
    words = _WORD.findall(intent)
    if words and intent.strip().startswith(words[0]):
        words = words[1:]  # sentence-initial capital carries no information
    return sorted({_stem(w) for w in words if not _known(w, vocabulary)})


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def validate_skeleton(
    payload: object, first: int = 1, last: int = ARC_LENGTH
) -> tuple[list[SkeletonBeat], list[str]]:
    """Structural check over beats `first`..`last`.

    The range exists for replanning, which produces only the tail of an arc.
    """
    errors: list[str] = []
    if not isinstance(payload, dict) or "beats" not in payload:
        return [], ['output must be an object with a "beats" array']

    raw = payload["beats"]
    if not isinstance(raw, list):
        return [], ['"beats" must be an array']

    wanted = [b for b in BEATS if first <= b.index <= last]
    if len(raw) != len(wanted):
        errors.append(
            f'"beats" must hold exactly {len(wanted)} entries '
            f"(beats {first} to {last}), got {len(raw)}"
        )

    skeleton: list[SkeletonBeat] = []
    for i, expected in enumerate(wanted):
        if i >= len(raw):
            break
        entry = raw[i]
        if not isinstance(entry, dict):
            errors.append(f"beats[{i}] must be an object")
            continue
        index = entry.get("beat", i + 1)
        if index != expected.index:
            errors.append(f'beats[{i}].beat must be {expected.index}, got {index!r}')
        name = str(entry.get("name", expected.name))
        if name.strip().lower() != expected.name.lower():
            errors.append(f'beats[{i}].name must be "{expected.name}", got {name!r}')
        intent = str(entry.get("intent", "")).strip()
        if not intent:
            errors.append(f"beats[{i}].intent is empty")
        elif len(intent.split()) > MAX_INTENT_WORDS:
            errors.append(
                f"beats[{i}].intent is {len(intent.split())} words; keep it under "
                f"{MAX_INTENT_WORDS} — one sentence of intent, no mechanics"
            )
        else:
            skeleton.append(
                SkeletonBeat(beat=expected.index, name=expected.name, intent=intent)
            )

    if errors:
        return [], errors
    return skeleton, []


# ---------------------------------------------------------------------------
# Stage A
# ---------------------------------------------------------------------------
def build_prompt(dossier: Dossier, catalog: WorldCatalog,
                 player_name: str = DEFAULT_PLAYER) -> str:
    return prompts.load(
        PROMPT_VERSION,
        name=dossier.name,
        user=player_name,
        want=dossier.want,
        need=dossier.need,
        wound=dossier.wound or "(none recorded)",
        faction=catalog.name_of(dossier.faction) if dossier.faction else "(none)",
        constraints="; ".join(dossier.constraints) or "(none)",
        world_summary=world_summary(catalog, dossier),
    )


async def _generate_skeleton(
    llm: KoboldLLM,
    prompt: str,
    dossier: Dossier,
    catalog: WorldCatalog,
    *,
    first: int,
    last: int,
    prompt_version: str,
    seed: Optional[int],
    temperature: float,
    max_length: int,
    player_name: str = DEFAULT_PLAYER,
) -> PlanResult:
    """Shared repair loop for both planning modes."""
    generations: list[Generation] = []
    errors: list[str] = []

    for attempt in range(MAX_REPAIRS + 1):
        this_prompt = prompt if attempt == 0 else (
            prompt + "\n\n" + prompts.load("repair.v1",
                                           errors="\n".join(f"- {e}" for e in errors))
        )
        gen = await llm.complete(
            this_prompt,
            max_length=max_length,
            temperature=temperature,
            seed=None if seed is None else seed + attempt,
            stage="plan" if attempt == 0 else "repair",
            prompt_version=prompt_version,
            attempt=attempt,
        )
        generations.append(gen)

        try:
            payload = extract_json(gen.text, expect=dict)
        except LLMError as e:
            errors = [str(e)]
            continue

        skeleton, errors = validate_skeleton(payload, first=first, last=last)
        if skeleton:
            vocabulary = allowed_vocabulary(catalog, dossier, player_name)
            warnings = [
                f"beat {sk.beat} ({sk.name}) invents proper noun(s): {', '.join(unknown)}"
                for sk in skeleton
                if (unknown := unknown_proper_nouns(sk.intent, vocabulary))
            ]
            return PlanResult(skeleton=skeleton, generations=generations,
                              warnings=warnings)

    raise LLMError(
        f"planning failed for {dossier.name} after {MAX_REPAIRS + 1} attempts: "
        + "; ".join(errors)
    )


async def replan_skeleton(
    llm: KoboldLLM,
    dossier: Dossier,
    catalog: WorldCatalog,
    *,
    pinned: list[SkeletonBeat],
    from_beat: int,
    reason: str = "",
    seed: Optional[int] = None,
    temperature: float = 0.85,
    player_name: str = DEFAULT_PLAYER,
) -> list[SkeletonBeat]:
    """Regenerate beats `from_beat`..8 with the earlier beats pinned as fact (§10)."""
    prompt = prompts.load(
        REPLAN_VERSION,
        name=dossier.name,
        user=player_name,
        want=dossier.want,
        need=dossier.need,
        wound=dossier.wound or "(none recorded)",
        faction=catalog.name_of(dossier.faction) if dossier.faction else "(none)",
        constraints="; ".join(dossier.constraints) or "(none)",
        world_summary=world_summary(catalog, dossier),
        pinned="\n".join(f"  {s.beat}. {s.name}: {s.intent}" for s in pinned)
               or "(nothing yet)",
        reason=reason or "The world no longer matches the original plan.",
        from_beat=from_beat,
        from_beat_name=BEATS[from_beat - 1].name,
    )
    result = await _generate_skeleton(
        llm, prompt, dossier, catalog, first=from_beat, last=ARC_LENGTH,
        prompt_version=REPLAN_VERSION, seed=seed, temperature=temperature,
        max_length=700, player_name=player_name,
    )
    return result.skeleton


async def plan_arc(
    llm: KoboldLLM,
    dossier: Dossier,
    catalog: WorldCatalog,
    *,
    seed: Optional[int] = None,
    temperature: float = 0.85,
    max_length: int = 900,
    player_name: str = DEFAULT_PLAYER,
) -> PlanResult:
    """Generate one eight-beat skeleton, repairing up to `MAX_REPAIRS` times."""
    return await _generate_skeleton(
        llm, build_prompt(dossier, catalog, player_name), dossier, catalog,
        first=1, last=ARC_LENGTH, prompt_version=PROMPT_VERSION,
        seed=seed, temperature=temperature, max_length=max_length,
        player_name=player_name,
    )
