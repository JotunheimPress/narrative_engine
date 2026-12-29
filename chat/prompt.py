"""The chat prompt (WHIMSY_CHAT_PLAN.md S-3), and the card's writing defaults it starts from.

Behaviour and wording are companion's at 77cb735 (services/prompt_builder.py `build_messages` and what
it calls). The prompt reads a `Card`: a template seen as companion's CharacterCard, with the card fields
NE has no place for read from `Template.extra["card"]` (parity D-28) and, in a scenario chat, the
scenario's lore and people joined to the card's (companion's `with_scenario_lore`, `with_scenario_people`
and `with_people`). Building one never changes the template or the scenario.

The relationship, boundary and long-term notes arrive rendered, as in companion: the turn (S-4, S-6,
S-9) makes them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from muninn import context

from campaign import minors, narrator, ratings
from campaign.models import LoreEntry, PlayerCharacter, Scenario, Template
from campaign.player import about_user, control_note
from chat.models import Chat

# --- companion's built-in system prompts --------------------------------------------------------
# Scene/world roleplay (the historical default).
DEFAULT_ROLEPLAY = (
    "You are {{char}} in an immersive, ongoing roleplay with {{user}}. "
    "Stay fully in character as {{char}} at all times. Write ONLY {{char}}'s single next reply and "
    "then stop: one focused message that moves the scene forward by one concrete beat. "
    "Do not write multiple exchanges or continue the conversation on both sides, and never speak, "
    "act, narrate, or decide for {{user}}. Keep it reasonably concise and reactive to what {{user}} "
    "just said. Do NOT repeat actions, phrasing, or descriptions you have already used — advance "
    "the moment with something new each time. Never break character or mention being an AI."
)

# How replies are written, per chat (ChatOptions.style). "chat": one short beat from the character.
# "story": the next passage of a novel: them, the world and anyone else in the scene, in one reply.
STYLES = ("chat", "story")
STORY_MAX_TOKENS = 600     # a passage is two to four paragraphs; a beat fits in 220

DEFAULT_STORY = (
    "You are the author of an immersive, ongoing story shared with {{user}}, written like a "
    "novel. You write {{char}} and the world around them: what {{char}} says, does, notices "
    "and feels, the setting, and any other people in the scene. Write the next passage of the "
    "story: two to four paragraphs of vivid prose in the third person, weaving together "
    "action, sensory detail, {{char}}'s inner life and dialogue in quotation marks. "
    "{{user}} is the reader's own character: never write {{user}}'s words, actions, "
    "thoughts or feelings, and never decide for {{user}}. End the passage at a moment that "
    "leaves {{user}} something to respond to. Move the story forward with something new each "
    "time — do not repeat actions, phrasing or descriptions already used, and do not recap. "
    "Never break character or mention being an AI."
)

# A card's reply length (extensions.pantheon.writing.reply_length): a token cap and the words the
# prompt asks for. "" keeps the style's own length. Measured as words, not paragraphs (companion #8).
REPLY_LENGTHS = {
    "": None,
    "short": (110, "a few sentences (about 60 words)"),
    "paragraph": (200, "about 120 words"),
    "two": (340, "about 220 words"),
    "passage": (STORY_MAX_TOKENS, "about 400 words"),
}

# Relationship stage order (relationship._STAGE_ORDER), for a lore entry's `min_stage` gate.
STAGE_ORDER = ["Stranger", "Acquaintance", "Friend", "Close", "Romantic", "Intimate"]
SCAN_DEPTH = 4             # messages scanned for lore keys; NE's import keeps no book scan_depth

NARRATION_LABEL = "[Narrator] "

PEOPLE_MAX = 20
PEOPLE_NAME_CHARS = 60
PEOPLE_RELATION_CHARS = 100
PEOPLE_ABOUT_CHARS = 300
PEOPLE_ROSTER_CHARS = 900       # the always-on list of names and relations
_TITLES = {"captain", "mother", "father", "brother", "sister", "lord", "lady", "sir", "mr",
           "mrs", "miss", "ms", "dr", "doctor", "professor", "old", "saint", "st", "king",
           "queen", "prince", "princess", "uncle", "aunt", "madam", "master"}

_FOCUS_QUOTE_CHARS = 200
RETAKE_MAX = 2            # earlier takes quoted
RETAKE_CHARS = 280        # of each
DIRECTION_CHARS = 400      # of the player's note


# --- the card's kept fields --------------------------------------------------------------------
def card(template: Template) -> Dict[str, Any]:
    """A card's fields this engine has no place for, kept by the import (parity D-28)."""
    c = (template.extra or {}).get("card")
    return c if isinstance(c, dict) else {}


def _settings(template: Template) -> dict:
    """Whimsy's settings on the template's card (extensions.whimsy, or the older key)."""
    from campaign.convert import card_settings
    return card_settings(card(template).get("extensions"))


def card_writing(template: Template) -> dict:
    """The card's writing defaults, cleaned: {reply_length, start_style}."""
    w = _settings(template).get("writing")
    w = w if isinstance(w, dict) else {}
    length, start = w.get("reply_length", ""), w.get("start_style", "chat")
    return {"reply_length": length if length in REPLY_LENGTHS else "",
            "start_style": start if start in STYLES else "chat"}


def greetings(template: Template) -> list:
    alt = card(template).get("alternate_greetings")
    return [template.first_line] + [g for g in (alt if isinstance(alt, list) else []) if isinstance(g, str)]


def substitute_macros(text: str, char_name: str, user_name: str) -> str:
    if not text:
        return ""
    text = re.sub(r"\{\{char\}\}", lambda _: char_name, text, flags=re.IGNORECASE)
    return re.sub(r"\{\{user\}\}", lambda _: user_name, text, flags=re.IGNORECASE)


