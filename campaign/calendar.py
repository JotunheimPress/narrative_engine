"""What day it is in a campaign whose world has dates (WORLD_ERAS_PLAN.md D-8, D-9).

`WorldState.on` is the day (ISO) and `WorldState.date` the time of it in free words, "evening". The model only ever
gives words; this reads the day out of them, and what it can't read leaves the day alone. Without `on`, `date` is all
there is and nothing here changes it.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional, Tuple

MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
NUMBERS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                      "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
NUMBERS.update({"a": 1, "an": 1, "a couple of": 2, "thirty": 30, "sixty": 60})
JUMP_MAX = 31                            # days one turn may move on unless the player asked for more (D-9)

_MONTH = r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_DAY = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
_YEAR = r"(?P<year>\d{3,4})(?![\d:]|\s*(?:hours|hrs|h)\b)"
_WEEKDAY = r"(?P<weekday>mon|tues|wednes|thurs|fri|satur|sun)day"    # in full: "the sun", "she sat"
_LEAD = rf"(?:(?:on\s+)?{_WEEKDAY.replace('?P<weekday>', '?:')}\b,?\s+)?(?:(?:on\s+)?the\s+)?"
_N = r"(?P<n>\d{1,4}|a couple of|" + "|".join(sorted((w for w in NUMBERS if " " not in w), key=len, reverse=True)) + r")"
_UNIT = r"(?P<unit>day|night|week|fortnight|month|year)s?"


def _re(p: str) -> re.Pattern:
    return re.compile(p, re.I)


_FULL = [_re(r"\b(?P<year>\d{4})-(?P<m>\d{2})-(?P<day>\d{2})\b"),
         _re(rf"\b{_LEAD}{_DAY}(?:\s+of)?\s+{_MONTH},?\s+{_YEAR}"),
         _re(rf"\b{_LEAD}{_MONTH}\s+(?:the\s+)?{_DAY},?\s+{_YEAR}")]
_DAY_MONTH = [_re(rf"\b{_LEAD}{_DAY}(?:\s+of)?\s+{_MONTH}(?![a-z])"),
              _re(rf"\b{_LEAD}{_MONTH}\s+(?:the\s+)?{_DAY}\b(?!:)")]
_PAST = _re(r"\b(?:ago|yesterday|earlier|previous(?:ly)?|(?:day|night|morning|evening|week|month|year)s?\s+before|last\s+(?:night|week|month|year|" + _WEEKDAY.replace("?P<weekday>", "?:")
            + r"))\b")
_AFTER_TOMORROW = _re(r"\b(?:the\s+)?day\s+after\s+(?:tomorrow|next)\b")
_NEXT_DAY = _re(r"\b(?:tomorrow|(?:the\s+)?(?:next|following)\s+(?:day\b|(?=(?:early\s+|late\s+)?(?:morning|afternoon|evening|night|dawn|noon|midday)))"
                r"|the\s+day\s+after|the\s+(?=(?:morning|night|evening)\s+after\b))")
_LATER = [_re(rf"\b(?:about\s+|some\s+|nearly\s+|almost\s+)?{_N}\s+{_UNIT}\s+(?:later|after(?:wards?)?|on|have\s+passed|has\s+passed|passes|pass)\b"),
          _re(rf"\b(?:after|in|for|wait|skip|spend|ahead|forward)\s+{_N}\s+{_UNIT}\b")]
_NEXT_WEEK = _re(r"\b(?:the\s+)?(?:next|following)\s+(?P<unit>week|month)\b")
_ON_DAY = _re(rf"\b(?P<next>(?:the\s+)?(?:next|following)\s+)?(?:on\s+)?(?:the\s+)?{_WEEKDAY}\b")
# What else in a date's words is the day's and not the time of day's: a bare month, or a month and its year.
_LOOSE = re.compile(r"\b(?:(?:early|mid|late)[ -])?(?:" + "|".join(MONTHS) + r")\b(?:,?\s+\d{3,4})?|^\s*\d{3,4}\s*$")


def iso(v: object) -> str:
    """An ISO day in years 1 to 9999, or "" for nothing. Anything else is a ValueError."""
    text = str(v or "").strip()
    return date.fromisoformat(text).isoformat() if text else ""


def _day(on: str) -> Optional[date]:
    try:
        return date.fromisoformat(on) if on else None
    except ValueError:
        return None


def _month(m: re.Match) -> int:
    return next(i for i, x in enumerate(MONTHS, 1) if x.lower().startswith(m["month"].lower()[:3]))


def _months_on(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    for day in range(d.day, 27, -1):                       # 31 January and a month is the last of February
        try:
            return date(d.year + y, m + 1, day)
        except ValueError:
            continue
    return date(d.year + y, m + 1, d.day)


def _later(d: date, n: int, unit: str) -> date:
    unit = unit.lower()
    if unit in ("month", "year"):
        return _months_on(d, n * (12 if unit == "year" else 1))
    return d + timedelta(days=n * {"week": 7, "fortnight": 14}.get(unit, 1))


def _find(words: str, today: date) -> Tuple[Optional[date], Optional[re.Match]]:
    """(the day the words name, the words that name it). (None, a match) for a day that doesn't exist."""
    for p in _FULL:
        if m := p.search(words):
            month = int(m["m"]) if "m" in p.groupindex else _month(m)
            try:
                return date(int(m["year"]), month, int(m["day"])), m
            except ValueError:
                return None, m
    for p in _DAY_MONTH:
        if m := p.search(words):
            for y in range(today.year, min(today.year + 9, 10000)):      # nine: 29 February may be eight years off
                try:
                    d = date(y, _month(m), int(m["day"]))
                except ValueError:
                    continue
                if d >= today:
                    return d, m
            return None, m
    if _PAST.search(words):                                # "two days ago", "last Tuesday": nothing to move to
        return None, None
    if m := _AFTER_TOMORROW.search(words):
        return today + timedelta(days=2), m
    for p in _LATER:
        if m := p.search(words):
            n = m["n"].lower()
            return _later(today, int(n) if n.isdigit() else NUMBERS[n], m["unit"]), m
    if m := _NEXT_DAY.search(words):
        return today + timedelta(days=1), m
    if m := _NEXT_WEEK.search(words):
        return _later(today, 1, m["unit"]), m
    if m := _ON_DAY.search(words):
        ahead = (next(i for i, x in enumerate(DAYS) if x.lower().startswith(m["weekday"].lower()[:3])) - today.weekday()) % 7
        return today + timedelta(days=ahead or (7 if m["next"] else 0)), m      # today's own name is today
    return None, None


