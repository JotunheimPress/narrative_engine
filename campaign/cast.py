"""A campaign's cast in character circles. Ported from Whimsy's services/cast.py (companion
`5ecfd6c`, which includes the fixes after the phase 1 snapshot: family seeds already met,
shortened names, family words in tags, merge).

    core       the player character (and, later, a primary AI character)
    side       recurring characters made from a template
    associate  supporting characters with a compact profile (a template's or scenario's People)
    ephemeral  people the narrator makes up in a scene; disposable after it unless pinned

Tier is how much the campaign keeps and loads about someone. It is not closeness,
importance or presence: presence (present / nearby / absent) is a separate field, and
relationships are edges between members, independent of both.

Everything here is a plain function over WorldState. campaign/service.py commits what these
return as events, so every change has an event id behind it.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
import uuid
from typing import Dict, Iterable, List, Optional, Tuple

from campaign import calendar
from campaign.models import (CastMember, PlayerCharacter, RelationshipEdge, Scenario, Template,
                             TierChange, World, WorldState)

RANK = {"ephemeral": 0, "associate": 1, "side": 2}
EPHEMERAL_PER_SCENE = 4
PROFILE_CHARS = 300
NAME_CHARS = 40
# Speaker tags that are a voice, not a person to keep.
GENERIC = {"narrator", "narration", "everyone", "all", "crowd", "voice", "voices", "someone",
           "somebody", "unknown", "stranger", "people", "the crowd", "gm", "game master", "?"}


class CastError(ValueError):
    """A cast change that isn't allowed; the message says why, for the player."""


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _clean_name(name: str) -> str:
    return " ".join(str(name or "").split())[:NAME_CHARS]


# --------------------------------------------------------------------------
# Building the cast at campaign start
# --------------------------------------------------------------------------
def seed_met(rel_type: str, has_met: Optional[bool] = None) -> bool:
    """Whether a seeded relationship means the two already know each other. A relationship is
    written about someone you know (a father, a rival, a teacher), so yes, unless the seed says
    has_met: false or calls them a stranger. The scenario's own notes toward the player come
    after and have the last word."""
    if isinstance(has_met, bool):
        return has_met
    return (rel_type or "").strip().lower() not in ("stranger", "strangers")


def play(m: CastMember, t: Template) -> None:
    """This player's member is who the template describes (PLAY_AS_CAST_PLAN.md): they know what it knew, and are
    meant by its names."""
    m.template_id = t.id
    names = [n for n in (_clean_name(t.name), *t.aliases) if n and n.lower() != m.display_name.lower()]
    m.aliases = list(dict.fromkeys(m.aliases + names))[-12:]


def known_as(state: WorldState, templates: Dict[str, Template], member_id: str, t: Template) -> None:
    """What the others hold toward template `t` they hold toward the player who plays it. Someone only `t` itself
    names has met them, but how they feel isn't said there. An edge that is there already stays."""
    by_seed = {}
    for m in list(state.cast.values()):
        other = templates.get(m.template_id)
        if other is None or m.role == "player":
            continue
        if other.seed_id:
            by_seed[other.seed_id] = m.id
        for r in other.relationships:
            if t.seed_id and r.character_id == t.seed_id and not state.edge(m.id, member_id):
                state.edges.append(RelationshipEdge(
                    source=m.id, target=member_id, note="; ".join(x for x in (r.type, r.initial_attitude) if x),
                    relation=r.type, has_met=seed_met(r.type, r.has_met)))
    for r in t.relationships:
        mid = by_seed.get(r.character_id)
        if mid and not state.edge(mid, member_id):
            state.edges.append(RelationshipEdge(source=mid, target=member_id, has_met=seed_met(r.type, r.has_met)))
    for person in t.people:
        name = _clean_name(person.name)
        if not name:
            continue
        mid = match(state, name)
        if not mid:
            mid = new_id("a")
            head = f"{person.relation} of {state.cast[member_id].display_name}" if person.relation else ""
            state.cast[mid] = CastMember(id=mid, display_name=name, tier="associate",
                                         profile=": ".join(x for x in (head, person.about) if x)[:PROFILE_CHARS])
        if mid != member_id and state.cast[mid].role != "player" and not state.edge(mid, member_id):
            state.edges.append(RelationshipEdge(source=mid, target=member_id, note=person.relation,
                                                relation=person.relation, has_met=seed_met(person.relation)))


def build(player: PlayerCharacter, world: World, scenario: Optional[Scenario], templates: Dict[str, Template],
          start: dict, played: Optional[Dict[str, Tuple[CastMember, Template]]] = None,
          ) -> Tuple[Dict[str, CastMember], List[RelationshipEdge]]:
    """The starting cast and edges.

    - the player character: core, player, present
    - the world's cast and the scenario's (templates): side, present if the scenario starts
      them there
    - People of those templates and of the scenario: associates
    - edges: the scenario's notes toward the player, the templates' seeded relationships
      (already met, see seed_met), and each template's relation to its People
    - `played`: the player characters made from a template, by id, as the members they are. The template
      isn't in the casts given here; what the others hold toward it is toward them (known_as)
    A name that matches someone already in the cast links to them instead of duplicating."""
    state = WorldState()
    cast = state.cast                  # the state's own dict: every check below sees additions
    edges = state.edges
    pid = player.id
    cast[pid] = CastMember(id=pid, display_name=player.name or "Player", player_id=pid,
                           tier="core", role="player", presence="present")
    for mid, (member, _) in (played or {}).items():
        cast[mid] = member
    present = set(start.get("present") or [])
    sides = [c for c in dict.fromkeys(list(world.cast) + list(scenario.members if scenario else [])
                                      + list(present)) if c in templates]
    for cid in sides:
        t = templates[cid]
        cast[cid] = CastMember(id=cid, display_name=_clean_name(t.name) or "Someone", template_id=cid,
                               tier="side", aliases=list(t.aliases),
                               presence="present" if cid in present else "absent")

    def add_associate(person, owner: Optional[str]) -> None:
        name = _clean_name(person.name)
        if not name:
            return
        relation, about = person.relation, person.about
        found = match(state, name)
        if found:
            mid = found
        else:
            owner_name = cast[owner].display_name if owner else ""
            head = f"{relation} of {owner_name}" if (relation and owner_name) else relation
            mid = new_id("a")
            cast[mid] = CastMember(id=mid, display_name=name, tier="associate",
                                   profile=": ".join(x for x in (head, about) if x)[:PROFILE_CHARS])
        if owner and relation and mid != owner and not state.edge(owner, mid):
            edges.append(RelationshipEdge(source=owner, target=mid, note=relation, relation=relation,
                                          has_met=seed_met(relation)))

    for cid in sides:
        for person in templates[cid].people:
            add_associate(person, cid)
    for person in (scenario.people if scenario else []):
        add_associate(person, None)

    # Seeded relationships between templates (and toward the player), by seed id, or by template id where a
    # character added from a content hub knows one that has no seed id (campaign/hub_in.py).
    by_seed = {c: c for c in sides}
    by_seed.update({templates[c].seed_id: c for c in sides if templates[c].seed_id})
    if player.seed_id:
        by_seed[player.seed_id] = pid
    for cid in sides:
        for r in templates[cid].relationships:
            target = by_seed.get(r.character_id)
            if target and target != cid and not state.edge(cid, target):
                note = "; ".join(x for x in (r.type, r.initial_attitude) if x)
                edges.append(RelationshipEdge(source=cid, target=target, note=note, relation=r.type,
                                              has_met=seed_met(r.type, r.has_met)))
    for mid, (_, t) in (played or {}).items():
        known_as(state, templates, mid, t)
    for cid, n in (start.get("notes") or {}).items():
        if cid in cast and cid != pid:
            e = state.edge(cid, pid)
            if e is None:
                e = RelationshipEdge(source=cid, target=pid)
                edges.append(e)
            e.has_met = bool(n.get("has_met"))
            if n.get("note"):
                e.note = n["note"]
    return cast, edges


