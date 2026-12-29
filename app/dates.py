"""Dates in free text: (month, day) pairs as written, and real dates worked out from a day."""

from __future__ import annotations

import re
from datetime import date, timedelta

MONTHS = {m: i for i, names in enumerate(
    [("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
     ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"),
     ("nov", "november"), ("dec", "december")], start=1) for m in names}
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_RES = [
    re.compile(rf"\b({MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.IGNORECASE),   # Dec 18
    re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({MONTH})\b", re.IGNORECASE),  # 18 December
    re.compile(r"\b(\d{1,2})/(\d{1,2})\b"),                                         # 12/18
]
DAY_ONLY_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)      # "the 18th"
WEEKDAYS = {"mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1, "wed": 2, "wednesday": 2, "thu": 3, "thur": 3,
            "thurs": 3, "thursday": 3, "fri": 4, "friday": 4, "sat": 5, "saturday": 5, "sun": 6, "sunday": 6}
WEEKDAY = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
# "Friday, January 8": the weekday belongs to the date, it isn't a second one.
_NAMED_DAY_RE = re.compile(rf"\b(?:{WEEKDAY})\b[,\s]+(?:the\s+)?(?=(?:{MONTH})\b|\d)", re.IGNORECASE)
_WEEKDAY_RE = re.compile(rf"\b(next\s+)?({WEEKDAY})\b", re.IGNORECASE)
_NAMED = {"christmas eve": (12, 24), "christmas": (12, 25), "new year's eve": (12, 31), "valentine's": (2, 14)}


def month_days(text: str) -> set[tuple[int, int]]:
    """Every (month, day) written in the text."""
    found = {(MONTHS[m.group(1).lower()], int(m.group(2))) for m in DATE_RES[0].finditer(text)}
    found |= {(MONTHS[m.group(2).lower()], int(m.group(1))) for m in DATE_RES[1].finditer(text)}
    found |= {(int(m.group(1)), int(m.group(2))) for m in DATE_RES[2].finditer(text)}
    return found


def _next(month: int, day: int, start: date) -> date | None:
    for year in (start.year, start.year + 1):
        try:
            d = date(year, month, day)
        except ValueError:          # 24/7, or February 29
            continue
        if d >= start:
            return d
    return None


def add_business_days(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def upcoming(text: str, start: date) -> set[date]:
    """The dates a text written on `start` could mean, from that day on: "Dec 18", "the 18th",
    "Friday", "tomorrow", "the weekend", "Christmas" or an ISO date."""
    text = _NAMED_DAY_RE.sub(" ", text.replace("\u2019", "'"))
    found: set[date | None] = set()
    for m in _ISO_RE.finditer(text):
        try:
            found.add(date(*map(int, m.groups())))
        except ValueError:
            pass
    rest = _ISO_RE.sub(" ", text)
    found |= {_next(m, d, start) for m, d in month_days(rest)}
    for r in DATE_RES:
        rest = r.sub(" ", rest)
    for m in DAY_ONLY_RE.finditer(rest):
        n = int(m.group(1))
        found.add(next((d for i in range(62) if (d := start + timedelta(days=i)).day == n), None))
    for m in _WEEKDAY_RE.finditer(rest):
        d = start + timedelta(days=(WEEKDAYS[m.group(2).lower()] - start.weekday() - 1) % 7 + 1)
        found |= {d, d + timedelta(days=7)} if m.group(1) else {d}
    low = rest.lower()
    if re.search(r"\bweekend\b", low):
        found.add(start + timedelta(days=(5 - start.weekday()) % 7))
    if re.search(r"\btomorrow\b", low):
        found.add(start + timedelta(days=1))
    if re.search(r"\b(today|tonight)\b", low):
        found.add(start)
    for name, (m, d) in _NAMED.items():
        if name in low:
            found.add(_next(m, d, start))
            low = low.replace(name, " ")
    return {d for d in found if d is not None and d >= start}
