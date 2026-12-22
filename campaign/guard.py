"""The guard: narration must not decide for the player character. Ported from Whimsy's
services/prompt_builder.py (guard_candidates … remove_sentences) and main.py
(_guard_sentences, _guard_segments).

Only candidate sentences are judged: ones naming the player (or "you") outside dialogue, or
opening with the player's pronoun right after one that did, and where the player could be acting:
not only looked at or acted on, and not retelling what the player wrote for the turn (Whimsy #130).
One model call answers YES/NO for each, told the player's action so retelling it is a NO (Whimsy
#127); the code removes the YES sentences whole. Any failure, or nothing left, keeps the text.
Measured in Whimsy on 26 replies: 9 sentences wrote the player, 7 removed, 0 wrong removals.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from campaign.models import PlayerCharacter
from campaign.ports import Model

NARRATOR = "the narrator"
NARRATOR_PRONOUNS = "it/its"

_SUBJECT = {"she/her": "she", "he/him": "he", "they/them": "they", "it/its": "it"}


def _subject(pronouns: str) -> str:
    p = " ".join((pronouns or "").lower().split())
    return _SUBJECT.get(p) or (p.split("/")[0].strip() if "/" in p else "")


def _mention(persona: PlayerCharacter) -> str:
    """{{user}} by first name, or as "you"."""
    first = [w for w in (persona.name or "").split() if len(w) > 1][:1]
    return r"\b(" + "|".join([re.escape(w) for w in first] + ["you", "your", "yours", "yourself"]) + r")\b"


def _prose(sentence: str, inside: bool) -> tuple[str, bool]:
    """The parts of a sentence outside quotation marks, given whether a quote was already
    open when it began (a line often runs over several sentences); and whether one is
    still open at its end."""
    out = []
    for ch in sentence:
        if ch == '"':
            inside = not inside
        elif ch == "\u201c":
            inside = True
        elif ch == "\u201d":
            inside = False
        elif not inside:
            out.append(ch)
            continue
        out.append(" ")
    return "".join(out), inside


# Words before the player's name that make them what someone else acts on or looks at. "by",
# "under" and "beneath" are left out: "under Eli's touch" is Eli doing something (Whimsy #130).
_GUARD_OBJECT_WORDS = {"about", "across", "after", "against", "along", "around", "at", "behind",
                       "beside", "between", "beyond", "for", "from", "in", "inside", "into", "near",
                       "of", "on", "onto", "over", "past", "through", "to", "toward", "towards",
                       "upon", "with"}
_GUARD_CLAUSE_WORDS = {"although", "and", "as", "because", "before", "but", "if", "once", "or",
                       "since", "so", "that", "then", "though", "until", "when", "where", "while", "yet"}
_GUARD_AGENT_WORDS = {"by", "under", "beneath"}
_GUARD_FILLER = {"a", "an", "and", "are", "as", "at", "back", "down", "for", "from", "had", "has",
                 "have", "he", "her", "him", "his", "in", "into", "is", "it", "its", "my", "of", "on",
                 "out", "over", "she", "that", "the", "their", "them", "then", "they", "this", "to",
                 "up", "was", "were", "with", "you", "your"}


def _guard_stem(word: str) -> str:
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            word = word[:-len(ending)]
            break
    return word[:4]


def _guard_stems(text: str) -> set:
    return {_guard_stem(w) for w in re.findall(r"[a-z]+", (text or "").lower())
            if len(w) > 2 and w not in _GUARD_FILLER}


def _retells(after_name: str, action_stems: set) -> bool:
    """The clause after the player's name mostly repeats what the player wrote, and adds no action
    of its own ("shakes his head and storms out" adds one)."""
    clause = re.split(r"[,;:.!?\u2014\u2013]", after_name.removeprefix("'s")
                      .removeprefix("\u2019s"), maxsplit=1)[0]
    words = _guard_stems(clause)
    shared = words & action_stems
    parts = [_guard_stems(x) for x in re.split(r"\b(?:and|but|then|before|while)\b", clause)]
    return (len(shared) >= 2 and len(shared) * 2 > len(words)
            and all(part & action_stems for part in parts if part))


def _user_acts(prose: str, named: re.Pattern, action_stems: set) -> bool:
    """Whether a mention of the player could be them doing something the player didn't write. Not
    "then back to Brian", "Ron meets Brian's gaze" or "in Brian's admission": on real turns those
    were what the judge wrongly removed (Whimsy #130). A verb right before a bare name stays in
    ("watches Eli nod"), and the judge decides."""
    for m in named.finditer(prose):
        before = prose[:m.start()].rstrip()
        starts_clause = not before or before[-1] in ",;:\u2014\u2013-(*_"
        prev = ""
        if not starts_clause:
            words = re.findall(r"[a-z'\u2019]+", before.lower())
            prev = words[-1] if words else ""
        after = prose[m.end():]
        possessive = m.group(1).lower() in ("your", "yours") or re.match(r"['\u2019]s\b", after)
        if prev in _GUARD_OBJECT_WORDS:
            continue
        if possessive and not starts_clause and prev not in _GUARD_CLAUSE_WORDS | _GUARD_AGENT_WORDS:
            continue
        if action_stems and _retells(after, action_stems):
            continue
        return True
    return False


# Words that put someone else in a sentence, so the player's pronoun after it may be theirs ("A guard yawns.
# He turns."). A sentence with none of these, no name and no other pronoun is quiet (#138).
_SOMEONE = frozenset("""
    guard guards man men woman women boy boys girl girls child children kid kids someone somebody anyone anybody
    everyone everybody nobody stranger strangers figure figures person people crowd student students teacher
    teachers professor soldier soldiers knight knights servant servants maid priest monk old young voice voices
    lady lord sir master mistress keeper captain sailor fisherman merchant innkeeper elder witch wizard
    bartender barkeep waiter waitress driver coachman headmaster headmistress shopkeeper newcomer guest
    guests host hostess mother father mum dad brother sister friend friends creature creatures
    beast beasts dragon wolf wolves horse horses dog dogs cat owl raven ghost spirit hat
    """.split())
# A person-like ending ("lantern-keeper", "ferryman", "blacksmith"): not quiet, to be safe.
_SOMEONE_ENDS = ("keeper", "man", "men", "smith", "maker", "monger", "herd", "wright")
# A quiet sentence opens with one of these, so a sentence opening with a name ("Marcus frowns.") isn't one.
_QUIET_OPENS = frozenset("""
    the a an this that these those its there here ahead behind above below outside inside overhead somewhere
    around beyond across beneath under through in on at for then now silence nothing everything all
    """.split())


def _quiet(prose: str) -> bool:
    """A sentence about no one, so the player can stay in view across it: it opens with a word like "The"
    or "Ahead" (`_QUIET_OPENS`, so not with a name), has no name after that, no person word (`_SOMEONE`,
    possessives too), and isn't only dialogue. A pronoun in it is no risk: another person
    the player's "he" could mean arrives by a name or a person word. "The stones themselves seem to
    watch." is quiet; "Marcus frowns.", "The guard's eyes narrow." and a bare quoted line are not. When
    unsure it isn't quiet: that only means a sentence goes unjudged, as before #138."""
    words = [re.sub(r"['\u2019]s?$", "", w) for w in re.findall(r"[A-Za-z'\u2019-]+", prose)]
    words = [w for w in words if w]
    if not words or words[0].lower() not in _QUIET_OPENS:
        return False
    for w in words:
        low = w.lower()
        if low in _SOMEONE or low.endswith(_SOMEONE_ENDS):
            return False
    return not any(w[0].isupper() for w in words[1:] if w != "I")


def names_someone(prose: str) -> bool:
    """Whether the prose has a person word in it ("a guard", "the ferryman")."""
    words = [re.sub(r"['\u2019]s?$", "", w).lower() for w in re.findall(r"[A-Za-z'\u2019-]+", prose)]
    return any(w in _SOMEONE or w.removesuffix("s") in _SOMEONE or w.removesuffix("s").endswith(_SOMEONE_ENDS)
               for w in words)


def guard_candidates(reply: str, persona: PlayerCharacter,
                     writer_pronouns: str = NARRATOR_PRONOUNS, action: str = "",
                     carry: bool = True) -> List[int]:
    """The sentences (1-based, in split_sentences order) that could be writing the player:
    they name the player or say "you" outside dialogue, or open with the player's own
    pronoun right after one that did ("Eli nods. He steps inside."), the pronoun also after an
    opening phrase ("As the carriage stops, he can feel …", #134). The player stays in view across one
    quiet sentence (`_quiet`) and into the first sentence of the next paragraph (#138: "Rowan moves
    forward. The stones seem to watch. He reaches the staff table."). Dialogue and sentences
    about anyone else are never candidates, so the model can't take them out by mistake (in
    Whimsy it did: a whispered line to the player, a guard's lines read as "he" = the player).
    A sentence where they are only acted on, or that retells `action` (what the player wrote for
    the turn), isn't one either (`_user_acts`, Whimsy #130). `carry=False` is the rule before #138 (only
    straight after a sentence about the player): the chat guard's Fortuna threshold was measured on it."""
    c = getattr(persona, "control", None)
    if c is not None and c.actions and c.dialogue and c.thoughts:
        return []                                   # the player lets the AI write all of it
    named = re.compile(_mention(persona), re.I)
    mine = _subject(getattr(persona, "pronouns", ""))
    if mine == (_subject(writer_pronouns) or "she"):
        mine = ""                                   # the writer's own pronoun: can't tell them apart
    # An opening phrase before the pronoun (#134): its comma ends it, so a quote or a list can't.
    opens = (re.compile(rf"^[*_\s]*(?:[^,\"\u201c\u201d]{{2,80}},\s*)?{re.escape(mine)}\b", re.I)
             if mine else None)
    out, n = [], 0
    action_stems = _guard_stems(action)
    # live: the player is the last one in view. It lasts across at most one quiet sentence and one
    # paragraph break; after a break, only that paragraph's first sentence can carry it.
    live, hopped, crossed = False, False, False
    for para in split_sentences(reply):
        inside, live = False, crossed               # without carry, a paragraph starts with no one in view
        for sent in para:
            n += 1
            prose, inside = _prose(sent, inside)
            mentions = bool(named.search(prose))
            # "He glances back at Brian": with the player named as someone else's object, "he" is
            # that someone else.
            carried = bool(not mentions and live and opens and opens.search(prose))
            if carried or (mentions and _user_acts(prose, named, action_stems)):
                out.append(n)
            if mentions or carried:
                live, hopped = True, False
            elif carry and live and not hopped and not crossed and _quiet(prose):
                hopped = True                     # one quiet sentence keeps the player in view
            else:
                live = False
            crossed = False
        crossed = carry and live                  # the next paragraph's first sentence may carry it
    return out


def guard_gate(reply: str, persona: PlayerCharacter) -> bool:
    """Cheap first check: is there any sentence that could be writing {{user}}? Only
    then is the model asked."""
    return bool(guard_candidates(reply, persona))


# strip_dialogue's split, plus a break after an *action* or a quote that closes a sentence
# (`touch.* "You came"`), which chat-style replies are full of.
_END = "[*\"\u201d'\u2019]"
_GUARD_SENTENCE = re.compile(rf"(?:(?<=[.!?…])|(?<=[.!?…]{_END})|(?<=[.!?…]{_END}{_END}))"
                             r"\s+(?=[A-Z*\"\u201c])")


def split_sentences(text: str) -> List[List[str]]:
    """Paragraphs, each a list of sentences."""
    return [[x for x in _GUARD_SENTENCE.split(p.strip()) if x]
            for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]


GUARD_ACTION_CHARS = 1500


def guard_action_terms(action: str, user: str, further: bool = False) -> tuple[str, str, str]:
    """What the judge is told about the player's own message for this turn: (block before the
    passage, end of the YES rule, end of the NO rule). Without it, a sentence retelling what the
    player just wrote looked like the writer deciding for them and was removed (Whimsy #127: 6 of 6
    removals on real turns). No action (a narrated beat, a GM's turn): three empty strings, and the
    prompt is as it was. `further` adds that going further than the action is a YES (#138): off for a
    player who allows small actions, and for the chat guard's Fortuna criteria, measured without it."""
    said = " ".join((action or "").split())[:GUARD_ACTION_CHARS]
    if not said:
        return "", "", ""
    # #138: "retells" was read as covering where the action leads ("I walk forward" -> "reaches the staff
    # table"), so the judge is told that going further is the writer's, with an example of it.
    more = (f" (taking {user} further than that is a YES: if they wrote that they walk forward, reaching a "
            f"table or sitting down goes further)" if further else "")
    return (f"{user}'s player wrote this for the turn, so it is already decided:\n\n{said}\n\n",
            f", beyond what {user}'s player already wrote{more}",
            f", or it only retells what {user}'s player already wrote")


def build_guard_prompt(reply: str, persona: PlayerCharacter, candidates: List[int],
                       writer: str = NARRATOR, action: str = "") -> str:
    char, user = writer, persona.name or "User"
    pron = " ".join((getattr(persona, "pronouns", "") or "").split())
    sents = [x for p in split_sentences(reply) for x in p]
    lines = [f"[{n}] {x}" for n, x in enumerate(sents, 1)]
    who = f"{user}" + (f" (pronouns: {pron})" if pron else "") + ', sometimes called "you"'
    ask = ", ".join(str(n) for n in candidates)
    # PlayerCharacter.control: what the player lets the writer do for {user} is never a YES.
    c = getattr(persona, "control", None)
    acts, says, thinks = (c.actions, c.dialogue, c.thoughts) if c is not None else (False,) * 3
    block, beyond, retold = guard_action_terms(action, user, further=not acts)
    verbs = [v for off, v in ((not acts, "does"), (not says, "says"), (not thinks, "thinks, feels"))
             if off] + ["decides"]
    small = (", even something small like pausing, nodding, looking or stepping somewhere"
             if not acts else "")
    # #138: deciding what the player knows ("he recognizes the famous face") was kept: the YES list didn't
    # name it. Seeing and hearing what is there stay NO, or the judge takes any sentence they look in.
    knows = (f", or {user} recognises or realises something (who someone is, what something means)"
             if not thinks else "")
    sees = f", or {user} only sees, hears or notices what is around them" if not thinks else ""
    allowed = [w for on, w in ((acts, "small actions"), (says, "spoken lines"),
                               (thinks, "thoughts and feelings")) if on]
    also = (f" The player allows {user}'s {' and '.join(allowed)}, so those alone are NO."
            if allowed else "")
    return (
        f"In a roleplay, a human plays {who}, and the writer plays {char} and everyone "
        f"else. The writer must never decide for {user}. {block}Here is the writer's latest "
        f"passage, one sentence per line:\n\n" + "\n".join(lines) + "\n\n"
        f"Judge only sentences {ask}. For each, write one line: its number, then YES if "
        f"{user} {', '.join(verbs[:-1])} or {verbs[-1]} anything in it{small}{beyond}{knows}, or NO if "
        f"{user} is only watched, spoken to, touched, told or asked to do something, or "
        f"mentioned while {char} or someone else does the acting{sees}{retold}.{also} For example:\n"
        f"{candidates[0]} NO"
    )


def parse_guard(answer: str, candidates: List[int]) -> set:
    """The candidate sentences judged YES."""
    yes = set()
    for m in re.finditer(r"(\d+)\W{0,4}(yes|no)\b", answer or "", re.I):
        if m.group(2).lower() == "yes" and int(m.group(1)) in candidates:
            yes.add(int(m.group(1)))
    return yes


def remove_sentences(text: str, drop: set) -> str:
    """The text without the numbered sentences (1-based, in split_sentences order). An
    italic action split across sentences keeps its asterisks balanced. Nothing to drop
    returns the text untouched; dropping everything returns ""."""
    if not drop:
        return text
    paras, n = [], 0
    for para in split_sentences(text):
        kept: List[str] = []
        carry = ""                           # an opening * owed to the next kept sentence
        for sent in para:
            n += 1
            if n not in drop:
                kept.append(carry + sent)
                carry = ""
                continue
            if sent.count("*") % 2:          # it held one end of an *action*
                if sent.lstrip().startswith("*"):
                    carry = "*"
                elif kept:
                    kept[-1] += "*"
        if kept:
            if carry and kept[-1].count("*") % 2:
                kept[-1] += "*"
            paras.append(" ".join(kept))
    return "\n\n".join(paras)




async def guard_sentences(model: Model, text: str, persona: PlayerCharacter, writer: str = NARRATOR,
                          writer_pronouns: str = NARRATOR_PRONOUNS, action: str = "") -> set:
    """The sentences (1-based, split_sentences order) the guard judges as writing the player.
    No candidates, or any failure: none. `writer` is whose turn it is (the narrator, or the core
    AI, whose pronouns tell their "she" from the player's). `action` is what the player wrote for
    the turn: retelling it isn't writing them (Whimsy #127)."""
    candidates = guard_candidates(text, persona, writer_pronouns, action)
    if not candidates:
        return set()
    try:
        answer = await model.generate_answer(
            build_guard_prompt(text, persona, candidates, writer, action),
            {"max_length": 8 * len(candidates) + 8, "temperature": 0.0, "top_p": 1.0, "rep_pen": 1.0})
    except Exception:
        return set()
    return parse_guard(answer, candidates)


async def guard_segments(model: Model, segments: list, persona, writer: str = NARRATOR,
                         writer_pronouns: str = NARRATOR_PRONOUNS, action: str = "",
                         state=None, judge: bool = True,
                         actions: Optional[Dict[str, str]] = None) -> tuple[list, bool]:
    """The guard on a campaign turn: one judging call over every paragraph, then each
    paragraph loses its own marked sentences. A paragraph tagged as the player's character
    goes, unless the player lets the AI write both their words and their actions. Returns
    (segments, whether anything was taken out). `judge` False (the campaign's guard option off, Whimsy
    #58) skips the judging call; a paragraph tagged as the player still goes. The player character's
    own `guard` is the default for new chats only (#134): it also turned the campaign's guard off,
    with the campaign's switch still showing on.

    `persona` may be a list of every player character (#6, SEVERAL_PLAYERS_PLAN.md D-7): each one's tagged
    paragraphs go unless their own `control` allows them, and the judge runs once for each, with their own
    action from `actions` (member id -> text; `action` is the first one's when it isn't there)."""
    personas = list(persona) if isinstance(persona, (list, tuple)) else [persona]
    first = personas[0]
    by_id = {pc.id: pc for pc in personas}
    tidied = False
    kept = []
    for s in segments:
        mid = s["member_id"]
        pc = first if mid == "player" else by_id.get(mid) if len(personas) > 1 else None
        if pc is not None and not (pc.control.actions and pc.control.dialogue):
            tidied = True
            continue
        kept.append(s)
    if not kept or not judge:
        return kept, tidied
    texts = [" ".join(s["text"].split()) for s in kept]          # one paragraph each
    drop: set = set()
    for pc in personas:
        own = (actions or {}).get(pc.id, action if pc is first and not actions else "")
        drop |= await guard_sentences(model, "\n\n".join(texts), pc, writer, writer_pronouns, own)
    if not drop:
        return kept, tidied
    news, offset = [], 0
    for t in texts:
        flat = [x for p in split_sentences(t) for x in p]
        mine = {d - offset for d in drop if offset < d <= offset + len(flat)}
        offset += len(flat)
        news.append((remove_sentences(t, mine) if mine else t, [flat[i - 1] for i in sorted(mine) if 0 < i <= len(flat)]))
    # A name only a removed sentence gave moves to the next pronoun that needs it (narrator.keep_names,
    # Whimsy #147); a paragraph removed whole passes its names on to the next one kept. `state` is the
    # campaign's, for the cast's names.
    from campaign.narrator import keep_names
    turn_text, owed, out = "\n".join(n for n, _ in news), [], []
    for s, (new, gone) in zip(kept, news):
        owed += gone
        if not new:
            continue
        if owed and state is not None:
            new = keep_names(new, owed, state, turn_text)
            turn_text = "\n".join([turn_text, new])
        owed = []
        out.append({**s, "text": new})
    return (out or kept), True
