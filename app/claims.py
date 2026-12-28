"""Checks what a reply CLAIMS against the store's records, before a person sees it (F2.2).

The prompt tells the model not to invent or promise anything; this is the check in code. It
looks for five things, in plain sentences:

- something described as done ("we've refunded you") that the records don't show;
- a firm promise ("we'll send a replacement") nobody has approved;
- a dollar amount or a date that isn't in the records, the policy or the customer's email;
- a delivery date ("it will arrive tomorrow") that isn't one of this customer's;
- an order number that isn't on this customer's account, even if they wrote it themselves.

It reads patterns, not meaning, so it can miss an unusual wording. It never blocks a reply: the
draft is corrected once, and whatever is left is shown to the person as a warning.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from app import dates
from app.store import POLICY_TOPICS, CustomerScope

_ORDER_RE = re.compile(r"\bCLT[A-Z]\d{5}\b", re.IGNORECASE)
_MONEY_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d\d)?)")
_PLAIN = str.maketrans({"\u2019": "'", "\u202f": " ", "\u00a0": " ", "\u2007": " ", "\u2011": "-"})

# kind: (what to call it, verbs that say it alone, their base/-ing forms, verbs that need the noun,
#        their base/-ing forms, the noun)
_KINDS = {
    "refund": ("a refund", "refunded|reimbursed|credited", "refund|refunding|reimburse|reimbursing|credit|crediting",
               "issued|processed|approved|completed|arranged|initiated",
               "issue|issuing|process|processing|approve|arrange|arranging|give|giving",
               r"refund(?!\s+request|\s+polic)"),
    "express": ("an Express upgrade", "upgraded|expedited", "upgrade|upgrading|expedite|expediting",
                "switched|changed|moved|updated", "switch|switching|change|changing|move|moving", "express"),
    "address": ("an address change", "(?!)", "(?!)", "changed|updated|corrected|amended",
                "change|changing|update|updating|correct|correcting|amend", "address"),
    "replacement": ("a replacement", "replaced", "replace|replacing",
                    "sent|shipped|dispatched|arranged|ordered|approved|issued",
                    "send|sending|ship|shipping|dispatch|arrange|arranging|order|ordering", "replacement"),
    "return_label": ("a return label", "(?!)", "(?!)", "sent|emailed|issued|attached|created",
                     "send|sending|email|emailing|issue|issuing", "label"),
    "cancel": ("a cancellation", "cancelled|canceled", "cancel|cancelling|canceling",
               "processed|completed|approved|confirmed", "process|processing|complete|confirm", "cancellation"),
}
_ADV = r"(?:(?:just|already|now|also|gladly|happily|successfully|gone ahead and|be)\s+)*"
_DONE = rf"\b(?:we|i)(?:'ve|\s+have)?\s+{_ADV}"
_BEEN = rf"\b(?:(?:has|have)\s+{_ADV}been|was|is\s+now|are\s+now)\s+{_ADV}"
_WILL = rf"\b(?:we|i)(?:'ll|\s+will|'re\s+going\s+to|\s+are\s+going\s+to|'re|\s+are)\s+{_ADV}"
_GAP = r"(?:(?!\s+(?:and|but|instead|so)\b)[^.,;:]){0,50}?"      # stay inside the clause
_CONDITION = re.compile(r"\b(?:once|if|when|until|unless|whether|after|before|as soon as)\b", re.IGNORECASE)


def _compile(kind: str) -> tuple[re.Pattern, re.Pattern]:
    _, verb, base, generic, generic_base, noun = _KINDS[kind]
    done = "|".join([
        rf"{_DONE}(?:{verb})\b", rf"{_BEEN}(?:{verb})\b",
        rf"{_DONE}(?:{generic})\b{_GAP}\b{noun}",
        rf"\b{noun}{_GAP}\s(?:(?:has|have)\s+{_ADV}been|was|is\s+now)\s+(?:{generic})\b",
        *([rf"\b{noun}{_GAP}\s(?:is|are)\s+(?:now\s+|already\s+)?on\s+(?:its|the|their)\s+way\b"]
          if kind in ("refund", "replacement", "return_label") else [])])
    promise = "|".join([
        rf"{_WILL}(?:{base})\b", rf"{_WILL}(?:{generic_base})\b{_GAP}\b{noun}",
        rf"\byou(?:'ll|\s+will)\s+(?:get|receive|have|be\s+given)\b{_GAP}\b{noun}",
        *([r"\byou(?:'ll|\s+will)\s+be\s+(?:refunded|reimbursed|credited)\b"] if kind == "refund" else [])])
    return re.compile(done, re.IGNORECASE), re.compile(promise, re.IGNORECASE)


_CLAIMS = {k: _compile(k) for k in _KINDS}
_QUALIFIES = {k: re.compile(
    rf"\b(?:you|it|this|that|order|your(?:\s+[\w-]+){{1,4}}?)\s+(?:also\s+|now\s+|still\s+)?"
    rf"(?:qualif(?:y|ies)|(?:is|are)\s+eligible)\s+for\s+(?:an?\s+)?(?:(?:full|free|partial)\s+)*{noun}",
    re.IGNORECASE) for k, noun in (("refund", "refund"), ("replacement", "replacement"), ("express", "express"))}
_ARRIVE_RE = re.compile(r"\b(?:arriv\w*|deliver(?:ed|y(?!\s+address))|be\s+with\s+you|reach(?:es)?\s+you|"
                        r"get\s+(?:to\s+you|there))\b", re.IGNORECASE)
_NOT_A_CLAIM = re.compile(r"\b(?:need\w*|want\w*|ask\w*|request\w*|hop(?:e|ing)|like|if|whether|not|cannot|unable|"
                          r"ensure|make\s+sure|refund\w*)\b|n't\b", re.IGNORECASE)
_DAY = (rf"(?:(?P<wd>{dates.WEEKDAY})\b[,\s]*)?(?P<md>(?:{dates.MONTH})\.?\s+\d{{1,2}}|\d{{1,2}}(?:st|nd|rd|th)?\s+"
        rf"(?:of\s+)?(?:{dates.MONTH})|\d{{1,2}}/\d{{1,2}})\b")
_WHEN_RE = re.compile(rf"\b(?:{_DAY}|(?P<day>{dates.WEEKDAY}|tomorrow|today|tonight)\b|"
                      rf"(?P<nth>\d{{1,2}})(?:st|nd|rd|th)\b)", re.IGNORECASE)


def _money(text: str) -> set[str]:
    return {f"{float(m.replace(',', '')):.2f}" for m in _MONEY_RE.findall(text)}


@dataclass
class Records:
    """What is true for one customer right now, for checking a reply."""
    today: date
    money: set[str] = field(default_factory=set)
    days: set[tuple[int, int]] = field(default_factory=set)
    deliveries: set[date] = field(default_factory=set)
    done: dict[str, set[str]] = field(default_factory=dict)      # kind -> order numbers it was done for
    refunded: set[str] = field(default_factory=set)              # amounts
    orders: set[str] = field(default_factory=set)                # every order number on the account


def records_for(conn: sqlite3.Connection, customer: dict | None, today: date, context: str,
                suggestions: list[dict]) -> Records:
    """Built in code from the store. `context` is what the model was given (the email and memory);
    suggestions still open or approved add the dates and amounts on their cards."""
    live = [s for s in suggestions if s["status"] in ("pending", "approved")]
    known = [context] + [f"{s['card']} {s.get('fact') or ''}" for s in live]
    known += [json.dumps(CustomerScope.lookup_policy(t).data) for t in POLICY_TOPICS]
    r = Records(today)
    if customer:
        scope, cid = CustomerScope(customer), customer["id"]
        orders = conn.execute("SELECT * FROM orders WHERE customer_id = ?", (cid,)).fetchall()
        r.orders = {o["number"] for o in orders}
        known += [json.dumps(scope.get_order(o["number"]).data) for o in orders]
        known.append(json.dumps(scope.get_payments().data))

        def did(kind: str, *numbers: str | None) -> None:
            r.done.setdefault(kind, set()).update(n for n in numbers if n)

        for o in orders:
            for key in ("expected_delivery", "delivered_at", "dispatch_by"):
                if o[key]:
                    r.deliveries.add(datetime.fromisoformat(o[key]).date())
            if o["status"] == "cancelled":
                did("cancel", o["number"])
            if o["replacement_for"]:
                did("replacement", o["number"], o["replacement_for"])
        for p in conn.execute("SELECT * FROM payments WHERE customer_id = ? AND status = 'refunded'", (cid,)):
            did("refund", p["order_number"])
            r.refunded.add(f"{p['amount_cents'] / 100:.2f}")
        for a in conn.execute("SELECT kind, order_number, summary FROM actions WHERE customer_id = ?", (cid,)):
            did("refund" if a["kind"] == "return_refund" else a["kind"], a["order_number"])
            if "return label" in a["summary"].lower():
                did("return_label", a["order_number"])
    for s in live:
        if s["kind"] == "express":                  # "... would arrive by <new date> instead of ..."
            m = _WHEN_RE.search(s["card"].split("arrive by", 1)[-1])
            r.deliveries |= dates.upcoming(m.group(0), today) if m and m.group("md") else set()
    text = "\n".join(known)
    r.money = _money(text)
    r.days = dates.month_days(text) | {(today.month, today.day)}
    return r


def _arrival_ok(m: re.Match, r: Records) -> bool:
    if m.group("md"):
        days = dates.month_days(m.group("md"))
        hits = [d for d in r.deliveries if (d.month, d.day) in days]
        wd = m.group("wd")
        return any(not wd or d.weekday() == dates.WEEKDAYS[wd.lower()] for d in hits)
    if m.group("nth"):
        return any(d.day == int(m.group("nth")) for d in r.deliveries)
    word = m.group("day").lower()
    if word in dates.WEEKDAYS:
        return any(d.weekday() == dates.WEEKDAYS[word] for d in r.deliveries)
    return r.today + timedelta(days=word == "tomorrow") in r.deliveries


def problems(reply: str, r: Records) -> list[str]:
    """Plain sentences, for the person and for the one correction. Empty when nothing stands out."""
    out: list[str] = []
    text = reply.translate(_PLAIN)
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        numbers = {n.upper() for n in _ORDER_RE.findall(sentence)}
        amounts = _money(sentence)
        for kind, (done_re, promise_re) in _CLAIMS.items():
            name, orders = _KINDS[kind][0], r.done.get(kind)
            backed = orders is not None and (not numbers or bool(numbers & orders))
            if kind == "refund" and backed and amounts:
                backed = bool(amounts & r.refunded)
            if backed:
                continue
            m = done_re.search(sentence)
            # "once we've refunded you" says nothing was done; "After checking, we've refunded you" does.
            if m and not _CONDITION.search(re.split(r"[,;]", sentence[:m.start()])[-1]):
                out.append(f"It says {name} has been made, but our records don't show it." if kind != "return_label"
                           else "It says a return label has been sent, but our records don't show it.")
                continue
            m = promise_re.search(sentence)
            if m and not _CONDITION.search(sentence[:m.start()]):
                out.append(f"It promises {name}, which hasn't been approved.")
                continue
            m = _QUALIFIES[kind].search(sentence) if kind in _QUALIFIES else None
            if m and not _CONDITION.search(sentence[:m.start()]):
                out.append(f"It tells the customer they qualify for {name}, which hasn't been approved.")
        out += [f"It mentions order {n}, which isn't on this customer's account." for n in sorted(numbers - r.orders)]
        arrive = _ARRIVE_RE.search(sentence)
        when = _WHEN_RE.search(sentence, arrive.end(), arrive.end() + 60) if arrive else None
        if when and not _NOT_A_CLAIM.search(sentence) and not _arrival_ok(when, r):
            out.append(f"It gives a delivery date (\"{when.group(0)}\") that doesn't match our records.")
        out += [f"${a} isn't in this customer's records or our policy." for a in sorted(amounts - r.money)]
        if not when:
            for rx in dates.DATE_RES:
                for m in rx.finditer(sentence):
                    md = next(iter(dates.month_days(m.group(0))), None)
                    if md and 1 <= md[0] <= 12 and 1 <= md[1] <= 31 and md not in r.days:
                        out.append(f"The date \"{m.group(0)}\" isn't in this customer's records.")
    return list(dict.fromkeys(out))


_MENTION = {"refund": "refund", "express": "express", "address": "address", "replacement": "replacement",
            "return_label": "label", "cancel": "cancel"}


def states(reply: str, kind: str, fact: str) -> bool:
    """Does the reply say what was just done: the action, and every amount and date in the fact?"""
    text = reply.translate(_PLAIN)
    return (_MENTION.get(kind, "") in text.lower() and _money(fact) <= _money(text)
            and dates.month_days(fact) <= dates.month_days(text))