def _text(v: Any) -> str:
    return v if isinstance(v, str) else ""


# --- people (companion #28) --------------------------------------------------------------------
def lore_keys(name: str, person: bool = True) -> list:
    """Trigger keys for a named entry: the name, and for a person the first and last name ("Harry",
    "Potter"; only "Rusk" for Captain Rusk; a place keeps its whole name). A numbered name gets none."""
    name = re.sub(r"^(the|a|an)\s+", "", (name or "").strip(), flags=re.I)
    if not name or re.search(r"\d\s*$", name):
        return []
    keys = [name]
    words = name.split()
    if person and len(words) >= 2:
        titled = words[0].lower().strip(".") in _TITLES
        for short in ([words[-1]] if titled else [words[0], words[-1]]):
            if len(short) >= 3 and short.lower().strip(".") not in _TITLES and short not in keys:
                keys.append(short)
    return keys


def clean_people(items: Iterable[Any], limit: int = PEOPLE_MAX) -> list:
    """People rows, cleaned: [{name, relation, about}], named, at most `limit`. Takes dicts or Persons."""
    out = []
    for p in items or []:
        if hasattr(p, "model_dump"):
            p = p.model_dump()
        if not isinstance(p, dict):
            continue
        name = " ".join(str(p.get("name") or "").split())[:PEOPLE_NAME_CHARS]
        if not name:
            continue
        out.append({"name": name,
                    "relation": " ".join(str(p.get("relation") or "").split())[:PEOPLE_RELATION_CHARS],
                    "about": " ".join(str(p.get("about") or "").split())[:PEOPLE_ABOUT_CHARS]})
    return out[:limit]


def join_people(card_people: Iterable[Any], scenario_people: Iterable[Any]) -> list:
    """A scenario's people first, then the card's; on a name both have, the scenario's wins. Up to
    twice PEOPLE_MAX (companion's with_scenario_people)."""
    extra = clean_people(scenario_people)
    own = clean_people(card_people)
    if not extra:
        return own
    names = {p["name"].lower() for p in extra}
    return (extra + [p for p in own if p["name"].lower() not in names])[:PEOPLE_MAX * 2]


def people_lore(people: List[dict]) -> List[LoreEntry]:
    """One entry per person with something written about them, keyed by their name (companion's
    with_people), so the details come in when they're mentioned."""
    return [LoreEntry(keys=lore_keys(p["name"]), name=p["name"],
                      content=p["name"] + (f" ({p['relation']})" if p["relation"] else "") + f": {p['about']}")
            for p in people if p["about"]]


# --- the card as the prompt reads it -----------------------------------------------------------
@dataclass
class Card:
    """A template as companion's CharacterCard, for one chat."""
    name: str
    pronouns: str = ""
    description: str = ""
    personality: str = ""
    scenario: str = ""                  # the card's opening premise
    system_prompt: str = ""
    post_history_instructions: str = ""
    mes_example: str = ""
    lore: List[LoreEntry] = field(default_factory=list)
    people: List[dict] = field(default_factory=list)
    writing: dict = field(default_factory=lambda: {"reply_length": "", "start_style": "chat"})
    scan_depth: int = SCAN_DEPTH
    minor: bool = False                 # under 18, or looks it (campaign/minors.py)
    rating: str = ""                    # the strictest of the card's and its scenario's (campaign/ratings.py)


def card_view(template: Template, scenario: Optional[Scenario] = None) -> Card:
    """The card for a chat's prompt. A scenario chat passes its scenario: its lore is scanned beside the
    card's and its people join the card's. A card imported before parity D-28 has no `extra["card"]`
    and reads with companion's defaults (plan, likely failure 3)."""
    minor, template = minors.template(template), minors.clean(template)
    c = card(template)
    people = join_people(template.people, scenario.people if scenario else [])
    lore = list(template.lore) + [e for e in (scenario.lore if scenario else []) if e.content.strip()]
    return Card(name=template.name or "Companion", pronouns=template.pronouns,
                description=template.description, personality=template.personality,
                scenario=_text(c.get("scenario")), system_prompt=_text(c.get("system_prompt")),
                post_history_instructions=_text(c.get("post_history_instructions")),
                mes_example=template.example_dialogue, lore=lore + people_lore(people), people=people,
                writing=card_writing(template), minor=minor,
                rating=ratings.strictest(ratings.of(template), scenario.content_rating if scenario else ""))


def minors_rule(c: Card, player: PlayerCharacter) -> str:
    """The rule for whoever here is under 18, or looks it: the character, the player's own, and the people on
    the card (campaign/minors.py). It goes last in every prompt."""
    return minors.rule(([c.name] if c.minor else []) + ([player.name or "User"] if minors.player(player) else [])
                       + [p["name"] for p in c.people if minors.text(p["about"])])


def last_rules(c: Card, player: PlayerCharacter) -> List[str]:
    """What every prompt ends on: the content rating, then the rule for minors, those there are."""
    young = minors_rule(c, player)
    return [f"[{r}]" for r in (ratings.rule(c.rating, bool(young)), young) if r]


# --- lore ----------------------------------------------------------------------------------------
def _min_stage(e: LoreEntry) -> str:
    s = (e.extensions or {}).get("min_stage")
    return s if isinstance(s, str) else ""


