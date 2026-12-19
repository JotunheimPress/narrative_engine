"""Stage C — validate, repair, fall back (§9).

Grammar sampling (§8) makes most of this a formality: an illegal verb or an
unknown ID is unrepresentable by the time output reaches here. What is left is
everything a context-free grammar cannot express:

  * **cross-field agreement** — a `kill` target actually living where the
    objective sends the player
  * **repetition** — the grammar can bound how many objectives there are, not
    stop two of them being identical
  * **the questgiver's constraints** — the failure Stage A could not be prompted
    out of. A skeleton line is prose, but an objective carries an explicit
    location, so "Cotter will not enter Reeve Hall" is exactly checkable *for
    objectives that move Cotter*.
  * **leaked IDs in prose** — `loc.grey_fen` in dialogue is well-formed and
    unreadable

Errors are phrased for two audiences: a human reading a failure, and the model
reading the repair block. Say what is wrong and what would be right.
"""

import re
from dataclasses import dataclass
from typing import Optional

from pydantic import ValidationError as PydanticValidationError

from .beats import Verb, beat
from .models import Dossier, Quest, WorldCatalog
from .scoping import Scope

MAX_COUNT = {Verb.KILL: 8, Verb.FETCH: 5}
_ID_IN_PROSE = re.compile(r"\b(?:npc|loc|item|cre|fac)\.[a-z0-9_]+\b")


# ---------------------------------------------------------------------------
# Dossier constraints
#
# Free text, so this is a small set of explicit patterns rather than an attempt
# at understanding. Anything that does not match is REPORTED as unenforced
# rather than silently ignored — a constraint nobody checks is worse than one
# nobody wrote, because it reads as though it were being honoured.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Constraint:
    kind: str                 # "confined_to" | "avoids" | "protects"
    entity_id: str
    source: str

_NEG = r"(?:cannot|can't|will not|won't|never|unable to|refuses to)"
# "will not be seen LEAVING X" means they stay in X — the opposite of avoiding it.
_CONFINED = re.compile(rf"\b{_NEG}\s+(?:leave|be seen (?:leaving|going))\b", re.I)
_AVOIDS = re.compile(
    rf"\b{_NEG}\s+(?:enter|be seen (?:in|entering|at)|go (?:in)?to|set foot in|"
    r"return to)\b", re.I)
_PROTECTS = re.compile(
    r"\b(?:cannot|can't|will not|won't|never|refuses to)\s+"
    r"(?:harm|hurt|attack|kill|fight|move against|act against)\b", re.I)


def _mentions(text: str, name: str) -> bool:
    words = [w for w in re.findall(r"[A-Za-z]+", name) if w.lower() != "the"]
    return bool(words) and all(
        re.search(rf"\b{re.escape(w)}\b", text, re.I) for w in words
    )


def parse_constraints(
    dossier: Dossier, catalog: WorldCatalog
) -> tuple[list[Constraint], list[str]]:
    """Turn dossier constraint prose into checks. Returns (checks, unenforced)."""
    checks: list[Constraint] = []
    unenforced: list[str] = []

    for text in dossier.constraints:
        matched = False
        if _PROTECTS.search(text):
            for fac in catalog.factions:
                if _mentions(text, fac.name):
                    checks.append(Constraint("protects", fac.id, text))
                    matched = True
        if _CONFINED.search(text) or _AVOIDS.search(text):
            kind = "confined_to" if _CONFINED.search(text) else "avoids"
            for loc in catalog.locations:
                if _mentions(text, loc.name):
                    checks.append(Constraint(kind, loc.id, text))
                    matched = True
        if not matched:
            unenforced.append(text)
    return checks, unenforced


def check_constraints(
    quest: Quest, dossier: Dossier, catalog: WorldCatalog
) -> list[str]:
    """Only objectives that MOVE the questgiver can violate a location constraint.

    The player may go anywhere; the questgiver's promises bind the questgiver.
    `escort` with the questgiver as target is the one objective that takes them
    somewhere, so that is exactly where the check bites.
    """
    checks, _ = parse_constraints(dossier, catalog)
    errors: list[str] = []

    for i, obj in enumerate(quest.objectives):
        moves_questgiver = obj.verb is Verb.ESCORT and obj.target == dossier.npc_id
        for c in checks:
            if c.kind == "confined_to" and moves_questgiver and obj.location != c.entity_id:
                errors.append(
                    f'objectives[{i}] escorts {dossier.name} to '
                    f'"{catalog.name_of(obj.location)}", but they {c.source} — '
                    f'the only place they may be escorted to is '
                    f'"{catalog.name_of(c.entity_id)}"'
                )
            if c.kind == "avoids" and moves_questgiver and obj.location == c.entity_id:
                # Naming the alternatives matters: observed in a full-arc run,
                # the model repeated this same violation for all three attempts
                # when told only what was wrong and not what would be right.
                elsewhere = [
                    l.id for l in catalog.locations
                    if l.id != c.entity_id
                    and not any(o.kind == "avoids" and o.entity_id == l.id
                                for o in checks)
                ]
                errors.append(
                    f'objectives[{i}] escorts {dossier.name} to '
                    f'"{catalog.name_of(c.entity_id)}", but they {c.source}. '
                    f'Escort them somewhere else, or do not escort them at all — '
                    f'this beat also permits objectives that do not move them. '
                    f'Places they may go: '
                    + ", ".join(f'"{catalog.name_of(l)}"' for l in elsewhere)
                )
            if c.kind == "protects" and obj.verb is Verb.KILL:
                creature = next((c2 for c2 in catalog.creatures if c2.id == obj.target), None)
                if creature and creature.faction == c.entity_id:
                    errors.append(
                        f'objectives[{i}] kills {creature.name}, who belongs to '
                        f'{catalog.name_of(c.entity_id)}, but {dossier.name} {c.source}'
                    )
    return errors


