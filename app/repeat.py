"""The "Repeat issue" badge (Phase 5): written by code, never by the AI.

A small keyword table sorts text into problem kinds. An email gets the badge when the sender's own
previous conversations (read through CustomerMemory, so only their namespace) include a problem of
the same family in the last 183 days, e.g. a wrong item now after a damaged one in October.
A follow-up on the same issue is not a repeat: past conversations about the same order number, or
with the same subject once "Re:" is removed, are skipped.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

WINDOW = timedelta(days=183)

# (label shown on the badge, family, pattern). Damaged and wrong items are the same family.
KINDS = [
    ("damaged item", "item", r"\b(damaged|broken|chipped|cracked|smashed|crushed|dented|shattered|faulty|defective)\b"),
    ("wrong item", "item", r"\b(wrong item|wrong (size|colou?r|product)|not what i ordered|instead of the)\b"),
    ("late delivery", "delivery",
     r"\b(hasn'?t arrived|has not arrived|never arrived|not arrived yet|delayed|late delivery|lost (parcel|package)"
     r"|still says \W?(preparing|processing))"),
    ("double charge", "billing", r"\b(charged twice|double charge|duplicate charge|two (identical )?charges|overcharged)\b"),
    ("password problem", "account", r"\b(password|can'?t log ?in|locked out)\b"),
]
_COMPILED = [(label, family, re.compile(p, re.IGNORECASE)) for label, family, p in KINDS]
_ORDER = re.compile(r"\bCLT[A-Z]\d{5}\b", re.IGNORECASE)


def kinds(text: str) -> list[tuple[str, str]]:
    """(label, family) for every problem kind the text mentions, in table order."""
    return [(label, family) for label, family, rx in _COMPILED if rx.search(text or "")]


def _subject(s: str) -> str:
    return re.sub(r"^\s*(re|fwd?)\s*:\s*", "", s or "", flags=re.IGNORECASE).strip().lower()


def _when(iso: str) -> datetime:
    d = datetime.fromisoformat(iso)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def same_issue(email: dict, past: dict) -> bool:
    now_orders = {o.upper() for o in _ORDER.findall(f"{email['subject']} {email['body']}")}
    past_orders = {o.upper() for o in _ORDER.findall(f"{past.get('subject', '')} {past.get('wrote', '')}")}
    if now_orders & past_orders:
        return True
    a, b = _subject(email["subject"]), _subject(past.get("subject", ""))
    return bool(a) and (a.startswith(b) or b.startswith(a)) if b else False


def badge(email: dict, past_conversations: list[dict], now: datetime | None = None) -> str | None:
    """'Repeat issue: damaged item, October', or None. past_conversations: newest first."""
    families = {f for _, f in kinds(f"{email['subject']}\n{email['body']}")}
    if not families:
        return None
    now = now or datetime.now(timezone.utc)
    for past in past_conversations:
        if past.get("email_id") == email["id"] or not past.get("date"):
            continue
        when = _when(past["date"])
        if now - when > WINDOW or same_issue(email, past):
            continue
        for label, family in kinds(f"{past.get('subject', '')}\n{past.get('wrote', '')}"):
            if family in families:
                return f"Repeat issue: {label}, {when:%B}"
    return None