def triggered_lore(entries: Iterable[LoreEntry], recent_text: str,
                   stage_rank: int = 99) -> tuple:
    """(before, after): the entries the recent text triggers, as (insertion_order, content), each list
    sorted by order. An entry with `min_stage` waits until the relationship reaches that stage; case
    sensitivity is per entry."""
    lower = recent_text.lower()
    before: list = []
    after: list = []
    for e in entries:
        if not e.enabled or not e.content:
            continue
        stage = _min_stage(e)
        if stage:
            req = STAGE_ORDER.index(stage) if stage in STAGE_ORDER else 0
            if req > stage_rank:
                continue
        triggered = e.constant
        if not triggered:
            hay = recent_text if e.case_sensitive else lower
            keys = e.keys if e.case_sensitive else [k.lower() for k in e.keys]
            triggered = any(k and k in hay for k in keys)
            if triggered and e.selective and e.secondary_keys:
                sk = e.secondary_keys if e.case_sensitive else [k.lower() for k in e.secondary_keys]
                triggered = any(k and k in hay for k in sk)
        if not triggered:
            continue
        (after if e.position == "after_char" else before).append((e.insertion_order, e.content))
    before.sort(key=lambda x: x[0])
    after.sort(key=lambda x: x[0])
    return before, after


def select_lorebook(entries: Iterable[LoreEntry], recent_text: str, stage_rank: int = 99) -> tuple:
    before, after = triggered_lore(entries, recent_text, stage_rank)
    return [c for _, c in before], [c for _, c in after]


# --- the parts of the system message -----------------------------------------------------------
def char_block(c: Card, char: str, user: str) -> str:
    parts = []
    if c.description:
        parts.append(substitute_macros(c.description, char, user))
    if c.personality:
        parts.append(f"{char}'s personality: " + substitute_macros(c.personality, char, user))
    if c.scenario:
        # Where the story STARTED: labelled plainly "Scenario:" it read as the current situation.
        parts.append("Opening premise (where the story began; the chat may have moved "
                     "on since, so follow where it is now): " + substitute_macros(c.scenario, char, user))
    return "\n\n".join(p for p in parts if p.strip())


def people_roster(c: Card, char: str, user: str) -> str:
    """The short always-on list: who could turn up, and who they are to the character."""
    if not c.people:
        return ""
    head = f"People in {char}'s life (they can appear in the story; play them as described):"
    lines, used = [], len(head)
    for p in c.people:
        line = substitute_macros(f"- {p['name']}" + (f": {p['relation']}" if p["relation"] else ""), char, user)
        if used + len(line) + 1 > PEOPLE_ROSTER_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    return head + "\n" + "\n".join(lines)


def is_story(chat: Chat) -> bool:
    return chat.options.style == "story"


def default_system_for(story: bool = False) -> str:
    """The built-in system prompt (a card's own `system_prompt` overrides it)."""
    return DEFAULT_STORY if story else DEFAULT_ROLEPLAY


def _length(chat: Chat, c: Optional[Card]) -> Optional[tuple]:
    """(token cap, words) of the length picked for this chat, else the card's, else None. Without a card
    (a narration, a draft) there is none: those have lengths of their own."""
    if c is None:
        return None
    return REPLY_LENGTHS.get(chat.options.reply_length) or REPLY_LENGTHS[c.writing["reply_length"]]


def reply_max_tokens(chat: Chat, c: Optional[Card] = None) -> int:
    """The reply length's cap when the chat or its card has one, else the chat's own, raised for a
    story passage."""
    length = _length(chat, c)
    if length:
        return length[0]
    n = chat.generation.max_tokens
    return max(n, STORY_MAX_TOKENS) if is_story(chat) else n


# What a chat-style reply is asked for when neither the chat nor its card sets a length: without it 6 of 10
# replies ran into the token cap once the token penalty was gone (measured 2026-12-28, D-31).
CHAT_WORDS = "about 120 words"


def length_words(chat: Chat, c: Optional[Card]) -> str:
    length = _length(chat, c)
    if length:
        return length[1]
    return "" if is_story(chat) else CHAT_WORDS


# --- the trailing note --------------------------------------------------------------------------
def length_note(char: str, words: str) -> str:
    return f"[Length] Keep {char}'s reply to {words}."


def story_note(char: str, user: str, side_characters: bool = True, words: str = "two to four paragraphs") -> str:
    """The style reminder for a story chat; also what turns a card's own system prompt toward passages."""
    people = ("Other people in the scene may act and speak too, in quotation marks and in "
              "their own voices; you play them." if side_characters else
              f"Only {char} and {user} are in this scene: bring in no one else.")
    return (f"[Style] Write the next passage of the story, like a novel: {words} "
            f"of prose about {char} and the world, with dialogue in quotation "
            f"marks. {people} Never write what {user} says, does, thinks or feels; stop "
            f"where {user} would respond.")


OPENING_LOOKBACK = 2       # replies whose first words are looked at
_FIRST_WORD = re.compile(r"[\s*_(]*([^\W\d_]+)")


def _opens_with(text: str, char: str) -> str:
    """How a reply begins: "name" for the character's own, else its first word; "" when it is speech."""
    m = _FIRST_WORD.match(text or "")
    if not m:
        return ""
    word = m.group(1).lower()
    return "name" if word in set(re.findall(r"[^\W\d_]{2,}", char.lower())) - {"the", "an"} else word


def opening_note(replies: List[str], char: str) -> str:
    """Ask for another opening when a recent reply began with the character's name, or the last two with
    the same word. The penalties leave names alone (narrator.DRY_BREAKERS), so nothing else does: without
    this 20 of 20 replies opened '*Vivienne's …' (measured 2026-12-28, D-31)."""
    recent = [_opens_with(r, char) for r in replies[-OPENING_LOOKBACK:]]
    if "name" in recent:
        how = f"{char}'s name"
    elif len(recent) == OPENING_LOOKBACK and recent[0] and len(set(recent)) == 1:
        how = f"the word \"{recent[0].capitalize()}\""
    else:
        return ""
    return (f"[Opening] A recent reply began with {how}. Begin this one another way: with {char}'s spoken "
            f"words, or already in the middle of what is happening. Do not begin with {how}, or with a line "
            f"about {char}'s expression or eyes.")