def fill_relations(state: WorldState, templates: Dict[str, Template], player: PlayerCharacter) -> None:
    """Edges without a `relation` (a cast imported from Whimsy before it had one) get it from
    the templates' seeded relationships: what each one is to the player ("mother"). A scenario
    note may have replaced the edge's note, so the note can't be relied on for it. Changes
    only the loaded copy."""
    me = state.player()
    if me is None:
        return
    plays = templates.get(me.template_id)
    seeds = {player.seed_id, plays.seed_id if plays is not None else ""} - {""}
    if not seeds:
        return
    for m in state.cast.values():
        t = templates.get(m.template_id)
        e = state.edge(m.id, me.id)
        if t is None or e is None or e.relation:
            continue
        for r in t.relationships:
            if r.character_id in seeds and r.type:
                e.relation = r.type
                break


# --------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------
# First words of group names, not anyone's name: "house" made House Elves "named" by
# "house-elf rights" and "House Halden" (Whimsy #129, 2026-11-18).
COMMON_FIRST_WORDS = {"house", "castle", "palace", "school", "town", "city", "village", "temple",
                      "guild", "court", "royal", "kitchen", "stable", "tavern", "ship", "harbor",
                      "harbour", "dock", "gate", "night", "day"}


# Words in front of a name that aren't the name itself: "Old Tom" is called Tom, "Captain Marrow"
# Marrow (Whimsy #109). A title still names its one holder on its own ("[Captain]"); an epithet that
# ordinary prose is full of does not ("an old man" is not Old Tom).
TITLES = {"captain", "capt", "mr", "mrs", "ms", "miss", "mister", "madam", "madame", "lady", "lord",
          "sir", "dame", "doctor", "dr", "professor", "prof", "master", "mistress", "father",
          "mother", "sister", "brother", "aunt", "uncle", "granny", "grandma", "grandpa", "saint",
          "st", "king", "queen", "prince", "princess", "duke", "duchess", "sergeant", "sgt",
          "lieutenant", "lt", "commander", "colonel", "general", "admiral", "reverend", "rev"}
EPITHETS = {"old", "young", "little", "big", "wee"}


def given_name(full: str) -> str:
    """The word a name is called by: the first one after any titles and epithets ("old tom" ->
    "tom", "lady eleanor halden" -> "eleanor"); "" for a one-word name."""
    parts = full.split()
    if len(parts) < 2:
        return ""
    rest = list(parts)
    while len(rest) > 1 and rest[0].strip(".") in TITLES | EPITHETS:
        rest = rest[1:]
    return rest[0]


def name_index(state: WorldState) -> Dict[str, str]:
    """Lower-case full name, alias and given name (`given_name`) -> member id. A leading title is a
    key too, but not an everyday epithet ("old") or a group word ("house"). A key two members share
    stays unresolved rather than guessed. Disposable and archived members are in it, so someone who
    comes back is recognised."""
    out: Dict[str, str] = {}
    firsts: Dict[str, set] = {}
    for m in state.cast.values():
        full = m.display_name.strip().lower()
        for k in {full, *(a.strip().lower() for a in m.aliases)}:
            if k:
                out[k] = m.id
        parts = full.split()
        if len(parts) > 1:
            lead = parts[0].strip(".")
            for k in {given_name(full), "" if lead in EPITHETS else parts[0]} - {""} - COMMON_FIRST_WORDS:
                firsts.setdefault(k, set()).add(m.id)
    for first, ids in firsts.items():
        if len(ids) == 1 and first not in out:
            out[first] = next(iter(ids))
    return out


def _name_words(name: str) -> List[str]:
    """Lower-case words; "MorganHalden" is two (a model ran them together, measured on the
    port's live check, 2026-11-12)."""
    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name or "")
    return re.findall(r"[\w-]+", re.sub(r"['\u2019]s\b", "", name.lower()))


SQUASH_MIN = 6        # letters a cut-short name needs before it counts as one member's


def _squash(name: str) -> str:
    return "".join(_name_words(name))


def squashed_matches(state: WorldState, name: str) -> List[str]:
    """Members whose full name (or an alias), spaces ignored, is the name or starts with it:
    "[Vivienne Ashcrofthald]" is Vivienne Ashcroft Halden cut short."""
    sq = _squash(_clean_name(name))
    if len(sq) < SQUASH_MIN:
        return []
    return [m.id for m in state.cast.values()
            if any(_squash(n).startswith(sq) for n in [m.display_name, *m.aliases] if n)]


def _cast_words(state: WorldState) -> set:
    return {w for m in state.cast.values() for n in [m.display_name, *m.aliases] for w in _name_words(n)}