# ---------------------------------------------------------------------------
# Stage C
# ---------------------------------------------------------------------------
def validate(
    payload: dict,
    beat_index: int,
    scope: Scope,
    dossier: Dossier,
    catalog: WorldCatalog,
    arc_id: str = "",
) -> tuple[Optional[Quest], list[str], list[str]]:
    """Validate one Stage B payload. Returns (quest, errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Schema, verb whitelist and objective budget (all on the model itself).
    try:
        quest = Quest(
            arc_id=arc_id,
            beat=beat_index,
            title=str(payload.get("title", "")).strip(),
            hook=str(payload.get("hook", "")).strip(),
            completion=str(payload.get("completion", "")).strip(),
            failure=str(payload.get("failure", "")).strip(),
            objectives=payload.get("objectives", []),
            min_completions=beat(beat_index).min_completions
            if beat(beat_index).is_fan_out else 1,
        )
    except PydanticValidationError as e:
        return None, [_terse(err) for err in e.errors()], warnings

    if not quest.objectives:
        return None, ["the quest has no objectives; a beat must give the player something "
                      "to do"], warnings

    in_scope = scope.catalog.ids()
    location_ids = scope.catalog.location_ids()

    # 2. Target resolution.
    for i, obj in enumerate(quest.objectives):
        if obj.target not in in_scope:
            errors.append(f'objectives[{i}].target "{obj.target}" is not in the catalog')
        if obj.location not in location_ids:
            errors.append(f'objectives[{i}].location "{obj.location}" is not a location '
                          f'in scope')

    # 3. Counts within sane bounds for the verb.
    for i, obj in enumerate(quest.objectives):
        cap = MAX_COUNT.get(obj.verb)
        if cap and obj.count > cap:
            errors.append(f'objectives[{i}].count is {obj.count}; at most {cap} for '
                          f'"{obj.verb.value}"')

    # 4. Cross-field agreement — the grammar cannot express this.
    for i, obj in enumerate(quest.objectives):
        if obj.verb is Verb.KILL:
            creature = next((c for c in catalog.creatures if c.id == obj.target), None)
            if creature and creature.location and creature.location != obj.location:
                errors.append(
                    f'objectives[{i}] hunts {creature.name} at '
                    f'"{catalog.name_of(obj.location)}", but they live at '
                    f'"{catalog.name_of(creature.location)}"'
                )
        if obj.verb in (Verb.TALK, Verb.ESCORT):
            npc = next((n for n in catalog.npcs if n.id == obj.target), None)
            if npc and npc.location and npc.location != obj.location:
                # People move; this is odd rather than wrong.
                warnings.append(
                    f"objectives[{i}] meets {npc.name} at "
                    f"{catalog.name_of(obj.location)}, but they are usually at "
                    f"{catalog.name_of(npc.location)}"
                )

    # 5. Repetition — bounded by the grammar, not deduplicated by it.
    seen: set[tuple[str, str]] = set()
    for i, obj in enumerate(quest.objectives):
        key = (obj.verb.value, obj.target)
        if key in seen:
            errors.append(f'objectives[{i}] repeats "{obj.verb.value} {obj.target}"; '
                          f"say it once with a higher count")
        seen.add(key)

    # 6. The questgiver's own constraints.
    errors += check_constraints(quest, dossier, catalog)

    # 7. Leaked IDs in prose.
    for field in ("title", "hook", "completion", "failure"):
        for leaked in _ID_IN_PROSE.findall(getattr(quest, field)):
            errors.append(
                f'{field} contains the raw id "{leaked}"; write the plain name '
                f'"{catalog.name_of(leaked)}" instead'
            )

    # 8. Prose that is present but not actually prose.
    for field in ("hook", "completion", "failure"):
        value = getattr(quest, field)
        if len(value.split()) < 4:
            errors.append(f"{field} is not dialogue ({value!r}); write what "
                          f"{dossier.name} actually says")

    return (quest if not errors else None), errors, warnings


def _terse(err: dict) -> str:
    """A Pydantic error as one line the model can act on."""
    where = ".".join(str(p) for p in err.get("loc", ()))
    return f"{where}: {err.get('msg', 'invalid')}" if where else err.get("msg", "invalid")


def repair_block(errors: list[str]) -> str:
    return "\n".join(f"- {e}" for e in errors)