def retake_note(takes: List[str], char: str, user: str) -> str:
    """Ask for a reply that differs from the earlier take(s) the player set aside."""
    quoted = []
    for t in [x for x in takes if x and x.strip()][-RETAKE_MAX:]:
        t = " ".join(t.split())
        quoted.append('"' + (t if len(t) <= RETAKE_CHARS else t[:RETAKE_CHARS].rsplit(" ", 1)[0] + " …") + '"')
    if not quoted:
        return ""
    return (f"This is another take on {char}'s reply; {user} set aside "
            + ("this one: " if len(quoted) == 1 else "these: ") + " / ".join(quoted)
            + " Write a clearly different reply: a different opening, different actions and "
            "different words, not a rephrasing of it.")


def direction_note(direction: str, char: str, user: str, retake: bool = False) -> str:
    """The player's out-of-character note on how this reply should go. Before the boundary note, so
    it steers the scene but never widens what the character is willing to do."""
    d = " ".join((direction or "").split())
    if not d:
        return ""
    if len(d) > DIRECTION_CHARS:
        d = d[:DIRECTION_CHARS].rsplit(" ", 1)[0] + " …"
    what = f"{char}'s rewritten reply" if retake else f"{char}'s next reply"
    return (f"[Direction from {user}, out of character — not something said in the scene] "
            f"For {what}: {d}\n"
            f"Follow it, in {char}'s own voice and manner, as part of the scene. Do not "
            f"mention, quote or answer the direction itself.")


def _only(char: str, story: bool, sized: str = "") -> str:
    """The prompt's last words; a card's reply length is restated here (the last line is what the
    model follows most closely)."""
    if story:
        return f"Write the next passage only: {sized}." if sized else "Write the next passage only."
    return f"Write {char}'s next reply only: {sized}." if sized else f"Write {char}'s next beat only."


def _quote(text: str) -> str:
    q = " ".join(text.split())
    return q[:_FOCUS_QUOTE_CHARS].rsplit(" ", 1)[0] + " …" if len(q) > _FOCUS_QUOTE_CHARS else q


def focus_note(last_user: str, char: str, user: str, story: bool = False, sized: str = "") -> str:
    """The closing line: answer THIS, from where things stand now."""
    return (f"[Now] Reply to {user}'s latest message: \"{_quote(last_user)}\"\n"
            f"Continue the scene from exactly where it stands at this moment — same place, "
            f"same people, same thread. Do not recap or re-describe what already happened "
            f"or the setting, do not restart the scene, and do not jump to a new topic or "
            f"location unless {user} takes it there. " + _only(char, story, sized))


def roleplay_turn_note(latest, char: str, user: str, sub, story: bool = False, sized: str = "") -> str:
    """The closing line when the player didn't speak last: the narrator did, or the character did and
    is asked to go on (Continue)."""
    only = _only(char, story, sized)
    if latest.role == "narrator":
        return (f"[Now] Something just happened in the scene (narration, not {user}'s words): "
                f"\"{_quote(sub(latest.content))}\"\n"
                f"React to it as {char}, in the moment, from where the scene stands — same place, "
                f"same people. {only} Do not decide how {user} reacts, and do not retell the event.")
    return (f"[Now] {user} has not spoken yet — {char} carries the scene on. Take it "
            + ("further" if (story or sized) else "one beat further")
            + f" on {char}'s own initiative: do, say or notice something new that follows "
            f"from {char}'s last message. Do not repeat or restate it, do not answer for {user}, "
            f"and do not wrap the scene up. {only}")


# --- the system block when it can't fit (companion #81) ------------------------------------------
# KoboldCPP cuts an oversized prompt from the FRONT, silently. History is trimmed first; when the system
# block alone is still too big, these go, first to last. Never cut: the rules, the player character,
# the control note and the relationship note.
SYSTEM_EVICTION = ["examples", "lore", "roster", "summary", "longterm", "pinned", "character"]
_LABELS = {"examples": "example dialogue", "roster": "the people list",
           "summary": "the story so far", "longterm": "the long-term memory block"}
# The twelve layers, in prompt order.
LAYERS = ("rules", "persona", "control", "relationship", "lore_before", "character", "roster",
          "lore_after", "examples", "pinned", "longterm", "summary")
# The layers that change from turn to turn go after the history, just before the newest message, as a
# campaign's do (campaign.narrator PROMPT_ORDERS, stable_first): with them in the first message KoboldCPP
# had to read the whole chat again every turn (D-31).
PER_TURN = ("relationship", "lore_before", "lore_after", "longterm")
PER_TURN_HEAD = "[Background for this reply; not something happening or said in the scene]"


class SystemParts:
    """The system message's parts in prompt order. Lore ((insertion_order, text) pairs) and pinned facts
    are lists, so they lose one entry at a time."""

    def __init__(self) -> None:
        self.parts: Dict[str, object] = {}

    def add(self, key: str, value) -> None:
        if value:
            self.parts[key] = value

    @staticmethod
    def _render(key: str, value) -> str:
        if key == "pinned":
            return "Important facts:\n" + "\n".join(f"- {p}" for p in value)
        if key.startswith("lore_"):
            return "\n".join(c for _, c in value)
        return str(value)

    def text(self, only=LAYERS) -> str:
        return "\n\n".join(t for k, v in self.parts.items()
                           if k in only and v and (t := self._render(k, v)).strip())

    def stable(self) -> str:
        return self.text([k for k in LAYERS if k not in PER_TURN])

    def per_turn(self) -> List[Dict]:
        """The layers that change every turn, as one system message; none when there are none."""
        text = self.text(PER_TURN)
        return [{"role": "system", "content": f"{PER_TURN_HEAD}\n{text}"}] if text else []

    def tokens(self) -> int:
        return context.message_tokens({"content": self.text()})


