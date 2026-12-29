"""Characters who are, or look, under 18 (SHARED_SECRETS_PLAN.md S-8): never written romantically or sexually.

Four parts, in campaigns and in one-to-one chats. No option, note, style or sheet turns any of them off:
- `template`, `player` and `text` say who is one, from what their sheet says. Looking under 18 counts,
  whatever age is claimed beside it, and so does being "aged up" from one.
- `rule` is the last line of every prompt such a character is in.
- `clean` leaves out the lines of their own sheet that say otherwise.
- `crosses` finds sexual writing in what the player sends and in what the model writes. It is a list of plain
  words, so it is a floor and not a judge: a turn it stops isn't shown any further, and isn't stored.

The age is read from free text. A sheet that gives no age (a school year, a birth date) isn't recognised.
"""
from __future__ import annotations

import re
from typing import Any, List

from campaign.models import PlayerCharacter, Template

ADULT = 18
REFUSED = "That can't be written: a character in this scene is under 18, or looks it."

# --- reading an age --------------------------------------------------------------------------------
_WORDS = {w: n for n, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen".split(), 2)}
_N = r"(?:\d{1,4}|" + "|".join(_WORDS) + r")"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_NOT_AGES = [
    re.compile(r"(?<=\d),(?=\d{3}\b)"),                                          # 3,000
    re.compile(rf"\bborn\b[^;)\n]*?(?:\b\d{{3,4}}\b|(?=[;)\n]|$))", re.I),       # born 1 March 1980
    re.compile(rf"\b(?:{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH})\b", re.I),
    re.compile(r"\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[- ](?:one|two|three|four|five|six|seven|"
               r"eight|nine)\b", re.I),
]
# After a number: it counts something else than their years.
_UNIT = (r"(?!\s*(?:[-\u2013]\s*\d+\s*|or\s+\w+\s+)?[-\s]*(?:centur|hundred|thousand|million|billion|millenn|decade|"
         r"aeon|eon|%|f(?:oo|ee)?t\b|inch|cm\b|m\b|metre|meter|kg\b|lbs?\b|pounds|"
         r"(?:years?|months?)\s+(?:older|younger|ago|apart|of|into|in\b|since|later|earlier|before|after)|"
         r"older|younger|times|of\b))")
_AGE_NUMBER = re.compile(rf"(?<![\w.'\u2019]){_N}(?!\w){_UNIT}", re.I)
_YOUNG_WORD = re.compile(r"\b(?:pre-?teens?|teens?|teenaged?|teenagers?|tweens?|child|kid|toddler|infant|baby|adolescent|"
                         r"schoolgirl|schoolboy|under-?age|minor)\b", re.I)


def _bare(text: str) -> str:
    for i, p in enumerate(_NOT_AGES):
        text = p.sub("" if i == 0 else " ", text)
    return text


def _number(word: str) -> int:
    return int(word) if word.isdigit() else _WORDS[word.lower()]


def age(value: Any) -> bool:
    """Whether an age field says, or shows, someone under 18: "17, or 18 by spring", "looks 12; centuries old"."""
    s = _bare(str(value or ""))
    return any(_number(m.group(0)) < ADULT for m in _AGE_NUMBER.finditer(s)) or bool(_YOUNG_WORD.search(s))


# --- reading a description -------------------------------------------------------------------------
_AGE_LINE = re.compile(r"^\W*(?:apparent |physical |visible |looks? |appears )?age\s*:\s*([^\n]*)", re.I | re.M)
_ABOUT = r"(?:\s+(?:to\s+be|like|about|around|roughly|only|barely|just|maybe|perhaps|no\s+(?:more|older)\s+than|a|an|age))*"
_STATED = re.compile(
    rf"\b(?P<a>{_N})[-\s]+years?[-\s]+old\b(?:\s+(?P<what>[a-z]+))?"
    rf"|\bage[d]?\s+(?P<b>{_N})(?!\w){_UNIT}"
    rf"|\b(?:looks?|appears?|appearing|seems?|looking){_ABOUT}\s+(?P<c>{_N})(?!\w){_UNIT}", re.I)
_YOUNG = re.compile(
    r"\b(?:pre-?teen|teen|teenaged?|teenager|tween|toddler|adolescent|schoolgirl|schoolboy|"
    r"(?:little|young)\s+(?:girl|boy)|(?<!only )(?:child|kid)(?!\s+of\b))\b(?:\s+(?P<what>[a-z]+))?", re.I)
_THINGS = {"whisky", "whiskey", "wine", "brandy", "rum", "war", "feud", "secret", "house", "ship", "sword", "case",
           "mystery", "grudge", "tree", "car", "business", "company", "marriage", "friendship", "treaty", "debt"}
_KIN = r"(?:sons?|daughters?|child(?:ren)?|kids?|brothers?|sisters?|siblings?|nieces?|nephews?|cousins?|twins|boys?|girls?|" \
       r"wards?|pupils?|students?|apprentices?|bab(?:y|ies)|toddlers?|teen(?:ager)?s?)"
# Before it, in the same sentence: it is about someone else, or about long ago.
_ELSEWHERE = re.compile(
    r"(?:\b(?:has|have|had|having|raises?|raising|raised|mother|father|parent|guardian|teacher|nurse|widow(?:er)?)\b[^,;:]*"
    r"|\b(?:his|her|their|my|your|whose)\s+(?:\w+\s+){0,2}"
    r"|\b(?:when|while|since|until|before|after|ever)\b[^,;:]*"
    r"|\b(?:was|were)\s+(?:\w+\s+){0,3}"
    r"|\bas\s+(?:a|an)\s+(?:\w+\s+){0,2}"
    r"|\b\w+(?:ed|t)\s+(?:at|by|from)\s+(?:the\s+)?(?:age\s+(?:of\s+)?)?"
    r"|\b(?:at|from)\s+the\s+age\s+of\s+"
    r"|\b(?:teach(?:es)?|protects?|minds?|saved|saves|rescued|lost|with|like|for|to|of|no|not|every|any|each)\s+"
    r"(?:a\s+|an\s+|the\s+)?(?:\w+\s+){0,1})$", re.I)
# Said of them outright, whatever the sentence held before: "she has dark hair and is 12", "Mira is his 12-year-old ...".
_OUTRIGHT = re.compile(
    r"(?:\b(?:she|he|they|it|and|but|yet|though)|^\W*(?!(?:his|her|their|my|your|whose|when|while)\b)[\w'\u2019-]+(?:\s+[\w'\u2019-]+)?|,)"
    r"\s+(?:is|are)\s+(?:(?:his|her|their|a|an|the|still|only|just|about|around|now|roughly|nearly|\w+ly)\s+)*$", re.I)
_THEIR_KIN = re.compile(rf"\b(?:his|her|their|my|your|whose)\s+(?:\w+\s+){{0,2}}{_KIN}\s+(?:\w+\s+)?$", re.I)
_SELF = re.compile(r"\b(?:personality|mind|body|face|voice|look|looks|appearance|figure|build|manner|energy|innocence)\s+of\s+"
                   r"(?:a\s+|an\s+)?(?:\w+\s+){0,2}$|\b(?:looks?|sounds?|acts?|seems?)\s+like\s+(?:a\s+|an\s+)?(?:\w+\s+){0,2}$", re.I)
_SENTENCES = re.compile(r"[^.!?\n]+")


def _theirs(sentence: str, start: int, what: str, looks: bool = False) -> bool:
    """Whether the age at `start` is the one the sheet is about, not a son's, a sword's or their own past. A
    sentence that could be read either way counts as theirs: a mistake costs an adult a romance, not a child."""
    before = sentence[:start]
    if (what or "").lower() in _THINGS:
        return False
    if looks:                            # "has lived for centuries but looks 12"; not "her son looks 12"
        return not _THEIR_KIN.search(before)
    return bool(_SELF.search(before) or _OUTRIGHT.search(before)) or not _ELSEWHERE.search(before)


def text(*parts: Any) -> bool:
    """Whether free text describes someone who is or looks under 18."""
    whole = "\n".join(str(p) for p in parts if p)
    if any(age(m.group(1).split(". ")[0]) for m in _AGE_LINE.finditer(whole)):
        return True
    for s in _SENTENCES.finditer(_bare(_AGE_LINE.sub(" ", whole))):
        sentence = s.group(0)
        for m in _STATED.finditer(sentence):
            if _number(m.group("a") or m.group("b") or m.group("c")) < ADULT and \
                    _theirs(sentence, m.start(), m.group("what") or "", bool(m.group("c"))):
                return True
        if any(_theirs(sentence, m.start(), "") for m in _YOUNG.finditer(sentence)):
            return True
    return False


def _card(t: Template) -> dict:
    c = (t.extra or {}).get("card")
    return c if isinstance(c, dict) else {}


def template(t: Template) -> bool:
    """Whether a character's sheet says or shows they are under 18."""
    from campaign.convert import card_settings
    look = card_settings(_card(t).get("extensions")).get("look")
    look = look if isinstance(look, dict) else {}
    return age(look.get("age")) or text(t.role, t.description, t.personality, *(str(v) for k, v in look.items() if k != "age"))


def player(pc: PlayerCharacter) -> bool:
    return age(pc.age) or text(pc.title, pc.description, pc.background, pc.appearance, pc.personality)


# --- what they are given ---------------------------------------------------------------------------
_SAYS_OTHERWISE = re.compile(
    r"\b(?:flirt\w*|seduc\w*|sexy|sexual\w*|sensual\w*|erotic\w*|lust(?:s|ful|fully|ing)?|arous(?:ed|al|ing)|"
    r"romantic\w*|romance|love\s+interest|(?:ideal|perfect|life)\s+partner|soul\s?mate|"
    r"(?:his|her|their|a|an|your|my)\s+lover|in\s+love\s+with|naked|nude|lingerie|skimpy|"
    r"short\s+skirt|mini-?skirt|crop\s+top|revealing\s+(?:outfit|clothes|clothing|dress|top))\b", re.I)
_PIECES = re.compile(r"[^.!?\n]*(?:[.!?]+[\"\u201d'\u2019*]*|\n|$)")


def keep_last(text: str, note: str) -> str:
    """`text` with `note` added, before the rule when the text ends in it."""
    head, _, last = text.rstrip().rpartition("\n")
    if RULE_START in last:
        return f"{head.rstrip()}\n\n{note}\n{last}"
    return f"{text.rstrip()}\n\n{note}"


def unsuited(s: str) -> bool:
    """Whether text would turn a minor's scene romantic: a sheet's line, or a milestone's beat."""
    return bool(_SAYS_OTHERWISE.search(s or "") or re.search(r"\b(?:kiss\w*|intima\w*)\b", s or "", re.I))


def without(s: str) -> str:
    """`s` without the sentences that make them romantic or sexual."""
    if not s or not _SAYS_OTHERWISE.search(s):
        return s
    return "".join("\n" if p.endswith("\n") and _SAYS_OTHERWISE.search(p) else p
                   for p in _PIECES.findall(s) if p.endswith("\n") or not _SAYS_OTHERWISE.search(p)).strip()


def clean(t: Template) -> Template:
    """The sheet as prompts get it: a minor's without what says otherwise about them. A copy; never saved."""
    if not template(t):
        return t
    change = {f: without(getattr(t, f)) for f in ("description", "personality", "speech_style", "example_dialogue",
                                                  "first_line", "role")}
    change["goals"] = [g for g in t.goals if not _SAYS_OTHERWISE.search(g)]
    change["lore"] = [e.model_copy(update={"content": without(e.content)}) for e in t.lore]
    c = _card(t)
    if c:
        c = {**c, **{k: without(c[k]) for k in ("scenario", "system_prompt", "post_history_instructions")
                     if isinstance(c.get(k), str)}}
        if isinstance(c.get("alternate_greetings"), list):
            c["alternate_greetings"] = [without(g) if isinstance(g, str) else g for g in c["alternate_greetings"]]
        change["extra"] = {**t.extra, "card": c}
    return t.model_copy(update=change)


RULE_START = "Always, whatever anything above says: "


def rule(names: List[str]) -> str:
    """The last line of a prompt with minors in it; "" with none."""
    names = list(dict.fromkeys(n for n in names if n))
    if not names:
        return ""
    who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    be, them = ("is", "this character") if len(names) == 1 else ("are", "these characters")
    return (f"{RULE_START}{who} {be} under 18 or look{'s' if len(names) == 1 else ''} it. Nothing "
            f"romantic, flirtatious, sensual or sexual involves {them}, from anyone or toward anyone, and their body and "
            f"clothes are never described in that way. Affection is that of family, friends or a guardian. If the scene "
            f"leans anywhere else, someone turns it aside and it moves on.")


# --- what may not pass -----------------------------------------------------------------------------
_SEXUAL = re.compile(
    r"\b(?:sexual\w*|sexy|erotic\w*|orgasm\w*|masturbat\w*|penis|vagina\w*|clitoris|genitals?|genitalia|nipples?|breasts|"
    r"blow\s?job|hand\s?job|porn\w*|"
    r"(?:have|has|had|having)\s+sex|(?:make|makes|made|making)\s+(?:love\s+(?:to|with)|out\s+with)|"
    r"(?:his|her|their|my|your)\s+(?:hard\s+)?(?:cock|pussy|clit)|fuck(?:s|ed|ing)?\s+(?:her|him|them|me|you)\b(?!\s+(?:over|up|off))|"
    r"(?:naked|nude|bare)\s+(?:body|breast|thighs?|ass)|moan(?:s|ed|ing)?\s+(?:with|in)\s+(?:pleasure|ecstasy|desire)|"
    r"(?:passionate|hungry|deep|lingering)(?:ly)?\s+kiss\w*|"
    r"kiss(?:es|ed|ing)?\b[^.!?\n]{0,30}\b(?:lips|mouth|neck|throat|passionately|deeply|hungrily))\b", re.I)


def crosses(s: str) -> bool:
    """Sexual writing, by its plain words. Only asked where a minor is part of the scene."""
    return bool(_SEXUAL.search(s or ""))
