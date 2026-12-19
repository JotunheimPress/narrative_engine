"""GBNF generation from a beat and a scoped catalog (§8).

An invalid objective should be structurally *unrepresentable*, not something
caught afterward. The grammar is built per request from (a) the beat's allowed
verbs and (b) the scoped catalog, so the sampler cannot emit an illegal verb or
an ID that does not exist.

**One deliberate strengthening of §8.1.** The spec's illustrative grammar gives
`verb`, `target` and `location` independent enums, which leaves
`{"verb": "kill", "target": "item.rusted_seal"}` perfectly representable — a
well-formed instruction to murder a document. Here each verb gets its own
objective alternative with its own target enum, so verb/target *pairing* is
enforced by the grammar too:

    objective ::= obj-kill | obj-fetch | obj-talk

What GBNF still cannot express is any cross-field agreement — that a `kill`
target actually lives in the location named beside it. That stays a Stage C
semantic check, and always will.

Prose fields are free strings. Constraining them is what flattens voice.
"""

import re
from dataclasses import dataclass

from .beats import Verb, beat
from .scoping import Scope

# Which catalog group each verb may target. This mapping is the reason the
# grammar can enforce pairing, and it is what the tests assert against.
VERB_TARGETS: dict[Verb, str] = {
    Verb.KILL: "creatures",
    Verb.FETCH: "items",
    Verb.TALK: "npcs",
    Verb.ESCORT: "npcs",
    Verb.TRAVEL: "locations",
}

# Verbs whose count is always exactly one — you do not talk to someone four times.
SINGULAR_VERBS = frozenset({Verb.TALK, Verb.ESCORT, Verb.TRAVEL})

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]+$")

_grammar_cache: dict[tuple[str, int, str], str] = {}


class GrammarError(RuntimeError):
    """The scope cannot express any legal objective for this beat."""


@dataclass(frozen=True)
class LegalObjectives:
    """What this (beat, scope) pair permits. The grammar is rendered from this."""

    beat: int
    by_verb: dict[Verb, tuple[str, ...]]     # verb -> allowed target IDs
    locations: tuple[str, ...]

    @property
    def verbs(self) -> tuple[Verb, ...]:
        return tuple(self.by_verb)

    def permits(self, verb: str, target: str) -> bool:
        for v, targets in self.by_verb.items():
            if v.value == verb:
                return target in targets
        return False


def legal_objectives(beat_index: int, scope: Scope) -> LegalObjectives:
    """Intersect the beat's verb budget with what the scope actually contains.

    A verb with no targets in scope is dropped rather than emitted with an empty
    enum — an empty alternative makes the whole grammar unsatisfiable.
    """
    catalog = scope.catalog
    by_verb: dict[Verb, tuple[str, ...]] = {}

    for verb in beat(beat_index).verbs:
        group = getattr(catalog, VERB_TARGETS[verb])
        ids = tuple(e.id for e in group)
        if verb is Verb.TALK and scope.questgiver_id:
            # "Talk to the questgiver" is the turn-in of their own quest, which
            # the client already implies. As an objective it reads as being sent
            # to speak to the person who just spoke to you. `escort` keeps them
            # — beat 7 is precisely "take me home".
            ids = tuple(i for i in ids if i != scope.questgiver_id)
        if ids:
            by_verb[verb] = ids

    locations = tuple(l.id for l in catalog.locations)
    if not by_verb or not locations:
        raise GrammarError(
            f"beat {beat_index} has no expressible objective in this scope "
            f"(verbs={[v.value for v in beat(beat_index).verbs]}, "
            f"{scope.size} ids) — fall back to a template quest"
        )
    return LegalObjectives(beat=beat_index, by_verb=by_verb, locations=locations)


def _enum(ids: tuple[str, ...]) -> str:
    for i in ids:
        if not _SAFE_ID.match(i):
            raise GrammarError(f"catalog id {i!r} is not safe to embed in a grammar")
    return " | ".join(f'"\\"{i}\\""' for i in ids)


def render(legal: LegalObjectives) -> str:
    """Render the GBNF for one quest.

    Two hard-won constraints of KoboldCPP 1.111.2's GBNF parser, both of which
    the spec's illustrative §8.1 grammar violates, and both of which fail
    SILENTLY — an unparseable grammar is not an error, it is unconstrained
    generation that looks fine until you read it:

      1. **One rule per line.** A rule continued onto a second line is dropped.
         §8.1 is written in the wrapped style of llama.cpp's own json.gbnf and
         does not survive here.
      2. **No `/` inside the escape character class.** `["\\/bfnrt]` kills the
         grammar; `["\\bfnrt]` is fine. JSON permits an escaped forward slash
         and we simply give that up — nothing in a quest needs it.

    Bounded repetition (`{0,n}`) IS supported here, so the per-beat objective
    budget is enforced structurally. Without it beat 6 happily emitted nine
    objectives, six of them the same creature.

    `rhapsode/tests/test_grammar.py` pins all of this.
    """
    verbs = list(legal.by_verb)
    alternatives = " | ".join(f"obj-{v.value}" for v in verbs)
    cap = beat(legal.beat).max_objectives

    # Objectives FIRST, then the prose about them.
    #
    # With prose first, the model wrote a hook promising something the grammar
    # then would not let the objectives express — one quest asked the player to
    # fetch a lantern and then emitted `escort`. Generating the mechanics first
    # means every later token is conditioned on what the quest actually is.
    body = " ".join([
        '"\\"objectives\\":" ws objectives ws ","',
        'ws "\\"title\\":" ws string ws ","',
        'ws "\\"hook\\":" ws string ws ","',
        'ws "\\"completion\\":" ws string ws ","',
        'ws "\\"failure\\":" ws string',
    ])

    rules = [
        'root ::= "{" ws quest-body ws "}"',
        f"quest-body ::= {body}",
        f'objectives ::= "[" ws objective (ws "," ws objective){{0,{cap - 1}}} ws "]"',
        f"objective ::= {alternatives}",
    ]

    for verb in verbs:
        count_rule = '"1"' if verb in SINGULAR_VERBS else "count"
        rules.append(
            f'obj-{verb.value} ::= "{{" ws "\\"verb\\":" ws "\\"{verb.value}\\"" ws ","'
            f' ws "\\"target\\":" ws target-{verb.value} ws ","'
            f" ws \"\\\"count\\\":\" ws {count_rule} ws \",\""
            f' ws "\\"location\\":" ws location ws "}}"'
        )
        rules.append(f"target-{verb.value} ::= {_enum(legal.by_verb[verb])}")

    rules += [
        f"location ::= {_enum(legal.locations)}",
        "count ::= [1-9] | [1-9] [0-9]",
        # NOTE: no `/` in the escape class — see the docstring.
        'string ::= "\\"" ([^"\\\\] | "\\\\" ["\\\\bfnrt])* "\\""',
        "ws ::= [ \\t\\n]*",
    ]
    return "\n".join(rules)


def build_grammar(beat_index: int, scope: Scope) -> str:
    """GBNF for one Stage B call, cached on (catalog_id, beat, scope hash).

    Regenerating this per request is wasteful and the scope hash is exact, so
    the cache never serves a grammar built from a different set of IDs.
    """
    key = (scope.catalog.catalog_id, beat_index, scope.hash)
    if key not in _grammar_cache:
        _grammar_cache[key] = render(legal_objectives(beat_index, scope))
    return _grammar_cache[key]


def cache_clear() -> None:
    _grammar_cache.clear()