def _shorten(text: str, chars: int) -> str:
    """The start of `text` in at most `chars`, ending at a paragraph or sentence."""
    if chars <= 0:
        return ""
    if len(text) <= chars:
        return text
    head = text[:chars]
    for mark in ("\n\n", "\n", ". "):
        i = head.rfind(mark)
        if i > chars // 2:
            return head[:i + (1 if mark == ". " else 0)].rstrip()
    return head.rstrip()


def fit_system(sp: SystemParts, room: int) -> List[str]:
    """Drop SYSTEM_EVICTION parts until the block fits `room` tokens. Lore goes one entry at a time,
    lowest insertion_order first, and pinned facts oldest first; the character definition is shortened
    from its end last. Returns what was cut; empty when it already fit."""
    cut: List[str] = []
    for step in SYSTEM_EVICTION:
        if sp.tokens() <= room:
            break
        if step == "lore":
            n = 0
            while sp.tokens() > room and (sp.parts.get("lore_before") or sp.parts.get("lore_after")):
                pools = [k for k in ("lore_before", "lore_after") if sp.parts.get(k)]
                k = min(pools, key=lambda k: sp.parts[k][0][0])
                sp.parts[k] = sp.parts[k][1:]
                n += 1
            if n:
                cut.append(f"{n} lore entr{'y' if n == 1 else 'ies'}")
        elif step == "pinned":
            n = 0
            while sp.tokens() > room and sp.parts.get("pinned"):
                sp.parts["pinned"] = sp.parts["pinned"][1:]
                n += 1
            if n:
                cut.append(f"{n} pinned fact{'s' if n != 1 else ''}")
        elif step == "character":
            text = str(sp.parts.get("character") or "")
            if text:
                sp.parts["character"] = ""
                spare = room - sp.tokens() - 2
                keep = _shorten(text, int(max(spare, 0) * context.CHARS_PER_TOKEN))
                sp.parts["character"] = keep
                cut.append("the end of the character definition" if keep else "the character definition")
        elif sp.parts.get(step):
            sp.parts[step] = ""
            cut.append(_LABELS[step])
    if sp.tokens() > room:
        cut.append(f"still {sp.tokens() - room} tokens over: the rules, persona and "
                   "relationship notes alone are too big")
    return cut


def shown(m) -> str:
    """The text on screen: a reply's selected take, else the content."""
    return m.swipes[m.swipe_index] if (m.role == "char" and m.swipes and 0 <= m.swipe_index < len(m.swipes)) \
        else m.content


# --- the prompt ----------------------------------------------------------------------------------
def build_messages(c: Card, player: PlayerCharacter, chat: Chat, relationship_note: str = "",
                   stage_rank: int = 99, boundary_note: str = "", longterm_note: str = "",
                   context_tokens: int = 0, trimmed: Optional[list] = None,
                   retake_of: Optional[List[str]] = None, direction: str = "",
                   cut: Optional[list] = None) -> List[Dict]:
    """The chat prompt: a system message with the layers that hold still, the history the summary doesn't
    cover with the PER_TURN layers before its newest message from the player, the card's post-history
    instructions, and one trailing note ending in the focus line.

    With `context_tokens`, the system block's least needed parts go first if it can't fit beside the
    tail, the newest turn and the reply (described in `cut`), then the oldest turns until the whole
    prompt fits (their count appended to `trimmed`)."""
    char, user = c.name or "Companion", player.name or "User"

    def sub(t: str) -> str:
        return substitute_macros(t, char, user)

    recent = "\n".join(m.content for m in chat.messages[-c.scan_depth:]) if chat.messages else ""
    lb_before, lb_after = triggered_lore(c.lore, recent, stage_rank)

    story = is_story(chat)
    mem = chat.memory
    sp = SystemParts()
    sp.add("rules", sub(c.system_prompt) if c.system_prompt else sub(default_system_for(story)))
    sp.add("persona", about_user(player, char, user))
    sp.add("control", control_note(player, user))
    sp.add("relationship", relationship_note)
    sp.add("lore_before", [(o, sub(t)) for o, t in lb_before])
    sp.add("character", char_block(c, char, user))
    sp.add("roster", people_roster(c, char, user))
    sp.add("lore_after", [(o, sub(t)) for o, t in lb_after])
    if c.mes_example:
        sp.add("examples", "Example dialogue:\n" + sub(c.mes_example))
    # Memory, widest scope first; `longterm_note` arrives rendered with real names.
    sp.add("pinned", [sub(p) for p in mem.pinned])
    sp.add("longterm", longterm_note)
    if mem.summary:
        sp.add("summary", "Story so far (already happened — never retell it; the messages below "
                          "continue from where it leaves off):\n" + sub(mem.summary))

    history: List[Dict] = []
    for m in chat.messages[mem.last_summarized_index:]:
        if m.role == "system":
            continue
        if m.role == "narrator":
            # An event in the scene: as a user turn the model read it as the player's words.
            history.append({"role": "system", "content": NARRATION_LABEL + sub(m.content)})
            continue
        history.append({"role": "assistant" if m.role == "char" else "user", "content": sub(shown(m))})

    after: List[Dict] = []
    if c.post_history_instructions:
        after.append({"role": "system", "content": sub(c.post_history_instructions)})

    # ONE trailing note, ending by pointing back at the latest message; the boundary note as late as
    # possible, after any post-history instructions.
    last_user = next((m.content for m in reversed(chat.messages)
                      if m.role == "user" and m.content and m.content.strip()), "")
    tail: List[str] = []
    if retake_of:
        tail.append(retake_note(retake_of, char, user))
    words = length_words(chat, c)
    if story:
        tail.append(story_note(char, user, chat.options.allow_side_characters, words or "two to four paragraphs"))
    elif words:
        tail.append(length_note(char, words))
    tail.append(opening_note([sub(shown(m)) for m in chat.messages if m.role == "char"], char))
    if direction and direction.strip():
        tail.append(direction_note(sub(direction), char, user, retake=bool(retake_of)))
    if boundary_note:
        tail.append(sub(boundary_note))
    latest = next((m for m in reversed(chat.messages) if m.role != "system"), None)
    if latest is not None and latest.role in ("narrator", "char"):
        tail.append(roleplay_turn_note(latest, char, user, sub, story, words))
    elif last_user:
        tail.append(focus_note(sub(last_user), char, user, story, words))
    tail += last_rules(c, player)
    tail = [t for t in tail if t]
    if tail:
        after.append({"role": "system", "content": "\n\n".join(tail)})

    if context_tokens:
        reserve = context.reply_reserve(reply_max_tokens(chat, c))
        room = (context_tokens - reserve - sum(context.message_tokens(m) for m in after)
                - (context.message_tokens(history[-1]) if history else 0))
        what = fit_system(sp, room - context.message_tokens({"content": PER_TURN_HEAD}))
        if what and cut is not None:
            cut.extend(what)
        fixed = [{"role": "system", "content": sp.stable()}] + sp.per_turn() + after
        history, dropped = context.fit_history(fixed, history, context_tokens, reserve)
        if trimmed is not None:
            trimmed.append(dropped)
    newest = len(history) - (1 if history and history[-1]["role"] == "user" else 0)
    return ([{"role": "system", "content": sp.stable()}] + history[:newest] + sp.per_turn()
            + history[newest:] + after)