def named(words: str, on: str) -> str:
    """The day some words name, counted from `on`, or ""."""
    today = _day(on)
    try:
        found = _find(words or "", today)[0] if today else None
    except (ValueError, OverflowError):                    # past the year 9999
        return ""
    return found.isoformat() if found else ""


def advance(on: str, words: str, said: str = "") -> str:
    """The day after a turn whose time was given as `words`. It never goes back, and moves at most JUMP_MAX days
    unless what the player `said` they do names a day at least that far."""
    to = named(words, on)
    if not to or to <= on:
        return on
    if (date.fromisoformat(to) - date.fromisoformat(on)).days > JUMP_MAX and named(said, on) < to:
        return on
    return to


def time_of(words: str, on: str) -> str:
    """The words without the day they name: "the next morning" is "morning"."""
    words, today = " ".join((words or "").split()), _day(on)
    if not today:
        return words
    try:
        m = _find(words, today)[1]
    except (ValueError, OverflowError):
        m = None
    if m is not None:
        words = words[:m.start()] + " " + words[m.end():]
    words = _LOOSE.sub(" ", words)
    words = re.sub(r"\(\s*\)", " ", words)
    words = re.sub(r"\s+([,;.])", r"\1", " ".join(words.split())).strip(" ,;.:-\u2013\u2014")
    if m is not None:
        words = re.sub(r"\s+after$", "", words, flags=re.I)
    return re.sub(r"(?:^|\s+)(?:in|on|at|of|the|and)$", "", words, flags=re.I)


def day_name(on: str) -> str:
    """"Tuesday 4 October 1994", or ""."""
    d = _day(on)
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {d.year}" if d else ""


def when(state) -> str:
    """The date and time as the story reads them. Without a day, the free text as it always was."""
    day = day_name(state.on)
    return ", ".join(x for x in (day, state.date) if x) if day else state.date


def tell(state, words: str, said: str = "", by_hand: bool = False) -> None:
    """The time is now `words`. `by_hand`: someone set it, so a day it names is the day, back or far ahead."""
    words = " ".join((words or "").split())[:80]
    if not _day(state.on):
        state.date = words
        return
    to = (named(words, state.on) or state.on) if by_hand else advance(state.on, words, said)
    time = time_of(words, state.on)
    if time or to != state.on:                             # "the same Tuesday" says nothing new of the hour
        state.date = time
    state.on = to
