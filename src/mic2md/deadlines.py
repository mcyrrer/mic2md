"""The date somebody means by "on Friday" or "8 januari", counted from the day it was said."""

from __future__ import annotations

import re
from datetime import date, timedelta

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            "january januari jan",
            "february februari feb",
            "march mars mar",
            "april apr",
            "may maj",
            "june juni jun",
            "july juli jul",
            "august augusti aug",
            "september sept sep",
            "october oktober oct okt",
            "november nov",
            "december dec",
        ),
        1,
    )
    for name in names.split()
}
_WEEKDAYS = {
    name: number
    for number, names in enumerate(
        (
            "monday måndag måndagen",
            "tuesday tisdag tisdagen",
            "wednesday onsdag onsdagen",
            "thursday torsdag torsdagen",
            "friday fredag fredagen",
            "saturday lördag lördagen",
            "sunday söndag söndagen",
        )
    )
    for name in names.split()
}
_DAYS_AHEAD = {
    **dict.fromkeys(("today", "tonight", "idag", "i dag", "ikväll", "i kväll"), 0),
    **dict.fromkeys(("tomorrow", "imorgon", "i morgon", "imorn"), 1),
    **dict.fromkeys(("day after tomorrow", "övermorgon", "i övermorgon"), 2),
}
_NUMBERS = {
    word: number
    for number, words in enumerate(
        (
            "one a en ett",
            "two två",
            "three tre",
            "four fyra",
            "five fem",
            "six sex",
            "seven sju",
            "eight åtta",
            "nine nio",
            "ten tio",
        ),
        1,
    )
    for word in words.split()
}
# Words around a date that don't change which day it is. ("Before Friday" isn't Friday.)
_BEFORE = re.compile(
    r"\A(?:(?:by|on|until|due|no later than|at the latest|the|this|deadline"
    r"|nu|senast|till|på|den)\s+)+"
)
_AFTER = re.compile(
    r"(?:\s+(?:at the latest|senast|morning|afternoon|evening|förmiddag|eftermiddag|kväll"
    r"|(?:at|kl\.?|klockan)\s*\d{1,2}(?:[:.]\d\d)?(?:\s*[ap]m)?))+\Z"
)
_ISO = re.compile(r"(\d{4})-(\d\d)-(\d\d)")
_DAY = r"(\d{1,2})(?:st|nd|rd|th|:e|:a|e)?"
_MONTH = rf"({'|'.join(_MONTHS)})\.?"
_YEAR = r"(?:,?\s+(\d{4}))?"
_DAY_MONTH = re.compile(rf"{_DAY}\s+(?:of\s+)?{_MONTH}{_YEAR}")
_MONTH_DAY = re.compile(rf"{_MONTH}\s+(?:the\s+)?{_DAY}{_YEAR}")
_WEEKDAY = re.compile(rf"({'|'.join(_WEEKDAYS)})(?:(?:\s+den|,|\s+the)?\s+(.+))?")
_AHEAD = re.compile(
    r"(?:in|within|om|inom)\s+(\d{1,2}|" + "|".join(_NUMBERS) + r")\s+"
    r"(?:(days?|dagar|dag)|(?:weeks?|veckor|vecka))(?:\s+time)?"
)
# "8 January" said in November is ahead; said in February it is more likely behind.
_MAX_AHEAD = timedelta(days=300)


def _date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def without_preposition(words: str) -> str:
    """ "friday" of "by friday"."""
    return _BEFORE.sub("", words + " ").strip()


def resolve(words: str, said: date | None) -> date | None:
    """The date that ``words`` mean when said on the day ``said``, or None if that isn't certain:
    "next week", "next Friday", or "on Friday" said on a Friday."""
    text = " ".join(words.casefold().split()).strip(" .!\"'")[:100]
    if m := _ISO.fullmatch(text):
        found = _date(*map(int, m.groups()))
        return found if found and (said is None or found >= said) else None
    if said is None:
        return None
    text = _AFTER.sub("", without_preposition(text)).strip()
    try:
        return _relative(text, said)
    except OverflowError:
        return None


def _relative(text: str, said: date) -> date | None:
    if text in _DAYS_AHEAD:
        return said + timedelta(days=_DAYS_AHEAD[text])
    if m := _AHEAD.fullmatch(text):
        count = int(m[1]) if m[1].isdigit() else _NUMBERS[m[1]]
        return said + timedelta(days=count if m[2] else 7 * count)
    if m := _WEEKDAY.fullmatch(text):
        if m[2]:
            found = _relative(m[2], said)
            return found if found and found.weekday() == _WEEKDAYS[m[1]] else None
        ahead = (_WEEKDAYS[m[1]] - said.weekday()) % 7
        return said + timedelta(days=ahead) if ahead else None
    if m := _DAY_MONTH.fullmatch(text):
        day, month, year = m.groups()
    elif m := _MONTH_DAY.fullmatch(text):
        month, day, year = m.groups()
    else:
        return None
    if year:
        found = _date(int(year), _MONTHS[month], int(day))
        return found if found and found >= said else None
    for y in (said.year, said.year + 1):
        found = _date(y, _MONTHS[month], int(day))
        if found and found >= said:
            return found if found - said <= _MAX_AHEAD else None
    return None