def kobold_params(chat: Chat, c: Optional[Card] = None, messages: Iterable[Dict] = (),
                  names: Iterable[str] = ()) -> dict:
    """The chat's samplers with the campaign's repetition penalties (D-31): no token penalty, and DRY only
    over recent turns (`messages` is the prompt), on longer repeats, never through one of `names`. Companion's
    wore the articles out of long stories (campaign.narrator, TURN_REP_PEN)."""
    g = chat.generation
    return {"max_tokens": reply_max_tokens(chat, c), "temperature": g.temperature, "top_p": g.top_p,
            "top_k": g.top_k, "rep_pen": narrator.TURN_REP_PEN, "min_p": g.min_p,
            "dry_multiplier": g.dry_multiplier, "dry_base": g.dry_base,
            "dry_allowed_length": narrator.TURN_DRY_ALLOWED_LENGTH,
            "dry_penalty_last_n": narrator.dry_window(list(messages)),
            "dry_sequence_breakers": narrator.dry_breakers(names),
            "stop": g.stop_sequences or None}


# --- the narrator, Write for me and suggestions (S-5) ---------------------------------------------
# Their own short prompts, not build_messages() variants: the narrator isn't the character and the
# draft is written as the player, so neither carries the character's system prompt, relationship or
# boundary note. The scene goes in as a labelled transcript in one user turn.
SCENE_TURNS = 16                 # recent messages the narrator / draft prompt sees

NARRATOR_SYSTEM = (
    "You are the game master of an ongoing roleplay between {{char}} and {{user}}: you run the "
    "world and play every other person in it, but never {{char}} or {{user}}. Write ONE short "
    "beat that happens in the scene right now and gives both of them something to react to — "
    "something in the surroundings, a sound, a change in light or weather, someone arriving, "
    "an object, news, an interruption.\n"
    "The other people in the scene — a barkeep, a guard, a stranger, a friend from the story — "
    "are yours to voice, and a good beat usually has one of them say something: a line or two "
    "in quotation marks, in their own voice (their manner, their way of talking, what they "
    "would know). They may speak to {{char}} or {{user}}, but leave the answer to them. For "
    "example:\n"
    "A dockhand shoulders through the door, dripping. \"Tide's turned early,\" he mutters to "
    "no one in particular. \"Harbourmaster's closing the outer moorings.\"\n"
    "Keep it neutral: it takes no side, resolves nothing, and does not push the scene toward "
    "romance, intimacy or violence. Third person, present tense, two to five sentences. "
    "Never write a word {{char}} or {{user}} says, nor their actions, thoughts, feelings or "
    "decisions. Stay consistent with the setting, the people already in it and what has "
    "happened. Do not recap, and never mention being a game master, a narrator or an AI."
)

# The same game master with nobody else to play: side characters off.
NARRATOR_SYSTEM_ALONE = (
    "You are the narrator of an ongoing roleplay between {{char}} and {{user}}. Only the two "
    "of them are in this scene, and it stays that way. Write ONE short beat that happens in "
    "the scene right now and gives both of them something to react to — something in the "
    "surroundings, a sound, a change in light or weather, an object, the time passing.\n"
    "Do not bring in, describe or voice anyone else: no barkeep, guard, stranger, passer-by, "
    "messenger or crowd, and no voices from off-stage. No one speaks in your beat, so write "
    "no dialogue and no quotation marks.\n"
    "Keep it neutral: it takes no side, resolves nothing, and does not push the scene toward "
    "romance, intimacy or violence. Third person, present tense, two to five sentences. "
    "Never write a word {{char}} or {{user}} says, nor their actions, thoughts, feelings or "
    "decisions. Stay consistent with the setting and what has happened. Do not recap, and "
    "never mention being a narrator or an AI."
)