FUZZY_MIN = 5         # letters a name word needs before a one-letter slip still matches it


def _one_off(a: str, b: str) -> bool:
    """At most one letter changed, added or dropped."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) <= 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def same_word(a: str, b: str) -> bool:
    """The same name word, allowing a one-letter slip in a long one: Whimsy's model wrote
    "[Vivienne Haldon]" for Vivienne Ashcroft Halden (2026-11-12). Short words must match
    exactly, or Mara would be Mary."""
    return a == b or (min(len(a), len(b)) >= FUZZY_MIN and _one_off(a, b))


def _in_order(part: List[str], whole: List[str]) -> bool:
    """Each word of `part` in `whole`, in order (a one-letter slip in a long word allowed)."""
    it = iter(whole)
    return all(any(same_word(w, x) for x in it) for w in part)


def partial_matches(state: WorldState, name: str) -> List[str]:
    """Members whose full name (or an alias) holds the name's words in order: "Vivienne
    Ashcroft" and "Vivienne Halden" are both Vivienne Ashcroft Halden. Models shorten long
    names freely (measured on the Haldon campaign); without this each shortening became a new
    person met in passing, and the next "[Vivienne]" was then ambiguous between them."""
    words = _name_words(_clean_name(name))
    if not words:
        return []
    out = []
    for m in state.cast.values():
        names = [m.display_name, *m.aliases]
        if any(_in_order(words, _name_words(n)) for n in names if n):
            out.append(m.id)
    return out


# What the narrator calls family in a speaker tag ("[Mum]"), by the relation it means.
KIN = {
    "mother": ("mother", "mum", "mom", "mam", "mama", "mamma", "mummy", "mommy", "ma"),
    "father": ("father", "dad", "papa", "pa", "daddy", "pop", "pops"),
    "grandmother": ("grandmother", "gran", "grandma", "granny", "nan", "nana", "nanna", "grandmama"),
    "grandfather": ("grandfather", "grandpa", "grandad", "granddad", "gramps", "grandpapa", "grampa"),
    "sister": ("sister", "sis"),
    "brother": ("brother", "bro"),
    "aunt": ("aunt", "auntie", "aunty"),
    "uncle": ("uncle",),
    "wife": ("wife",),
    "husband": ("husband",),
    "daughter": ("daughter",),
    "son": ("son",),
    "cousin": ("cousin",),
}
_KIN = {w: k for k, ws in KIN.items() for w in ws}
_KIN_SKIP = {"my", "our", "your", "the", "his", "her", "their", "younger", "older", "elder",
             "little", "big", "baby", "eldest", "youngest", "twin"}


def _kin(words: List[str]) -> str:
    """The one relation a few words name ("younger sister" -> sister), else ""."""
    rest = [w for w in words if w not in _KIN_SKIP]
    return _KIN.get(rest[0], "") if len(rest) == 1 else ""


def kin_matches(state: WorldState, name: str) -> List[str]:
    """Members who are the player's <relation> when the tag is only that: "[Mum]",
    "[Grandfather]", "[My younger sister]". Read from each member's edge toward the player
    (`relation`, else the first part of an older edge's note)."""
    player = state.player()
    kin = _kin(_name_words(_clean_name(name)))
    if player is None or not kin:
        return []
    return _relatives(state, kin, {x.id for x in state.players()} | {player.id})      # toward any player character (#6)


def _told_kin(relation: str, m: CastMember, target: CastMember) -> str:
    """The relation a tie written as a sentence says `m` is to `target`, else "". The memory job writes these over the
    seeded word ("Brian's father; Brian is his son", #76). Read only where it is plain whose relative it is: the first
    clause says it with the target's name ("Brian's father", "father of Brian") or about `m` by name ("Nathaniel is his
    father"), and says nothing more. "Brian's father trusts him", "her father" and "sees Brian as her father" are not."""
    def names(x: CastMember) -> str:
        full = x.display_name.strip().lower()
        return "(?:" + "|".join(re.escape(n) for n in sorted({full, *full.split()[:1], given_name(full)} - {""},
                                                             key=len, reverse=True)) + ")"
    clause = re.split(r"[;,.:(]", (relation or "").lower().replace("\u2019", "'"))[0].strip()
    me, them = names(m), names(target)
    word = r"(?:(?:" + "|".join(sorted(_KIN_SKIP)) + r"|own|only|beloved|dear|estranged|adopted|adoptive)\s+)*(" \
        + "|".join(sorted(_KIN, key=len, reverse=True)) + r")"
    end = r"(?:\s+(?:and|who|by blood|by adoption|by marriage)(?!\w).*)?$"
    for pattern in (rf"(?:{me}\s+is\s+)?{them}'s?\s+{word}{end}",
                    rf"{me}\s+is\s+(?:his|her|their)\s+{word}{end}",
                    rf"(?:{me}\s+is\s+)?(?:the\s+|a\s+)?{word}\s+(?:of|to)\s+{them}{end}"):
        if found := re.match(pattern, clause):
            return _KIN[found.group(1)]
    return ""


def _relatives(state: WorldState, kin: str, theirs: set) -> List[str]:
    """Members who are this relation (a key of KIN) to any of `theirs`, in the order of their edges."""
    out = []
    for e in state.edges:
        m = state.cast.get(e.source)
        if e.target not in theirs or m is None or m.role == "player" or m.status == "archived":
            continue
        rel = e.relation or e.note.split(";")[0]
        if kin in (_kin(_name_words(rel)), _told_kin(rel, m, state.cast[e.target])) and m.id not in out:
            out.append(m.id)
    return out


def match(state: WorldState, name: str) -> str:
    """The member a name means: a full name, alias or unshared first name, else a shortened
    name that fits exactly one member, else a family word for exactly one of the player's
    relatives ("[Mum]"), with or without their name after it ("[Grandmother Eleanor]").
    "" when it fits nobody, or several."""
    found = name_index(state).get(_clean_name(name).lower(), "")
    if found:
        return found
    partial = partial_matches(state, name)
    if partial:
        return partial[0] if len(partial) == 1 else ""
    squashed = squashed_matches(state, name)
    if squashed:
        return squashed[0] if len(squashed) == 1 else ""
    kin = kin_matches(state, name)
    if kin:
        return kin[0] if len(kin) == 1 else ""
    words = _clean_name(name).split()
    if len(words) > 1 and _KIN.get(_name_words(words[0])[0] if _name_words(words[0]) else ""):
        return match(state, " ".join(words[1:]))
    return close_match(state, name)


CLOSE_MIN_LETTERS = 10    # a tag this long (spaces ignored) before a whole-name match counts
CLOSE_MIN_RATIO = 0.84    # how alike the tag and the name must be (difflib ratio)
CLOSE_LEAD = 0.08         # how much closer than the next member's name


def close_match(state: WorldState, name: str) -> str:
    """The member whose whole name the tag is a misspelling of, when no other rule found one (Whimsy
    #92: only 2 of about 30 "[Hermione Jean Granger]" tags were spelled right, and "[Hermione Jran
    Granger]" matched nobody). Compared spaces ignored, against every member's name and aliases; the
    best must be close and clearly ahead of the next."""
    sq = _squash(_clean_name(name))
    if len(sq) < CLOSE_MIN_LETTERS:
        return ""
    scores = []
    for m in state.cast.values():
        best = max((SequenceMatcher(None, sq, _squash(n)).ratio()
                    for n in [m.display_name, *m.aliases] if n), default=0.0)
        scores.append((best, m.id))
    scores.sort(reverse=True)
    if not scores or scores[0][0] < CLOSE_MIN_RATIO:
        return ""
    if len(scores) > 1 and scores[0][0] - scores[1][0] < CLOSE_LEAD:
        return ""
    return scores[0][1]


def mentioned(state: WorldState, text: str) -> List[str]:
    """Members named in the text, as whole words."""
    low = (text or "").lower()
    found = []
    for key, mid in sorted(name_index(state).items(), key=lambda kv: -len(kv[0])):
        if mid not in found and re.search(rf"(?<!\w){re.escape(key)}(?!\w)", low):
            found.append(mid)
    return found


# "Ron's plate" is about the plate. One word only: "I ask Mara what's wrong" keeps Mara. "That's Mara, by the window" is no
# possessive: taken out, it would leave her name opening the sentence.
_POSSESSIVE = re.compile(r"(?<!\w)(?!(?:that|this|here|there|it|he|she|who|what|where|how|when|let)['\u2019])[^\W\d_]+['\u2019]s(?!\w)", re.I)
_TITLE_STOP = re.compile(r"(?<!\w)(mr|mrs|ms|dr|prof|st|sr|jr|mme)\.", re.I)
_BREAK = r"[,.!?;:*\"\u201c\u201d()\u2026\u2014-]"
_SENTENCE = re.compile(r"[^.!?\u2026*\n\"\u201c\u201d]+")
# The name called out: "Miss Granger, …", "I'm good, Ron... thanks", "And Hermione… that is astute!",
# "Hey Mara, …" (set off on both sides), or "Mara can you help?" (opening what is said to them).
_OPENER = (r"(?:^|" + _BREAK + r")\s*(?:(?:and|but|so|oh|well|yes|no|thanks|thank you|please|now|hey|hi|hello|sorry|"
           r"excuse me|good (?:morning|afternoon|evening|night))\s+)?"
           r"(?:(?:miss|mr|mrs|ms|professor|sir|madam|master|dear)\s+)?{key}")
_CALLED = _OPENER + (r"(?:\s*(?:$|" + _BREAK + r")|\s+(?:can|could|will|would|do|does|did|are|were|have|has|what|where|"
                     r"why|how|when|who|which|tell|show|look|listen|come|please|you)(?!\w))")


# A family word called out (#76): "Father. Allow me …", "Dad, …", "Dad can you help?". Closer than a name, since these are
# ordinary words: "Father would never allow it", "my father-in-law, …" and "my mother, father, and sister" call nobody.
_KIN_CALLED = _OPENER.replace("{key}", r"(?<!\w-)(?<!, and )(?<!, or ){key}(?!-\w)(?!\s*,\s*(?:and|or)\s+(?:(?:my|our|the)\s+)?\w+\s*(?:$|"
                              + _BREAK + "))") + (
    r"(?:\s*(?:$|" + _BREAK + r")|\s+(?:(?:can|could|will|would|do|does|did|are|were|have|has)\s+you|what|where|why|how|"
    r"when|who|which|tell|show|look|listen|come|please|you)(?!\w))")
_NOT_CALLED = {"pop", "pops"}              # "*Pop!* The cork flies": a sound far more often than a father
# Who is being introduced, not spoken to (#76): "… introduce you to your granddaughter, Mira", "This is my sister, Mara".
# Only after words that introduce: "Thank you for your help, Mara" is to her.
_RELATIVE = "|".join(sorted({*_KIN, "granddaughter", "grandson", "grandchild", "niece", "nephew", "child", "twin", "friend",
                             "stepmother", "stepfather", "stepsister", "stepbrother", "fiancée", "fiancé", "fiancee",
                             "fiance"}, key=len, reverse=True))
_INTRODUCED = re.compile(r"(?<!\w)(?:introduc\w*|meet|present|(?:this|here|that) is|(?:this|here|that)['\u2019]s)(?!\w)"
                         r"[^.!?\u2026*\n\"\u201c\u201d]*?(?<!\w)(my|your|our|his|her|their)\s+(?:[\w-]+\s+){0,2}?"
                         r"(" + _RELATIVE + r")\s*,\s*$")


def _introduced(state: WorldState, member_id: str, before: str) -> bool:
    """Whether the words before a name make it the name of somebody being introduced. "Meet my father, Mara" is to Mara when
    the player's father is somebody else."""
    m, player = _INTRODUCED.search(before), state.player()
    if m is None:
        return False
    if m.group(1) in ("my", "our") and m.group(2) in _KIN and player is not None:
        own = _relatives(state, _KIN[m.group(2)], {player.id})
        return not own or member_id in own
    return True


def _kin_words(state: WorldState, member_id: str) -> set:
    """The family words that mean this member when the player calls them out: what they are to the player's character
    ("father", "dad"), if nobody else in the scene is that too. Not a word somebody in the scene is called by. None with
    several players: the action doesn't say here whose father is meant."""
    player = state.player()
    if player is None or len(state.players()) > 1:
        return set()
    here, names = set(state.present()), name_index(state)
    return {w for kin, words in KIN.items()
            if [m for m in _relatives(state, kin, {player.id}) if m in here] == [member_id]
            for w in words if w not in _NOT_CALLED and names.get(w) not in here}


def _to(state: WorldState, member_id: str, text: str) -> tuple:
    """(called out, in something the player's character does) for this member in the player's action."""
    said = _TITLE_STOP.sub(r"\1", _POSSESSIVE.sub(" ", text or "")).lower()
    called = any(re.search(_KIN_CALLED.replace("{key}", w), said, re.M) for w in _kin_words(state, member_id))
    keys = {k for k, mid in name_index(state).items() if mid == member_id} | _last_names(state, member_id)
    acted = False
    for key in sorted(keys, key=len, reverse=True):
        k = re.escape(key)
        called = called or any(not _introduced(state, member_id, said[:m.start("key")]) for m in
                               re.finditer(_CALLED.replace("{key}", f"(?P<key>{k})"), said, re.M))
        for m in re.finditer(rf"(?<!\w){k}(?!\w)", said):
            sentence = next((x.group(0) for x in _SENTENCE.finditer(said) if x.start() <= m.start() < x.end()), "")
            acted = acted or bool(said[:m.start()].count("*") % 2                 # inside *an action*
                                  or re.match(r"\W*i\b(?!['\u2019])", sentence))   # "I ask Mara …", not "I'm sure Mara …"
    return called, acted


def spoken_to(state: WorldState, member_id: str, text: str) -> bool:
    """Whether the player's action is to this member, not only about them: their name called out
    ("Harry, …"), or a word for the relative they are ("Father. …"), or their name in something the player's
    character does ("I turn to Harry", "*smiles at Harry*").
    "She and Hermione think alike" only talks about her. A possessive is neither."""
    return any(_to(state, member_id, text))


def addressed(state: WorldState, text: str, templates: dict) -> Optional[CastMember]:
    """The one character the player's action is to (ADDRESSED_VOICE_PLAN.md D-1, D-9): in the scene,
    not the player, not held for the GM, with a template to write them from. None when it is to
    nobody or to several ("Morrow, they are allies. *I smile at Hermione*" is to both)."""
    player = state.player()
    named = [m for m in state.present() if m != (player.id if player else "") and spoken_to(state, m, text)]
    if len(named) != 1:
        return None
    m = state.cast[named[0]]
    return m if not m.held and m.template_id in templates else None


# --------------------------------------------------------------------------
# During play
# --------------------------------------------------------------------------
def add_ephemeral(state: WorldState, name: str, first_line: str) -> Optional[CastMember]:
    """Someone the narrator voiced who isn't in the cast: a provisional member of this
    scene. None for a generic voice, the player's name, or a scene already full of them."""
    name = _clean_name(name)
    if len(name) < 2 or name.lower() in GENERIC:
        return None
    for player in [m for m in state.cast.values() if m.role == "player"]:        # every player character (#6)
        if name.lower() in (player.display_name.lower(), (player.display_name.lower().split() or [""])[0]):
            return None
    if match(state, name) or partial_matches(state, name) or kin_matches(state, name):
        return None                     # someone already in the cast, maybe ambiguously
    known = _cast_words(state)
    if all(any(same_word(w, k) for k in known) for w in _name_words(name)):
        return None                     # "[AlistairGareth]": cast names mashed up, nobody new
    words = re.sub(r"['\u2019]s\b", "", name).replace(",", " ").split()
    index = name_index(state)
    if any(" ".join(words[:k]).lower() in index and all(w[:1].islower() for w in words[k:])
           for k in range(1, len(words))):
        return None                     # "Mara continues": someone already in the cast
    here = [m for m in state.cast.values() if m.tier == "ephemeral" and m.scene == state.scene]
    if len(here) >= EPHEMERAL_PER_SCENE:
        return None
    line = " ".join((first_line or "").split())
    where = f" (met at {state.location})" if state.location else ""
    m = CastMember(id=new_id("e"), display_name=name, tier="ephemeral", presence="present",
                   scene=state.scene, profile=(f"First seen{where}: {line}")[:PROFILE_CHARS])
    state.cast[m.id] = m
    return m


def arrive(state: WorldState, member_id: str) -> bool:
    """A member speaks or acts in the scene: they are present. A disposable ephemeral who
    comes back is active again. Returns whether anything changed."""
    m = state.cast.get(member_id)
    if m is None or m.status == "archived":
        return False
    changed = m.presence != "present" or m.status == "disposable"
    m.presence, m.quiet = "present", 0
    if m.status == "disposable":
        m.status = "active"
        m.scene = state.scene
    return changed


# Presence fades for minor characters who stop taking part (Whimsy #125). Only an extracted
# "left" or a new scene used to end it, and the extraction rarely says a background extra
# left, so they stayed "present" for the whole scene: on companion's Haldon campaign the House
# Elves were present for 82 turns, each of which their member notes then had to read.
# Side and core characters are left alone.
FADE_TIERS = ("associate", "ephemeral")
QUIET_NEARBY = 3          # turns without speaking or being named: present -> nearby
QUIET_ABSENT = 6          # ... -> absent (an ephemeral stays in the cast; speaking brings them back)
ROOM_LIMIT = 5            # others in the scene; past it, the least involved step back (Whimsy #131)


def others_here(state: WorldState) -> List[str]:
    return [mid for mid in state.present() if state.cast[mid].role != "player"]


def quiet_turns(others: int) -> int:
    """Turns of silence before a minor character steps back: fewer in a fuller room."""
    return QUIET_NEARBY if others <= 2 else 2 if others < ROOM_LIMIT else 1


def join_gap(others: int) -> Optional[int]:
    """Turns between newcomers the player didn't bring in; None = nobody."""
    return 2 if others <= 2 else 5 if others < ROOM_LIMIT else None


def arrivals_open(state: WorldState) -> bool:
    """Whether someone the player didn't bring in may join now. A nearly empty scene can take
    someone at once; a room of three or more counts from the start of the scene too."""
    gap = join_gap(len(others_here(state)))
    if gap is None:
        return False
    since = state.last_arrival if gap == 2 else max(state.last_arrival, 0)
    return state.scene_turn - since >= gap


TURNED_AWAY_TURNS = 3       # turns after the room refused someone that a turn showing them brings them in (#166)


def turned_away(state: WorldState, member_id: str) -> bool:
    """Whether the room rule refused this member in the last TURNED_AWAY_TURNS turns of this scene."""
    t = state.turned_away.get(member_id)
    return t is not None and state.scene_turn - t <= TURNED_AWAY_TURNS


def note_turn(state: WorldState, arrived: Iterable[str]) -> None:
    """A turn was played in this scene; `arrived`: who joined in it."""
    state.scene_turn += 1
    if list(arrived):
        state.last_arrival = state.scene_turn


def fade_quiet(state: WorldState, active: Iterable[str]) -> List[tuple]:
    """One turn passed: associates and ephemerals in the scene who didn't speak and weren't
    named in it grow quieter, and step back to nearby, then absent, sooner in a fuller room.
    Side characters only keep count, for `thin_room`. Returns [(member id, new presence)] for
    those whose presence changed."""
    active, out = set(active), []
    limit = quiet_turns(len(others_here(state)))
    for m in state.cast.values():
        if m.role == "player" or m.status != "active" or m.presence not in ("present", "nearby"):
            continue
        if m.id in active:
            m.quiet = 0
            continue
        m.quiet += 1
        if m.tier not in FADE_TIERS or m.pinned:
            continue
        new = ("absent" if m.quiet >= limit * 2 else
               "nearby" if m.quiet >= limit else m.presence)
        if new != m.presence:
            m.presence = new
            out.append((m.id, new))
    return out


def thin_room(state: WorldState, active: Iterable[str]) -> List[str]:
    """Past ROOM_LIMIT, the side characters least involved step back to nearby until it fits.
    Whoever took part this turn, the core AI and anyone pinned stay. Returns who stepped back."""
    active, out = set(active), []
    while len(others_here(state)) > ROOM_LIMIT:
        pool = [m for m in state.cast.values()
                if m.tier == "side" and m.role != "primary_ai" and m.status == "active"
                and m.presence == "present" and not m.pinned and m.id not in active]
        if not pool:
            break
        m = max(pool, key=lambda x: x.quiet)
        m.presence = "nearby"
        out.append(m.id)
    return out


def named_in(state: WorldState, member_id: str, text: str) -> bool:
    """Whether the text names this member: anything `mentioned` knows, or their surname or
    "nickname" ("Flitwick" for Filius Flitwick, which name_index doesn't key on)."""
    if member_id in mentioned(state, text):
        return True
    low = (text or "").lower()
    return any(k and re.search(rf"(?<!\w){re.escape(k)}(?!\w)", low) for k in _last_names(state, member_id))


def _last_names(state: WorldState, member_id: str) -> set:
    """A member's surname and "nicknames", lower case."""
    m = state.cast.get(member_id)
    keys = set()
    for name in ([m.display_name, *m.aliases] if m is not None else []):
        keys.update(x.strip().lower() for x in re.findall(r'"([^"]+)"', name))
        words = re.findall(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", name.lower())
        if words and len(words[-1]) > 2 and words[-1] not in TITLES | EPITHETS:
            keys.add(words[-1])
    return keys


# Words that show someone going (#80). The extraction marked people as gone who were still walking
# beside the player, so a departure needs a line that names them and says this.
_LEAVING = re.compile(
    r"(?<!\w)(?:"
    r"leav(?:e|es|ing)|left(?!\s+(?:hand|arm|eye|side|foot|leg|shoulder|ear|wing|corner|flank|of)\b)"
    r"|depart\w*|exit(?:s|ed|ing)?|vanish\w*|disappear\w*|(?:is|are|was|were) gone"
    r"|(?:walk|stride|strode|stalk|storm|hurr(?:y|ies|ied)|slip|step|march|head|stomp|sweep|swept|rush"
    r"|wander|stroll|dash|bustl|limp)\w*\s+(?:off|away|out)(?!\w)"
    r"|excus(?:e|es|ed|ing) (?:him|her|them)sel(?:f|ves)"
    r"|out of (?:sight|view|earshot)|bids? .{0,30}farewell"
    r"|doors? (?:close|closes|closed|shut|shuts) behind (?:him|her|them)"
    r")(?!\w)", re.I)


def shows_leaving(state: WorldState, member_id: str, text: str) -> bool:
    """Whether a line of the text names this member (a speaker's own lines do) and shows someone
    going: "Ron heads off to class", "She turns and leaves the hall"."""
    return any(_LEAVING.search(line) and named_in(state, member_id, line)
               for line in (text or "").splitlines())


_FIRST_SEEN = re.compile(r'^First seen \(met at (.+?)\):')


def _place_key(place: str) -> str:
    return re.sub(r"^(?:the|a|an)\s+", "", " ".join((place or "").lower().split()))


def current_profile(member: CastMember, location: str) -> str:
    """The profile as the current scene may read it (Whimsy #128). "First seen (met at X): …"
    describes another place once the story has left X, and the narrator took it for the scene:
    with the party at dinner in the Great Hall, "met at Gryffindor Common Room Entrance" had
    them glancing at a common room entrance there. Elsewhere it is left out."""
    seen = _FIRST_SEEN.match(member.profile or "")
    if not seen or not location:
        return member.profile
    was, now = _place_key(seen.group(1)), _place_key(location)
    return member.profile if was.startswith(now) or now.startswith(was) else ""


def met_player(state: WorldState, member_id: str, event_id: str = "", player_member_id: str = "") -> None:
    """`member_id` has met a player character: `player_member_id`, or the first one (#6)."""
    player = state.player_member(player_member_id) if player_member_id else state.player()
    if player is None or member_id == player.id or member_id not in state.cast:
        return
    e = state.edge(member_id, player.id)
    if e is None:
        e = RelationshipEdge(source=member_id, target=player.id)
        state.edges.append(e)
    e.has_met = True
    if event_id and event_id not in e.event_ids:
        e.event_ids = (e.event_ids + [event_id])[-12:]


# --------------------------------------------------------------------------
# The core AI (#32, ported from Whimsy's decision C1, its phase 9a)
# --------------------------------------------------------------------------
def core_ai(state: WorldState) -> Optional[CastMember]:
    """The side character the GM made core AI for this scene, if any. Only ever one."""
    return next((m for m in state.cast.values() if m.role == "primary_ai" and m.tier == "core"), None)


def end_core(state: WorldState, why: str, event_id: str = "") -> Optional[str]:
    """The core AI goes back to being a side character. Returns their id, or None."""
    m = core_ai(state)
    if m is None:
        return None
    m.tier, m.role = "side", "npc"
    m.history.append(TierChange(action="demote", from_tier="core", to_tier="side", reason=why[:200],
                                event_id=event_id))
    return m.id


def change_scene(state: WorldState, location: Optional[str], date: Optional[str],
                 present: Optional[Iterable[str]], said: str = "", by_hand: bool = False) -> List[str]:
    """A new scene: place and/or date (`said`, `by_hand`: calendar.tell), and who is in it (None = nobody but the player).
    Ephemerals of the old scene become disposable unless pinned. Returns their ids.
    The core AI was for the scene that ended: they go back to side."""
    if location is not None:
        state.location = " ".join(location.split())[:120]
    if date is not None:
        calendar.tell(state, date, said, by_hand)
    state.scene += 1
    state.scene_turn, state.last_arrival, state.turned_away = 0, -99, {}
    keep = set(present or [])
    unknown = [x for x in keep if x not in state.cast]
    if unknown:
        raise CastError(f"not in the cast: {', '.join(unknown)}")
    end_core(state, "the scene ended")
    disposed = []
    for m in state.cast.values():
        if m.role == "player":
            m.presence = "present" if m.status == "active" else "absent"   # one who left stays away (#6)
            continue
        m.quiet = 0
        if m.id in keep and m.status != "archived":
            m.presence = "present"
            if m.status == "disposable":
                m.status = "active"
            m.scene = state.scene if m.tier == "ephemeral" else m.scene
            continue
        m.presence = "absent"
        if m.tier == "ephemeral" and m.status == "active" and not m.pinned:
            m.status = "disposable"
            disposed.append(m.id)
    return disposed


ACTIONS = ("promote", "demote", "archive", "restore", "pin", "unpin", "presence", "link",
           "notes", "profile", "rename", "dismiss", "merge", "hold", "release", "relation")
RELATION_CHARS = 300
_PRESENCE_RANK = {"absent": 0, "nearby": 1, "present": 2}


def merge(state: WorldState, member_id: str, into: str, *, event_id: str = "") -> TierChange:
    """Two cast entries that are one person (the narrator shortened a name, or a tag became
    someone new): `member_id` goes into `into` and is removed. `into` keeps its id, name and
    template; it gains the other's name as an alias, the higher tier, the closer presence, its
    relationships, knowledge and memories. Old events still name the merged id, so
    `state.merged` points it at the one it became."""
    m, into_m = state.cast.get(member_id), state.cast.get(into)
    if m is None or into_m is None:
        raise CastError("that character isn't in this campaign")
    if m.id == into_m.id:
        raise CastError("pick someone else to merge into")
    if "player" in (m.role, into_m.role):
        raise CastError("the player's character can't be merged")
    step = TierChange(action="merge", from_tier=into_m.tier, to_tier=into_m.tier,
                      reason=f"{m.display_name} merged in", event_id=event_id)
    names = [m.display_name, *m.aliases]
    into_m.aliases = list(dict.fromkeys(
        a for a in into_m.aliases + names if a and a.lower() != into_m.display_name.lower()))[-12:]
    if RANK.get(m.tier, 0) > RANK.get(into_m.tier, 0):
        into_m.tier = step.to_tier = m.tier
    into_m.template_id = into_m.template_id or m.template_id
    into_m.profile = into_m.profile or m.profile
    into_m.notes = "\n".join(x for x in (into_m.notes, m.notes) if x)[:1000]
    if _PRESENCE_RANK.get(m.presence, 0) > _PRESENCE_RANK.get(into_m.presence, 0) and m.status == "active":
        into_m.presence = m.presence
    if into_m.status != "active" and m.status == "active":
        into_m.status = "active"
    into_m.pinned = (into_m.pinned or m.pinned) and into_m.tier == "ephemeral"
    into_m.history = (into_m.history + m.history + [step])[-40:]

    edges: List[RelationshipEdge] = []
    for e in state.edges:
        e.source = into if e.source == member_id else e.source
        e.target = into if e.target == member_id else e.target
        if e.source == e.target:
            continue
        same = next((x for x in edges if x.source == e.source and x.target == e.target), None)
        if same is None:
            edges.append(e)
            continue
        same.has_met = same.has_met or e.has_met
        same.relation = same.relation or e.relation
        same.note = same.note or e.note
        same.event_ids = list(dict.fromkeys(same.event_ids + e.event_ids))[-12:]
        if same.score is None:
            same.score = e.score
    state.edges = edges

    seen = set()
    knowledge = []
    for k in state.knowledge:
        if k.character_id == member_id:
            k.character_id = into
        key = (k.character_id, k.fact_id)
        if key in seen:
            prev = next(x for x in knowledge if (x.character_id, x.fact_id) == key)
            prev.revealed_to_player = prev.revealed_to_player or k.revealed_to_player
            prev.revealed_to = list(dict.fromkeys(prev.revealed_to + k.revealed_to))
            continue
        seen.add(key)
        knowledge.append(k)
    state.knowledge = knowledge

    if member_id in state.memories:
        notes = state.memories.pop(member_id)
        have = {n.text for n in state.memories.get(into, [])}
        state.memories[into] = state.memories.get(into, []) + [n for n in notes if n.text not in have]
    state.suggestions = [sg for sg in state.suggestions if sg.member_id != member_id]
    state.declined.pop(member_id, None)
    state.merged = {k: (into if v == member_id else v) for k, v in state.merged.items()}
    state.merged[member_id] = into
    del state.cast[member_id]
    return step


def change(state: WorldState, member_id: str, action: str, *, tier: str = "", presence: str = "",
           template_id: str = "", text: str = "", reason: str = "", event_id: str = "",
           toward: str = "") -> TierChange:
    """One change the player asked for. Raises CastError when it isn't allowed. The member's
    id never changes; promotion, demotion, linking and archiving go into its history."""
    m = state.cast.get(member_id)
    if m is None:
        raise CastError("that character isn't in this campaign")
    if action not in ACTIONS:
        raise CastError(f"unknown change {action!r}")
    if action == "dismiss":
        if not any(sg.member_id == member_id for sg in state.suggestions):
            raise CastError(f"nothing is suggested for {m.display_name}")
        said_no = state.declined.setdefault(member_id, [])
        for sg in state.suggestions:
            if sg.member_id == member_id and sg.to_tier not in said_no:
                said_no.append(sg.to_tier)          # not suggested again (state.suggest, Whimsy #112)
        state.suggestions = [sg for sg in state.suggestions if sg.member_id != member_id]
        return TierChange(action=action, from_tier=m.tier, to_tier=m.tier, event_id=event_id)
    if action in ("hold", "release"):
        if m.role == "player":
            raise CastError("the player's character is the player's to voice")
        if action == "hold":
            if m.status == "archived":
                raise CastError("restore them first")
            if m.role == "primary_ai":
                raise CastError(f"{m.display_name} is the core AI: send them back to side first")
            if m.held:
                raise CastError(f"{m.display_name} is already held by the GM")
        elif not m.held:
            raise CastError(f"{m.display_name} isn't held by the GM")
        m.held = action == "hold"
        return TierChange(action=action, from_tier=m.tier, to_tier=m.tier, reason=reason[:200], event_id=event_id)
    if m.role == "player" and action not in ("notes",):
        raise CastError("the player's character stays in the core")
    is_core = m.role == "primary_ai" and m.tier == "core"
    if is_core and action in ("promote", "pin", "unpin", "restore"):
        raise CastError(f"{m.display_name} is the core AI for this scene")
    step = TierChange(action=action, from_tier=m.tier, to_tier=m.tier, reason=reason[:200],
                      event_id=event_id)
    if action == "promote" and tier == "core":
        if m.tier != "side":
            raise CastError("only a side character can be the core AI: promote them to side first")
        if m.status != "active" or m.presence != "present":
            raise CastError(f"{m.display_name} has to be in the scene to be its core AI")
        if not (template_id or m.template_id):
            raise CastError("the core AI needs a template: link one or make one")
        if m.held:
            raise CastError(f"{m.display_name} is held by the GM: release them first")
        if template_id:
            m.template_id = template_id
        end_core(state, f"{m.display_name} became the core AI", event_id)
        m.tier, m.role = "core", "primary_ai"
        step.to_tier = "core"
        step.reason = step.reason or "core AI for this scene"
    elif action == "demote" and is_core:
        if tier not in ("", "side"):
            raise CastError("the core AI goes back to side")
        m.tier, m.role = "side", "npc"
        step.to_tier = "side"
    elif action in ("promote", "demote"):
        if tier not in RANK:
            raise CastError("promote or demote to side, associate or ephemeral")
        if m.status == "archived":
            raise CastError("restore them first")
        up = RANK[tier] > RANK[m.tier]
        if action == "promote" and not up:
            raise CastError(f"{m.display_name} is already {m.tier}")
        if action == "demote" and (up or tier == m.tier or tier == "ephemeral"):
            raise CastError("a demotion goes from side to associate")
        if tier == "side" and not (template_id or m.template_id):
            raise CastError("a side character needs a template: link one or make one")
        if template_id:
            m.template_id = template_id
        m.tier = tier
        if m.status == "disposable":
            m.status = "active"
        m.pinned = False
        step.to_tier = tier
    elif action == "archive":
        m.status, m.presence = "archived", "absent"
        if is_core:
            m.tier, m.role = "side", "npc"            # leaves the scene: the core goes too
            step.to_tier = "side"
    elif action == "restore":
        if m.status != "archived":
            raise CastError(f"{m.display_name} isn't archived")
        m.status = "active"
    elif action in ("pin", "unpin"):
        if m.tier != "ephemeral":
            raise CastError("only someone made up for a scene needs pinning")
        m.pinned = action == "pin"
        if m.pinned and m.status == "disposable":
            m.status = "active"
        elif not m.pinned and m.scene < state.scene and m.status == "active" and m.presence != "present":
            m.status = "disposable"
    elif action == "presence":
        if presence not in ("present", "nearby", "absent"):
            raise CastError("presence is present, nearby or absent")
        if m.status == "archived" and presence != "absent":
            raise CastError("restore them first")
        m.presence, m.quiet = presence, 0
        if presence != "absent" and m.status == "disposable":
            m.status = "active"
        if is_core and presence != "present":
            m.tier, m.role = "side", "npc"            # the core AI is for this scene only
            step.to_tier = "side"
            step.action, step.reason = "demote", f"left the scene ({presence})"
            m.history.append(step)
    elif action == "link":
        if not template_id:
            raise CastError("which template?")
        m.template_id = template_id
    elif action == "notes":
        m.notes = (text or "").strip()[:1000]
    elif action == "relation":
        # How they stand with the player, set by the player and kept until they change it; a turn's
        # feeling never replaces it, and the memory job only suggests (Whimsy #147, #151). Empty
        # hands it back to the memory job.
        # Toward `toward`, a player character's member id, or the first one (#6).
        player = state.player_member(toward) if toward else state.player()   # (the player's own entry was refused above)
        if player is None:
            raise CastError("that player character isn't in this campaign" if toward
                            else "this campaign has no player character to stand with")
        e = state.edge(m.id, player.id)
        if e is None:
            e = RelationshipEdge(source=m.id, target=player.id)
            state.edges.append(e)
        e.relation = " ".join((text or "").split())[:RELATION_CHARS]
        e.relation_by = "player" if e.relation else ""
        e.relation_suggested = ""
        if e.relation:
            e.has_met = True
    elif action == "profile":
        m.profile = " ".join((text or "").split())[:PROFILE_CHARS]
    elif action == "rename":
        name = _clean_name(text)
        if len(name) < 2:
            raise CastError("a name needs at least two letters")
        other = match(state, name)
        if other and other != m.id:
            raise CastError(f"{name} is already someone else in this campaign")
        if m.display_name not in m.aliases:
            m.aliases = (m.aliases + [m.display_name])[-12:]
        m.display_name = name
    if action in ("promote", "demote", "archive", "restore", "link", "rename"):
        m.history.append(step)
    if action in ("promote", "demote", "archive"):
        # The suggestion is answered either way.
        state.suggestions = [sg for sg in state.suggestions if sg.member_id != member_id]
    return step