DRAFT_VOICE = ("Write it the way {{user}}'s own earlier messages are written — same person, "
               "tense and style (first person if there are none)")
DRAFT_SYSTEM = (
    "You write {{user}}'s next message in an ongoing roleplay with {{char}}. Write ONLY "
    "{{user}}'s single next reply, in {{user}}'s own voice — what {{user}} says, and briefly "
    "what {{user}} does — reacting to the latest moment. Never write anything {{char}} says, "
    "does, thinks or feels, and do not narrate the world. " + DRAFT_VOICE + " — and include "
    "something {{user}} says out loud. Keep it short: one to three sentences. No preamble, no "
    "name label, no quotation marks around the whole reply."
)
WRITING_STYLE_CHARS = 200   # of the player character's "How I write"

SUGGEST_MAX = 3
SUGGEST_CHARS = 90

NARRATION_MAX_PARAGRAPHS = 3
# The character or the player doing something: the beat the narrator must leave to them.
_ACTS = (r"says|said|asks|replies|answers|laughs|chuckles|mutters|murmurs|whispers|nods|"
         r"smiles|grins|sighs|shrugs|leans|looks|glances|turns|reaches|takes|raises|frowns|"
         r"winks|blushes|feels|thinks|wonders|decides")
_QUOTED = re.compile(r'["“][^"“”]{2,}["”]')
# A sentence ends at . ! ? or …, or just after a closing quote that follows one.
_SENTENCE = re.compile(r"(?:(?<=[.!?…])|(?<=[.!?…][\"”'’]))\s+(?=[A-Z*\"“])")


def speaker(m, char: str, user: str) -> str:
    return char if m.role == "char" else "Narrator" if m.role == "narrator" else user


def scene_transcript(chat: Chat, char: str, user: str, turns: int = SCENE_TURNS) -> str:
    msgs = [m for m in chat.messages[chat.memory.last_summarized_index:] if m.role != "system"]
    return "\n\n".join(f"{speaker(m, char, user)}: {substitute_macros(shown(m), char, user)}" for m in msgs[-turns:])


def scene_context(c: Card, player: PlayerCharacter, chat: Chat, stage_rank: int = 0, direction: str = "",
                  secrets: bool = False) -> str:
    """The scene as the narrator, drafts and suggestions see it. `secrets`: the narrator only; drafts and
    suggestions are read by the player."""
    from campaign.player import secrets_note
    char, user = c.name or "Companion", player.name or "User"
    parts = []
    block = char_block(c, char, user)
    if block:
        parts.append(f"About {char}:\n{block}")
    roster = people_roster(c, char, user)
    if roster:
        parts.append(roster)
    # The lore the recent scene (and the note: "Ron walks in" brings Ron in) triggers, gated by stage
    # as in her own prompt: what lets the narrator voice a card's people and places as written.
    recent = "\n".join(m.content for m in chat.messages[-c.scan_depth:]) if chat.messages else ""
    recent += ("\n" + direction) if direction else ""
    before, after = select_lorebook(c.lore, recent, stage_rank)
    if before or after:
        parts.append("World notes:\n" + "\n".join(substitute_macros(b, char, user) for b in before + after))
    about = about_user(player, char, user)
    if about:
        parts.append(about)
    hidden = secrets_note(player, user) if secrets else ""
    if hidden:
        parts.append(hidden)
    if chat.memory.pinned:
        parts.append("Important facts:\n" + "\n".join(f"- {substitute_macros(p, char, user)}"
                                                      for p in chat.memory.pinned))
    if chat.memory.summary:
        parts.append("Story so far:\n" + substitute_macros(chat.memory.summary, char, user))
    scene = scene_transcript(chat, char, user)
    parts.append("The scene, most recent last:\n" + (scene or "(nothing has happened yet)"))
    return "\n\n".join(parts)


def build_narrator_messages(c: Card, player: PlayerCharacter, chat: Chat, direction: str = "",
                            stage_rank: int = 0, shuffle=None) -> List[Dict]:
    """The game master's prompt. `shuffle` orders the known people in the ask (random.shuffle; listed in
    card order, the first one came 6 times in 7)."""
    import random
    char, user = c.name or "Companion", player.name or "User"
    what = (f"Write the next beat, with this happening, in your own words: {direction.strip()}. "
            if direction.strip() else "Write the next beat now. ")
    # Restated last, where it counts: with the transcript just above, the model slid into writing
    # the character's next lines.
    ask = (what + f"One paragraph, two to five sentences: what happens and what is seen or "
           f"heard. Write nothing that {char} or {user} says, does, thinks or feels — they "
           f"react next, not you. ")
    if chat.options.allow_side_characters:
        people = [p["name"] for p in c.people]
        if people:
            (shuffle or random.shuffle)(people)
            ask += (f"When someone arrives or is needed, make it one of the people in {char}'s "
                    f"life ({', '.join(people)}) if one fits the moment, as described above; "
                    f"only otherwise someone new. ")
        ask += (f"Everyone else is yours to play: if someone other than {char} and {user} is "
                f"in the scene, end with a line they say out loud, in quotation marks, in "
                f"their own voice.")
        system = NARRATOR_SYSTEM
    else:
        ask += f"Nobody but {char} and {user} is here: bring in no one else, and write no dialogue."
        system = NARRATOR_SYSTEM_ALONE
    return [{"role": "system", "content": substitute_macros(system, char, user)},
            {"role": "user", "content": scene_context(c, player, chat, stage_rank, direction, secrets=True)
             + f"\n\n[{ask}]" + _last(c, player)}]


def _last(c: Card, player: PlayerCharacter) -> str:
    return "".join(f"\n{r}" for r in last_rules(c, player))


def writing_style(player: PlayerCharacter) -> str:
    return " ".join((player.writing_style or "").split())[:WRITING_STYLE_CHARS]


def build_draft_messages(c: Card, player: PlayerCharacter, chat: Chat, direction: str = "",
                         stage_rank: int = 0) -> List[Dict]:
    char, user = c.name or "Companion", player.name or "User"
    ask = (f"Write {user}'s next message. {user} wants to: {direction.strip()}"
           if direction.strip() else f"Write {user}'s next message.")
    system = DRAFT_SYSTEM
    style = writing_style(player)
    if style:
        # How the player writes, not a guess from earlier messages; restated in the ask.
        system = system.replace(DRAFT_VOICE, "Write it exactly in {{user}}'s own style, even "
                                "where the scene above is written differently: " + style.rstrip("."))
        ask += f" {user}'s style, follow it exactly: {style.rstrip('.')}."
        if re.search(r"\bfirst[- ]person\b", style, re.I):
            ask += f" So {user} is I and me throughout, never {user} or he, she or they."
    return [{"role": "system", "content": substitute_macros(system, char, user)},
            {"role": "user", "content": scene_context(c, player, chat, stage_rank, direction) + f"\n\n[{ask}]"
             + _last(c, player)}]


def build_suggest_prompt(c: Card, player: PlayerCharacter, chat: Chat, stage_rank: int = 0) -> str:
    char, user = c.name or "Companion", player.name or "User"
    return (scene_context(c, player, chat, stage_rank) + "\n\n"
            f"[The person playing {user} wants ideas for {user}'s next move. Suggest "
            f"{SUGGEST_MAX} different things {user} could do right now, following from the "
            f"latest moment above: no repeating what already happened, and nothing about "
            f"people who have left. Write each as {user}'s own short line, in first person, "
            f"starting with I: four to ten words, like I duck behind the cart / I ask {char} "
            f"who sent her. Make one bold, one careful, and one where {user} says something to "
            f"{char}. Only what {user} does; never what {char} or anyone else does. One per "
            f"line, plain text: no labels, numbers or formatting.]" + _last(c, player))


def trim_narration(text: str, char: str, user: str) -> str:
    """Keep the narration's own paragraphs; drop from the first later one that is theirs (starts with
    either name, or has one of them speaking or acting). At most NARRATION_MAX_PARAGRAPHS; the first
    always stays."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]
    names = "|".join(re.escape(n) for n in (char, user) if n)
    if not paras:
        return ""
    keep = [paras[0]]
    for p in paras[1:NARRATION_MAX_PARAGRAPHS]:
        if names and (re.match(rf"^[*\"“\s]*({names})\b", p) or re.search(rf"\b({names})\s+({_ACTS})\b", p)):
            break
        keep.append(p)
    return "\n\n".join(keep)


def strip_dialogue(text: str) -> str:
    """The sentences that carry quoted speech, dropped whole: the narration when side characters are
    off. What's left may be empty, which the caller treats as a failed narration."""
    out = []
    for para in re.split(r"\n\s*\n", (text or "").strip()):
        keep = [x for x in _SENTENCE.split(para.strip()) if x and not _QUOTED.search(x)]
        if keep:
            out.append(" ".join(keep))
    return "\n\n".join(out)


def parse_suggestions(text: str, char: str = "", user: str = "") -> List[str]:
    """The model's lines, cleaned: bullets, numbers, quotes and labels go; at most SUGGEST_MAX, no
    repeats, none written as the character, and none that names the player."""
    out: List[str] = []
    for line in (text or "").splitlines():
        t = re.sub(r"^\s*(?:[-•·]+|\d+[.)]|[A-Za-z]\))\s*", "", line.replace("*", "").replace("__", ""))
        t = re.sub(r"^(?:bold|careful|cautious|safe|daring|talk|say|speak|social)\s*[:\-–—]\s*", "", t.strip(),
                   flags=re.I)
        t = t.strip("_ ").rstrip(".").strip()
        if len(t) > 1 and t[0] in "\"“" and t.count(t[0]) + t.count("”") <= 2 and t[-1] in "\"”":
            t = t[1:-1].strip()              # the whole line in quotes
        if t.count('"') % 2:
            t += '"'                         # a quote the model never closed
        elif t.count("“") > t.count("”"):
            t += "”"
        if len(t.split()) < 2 or len(t) > SUGGEST_CHARS or t.endswith(":"):
            continue
        if char and re.match(rf"{re.escape(char)}\b", t):
            continue
        first = (user or "").split()[0] if (user or "").strip() else ""
        if len(first) > 1 and re.search(rf"\b{re.escape(first)}\b", t, re.I):
            continue
        if t.lower() not in (o.lower() for o in out):
            out.append(t)
        if len(out) == SUGGEST_MAX:
            break
    return out


def scene_params(chat: Chat, max_tokens: int, stop: List[str]) -> dict:
    """The samplers for a narration or a draft: the chat's, capped at `max_tokens`."""
    params = kobold_params(chat)
    params["max_tokens"] = min(params.get("max_tokens") or max_tokens, max_tokens)
    params["stop"] = list(params.get("stop") or []) + stop
    return params
