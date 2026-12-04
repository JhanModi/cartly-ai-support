"""Actions the agent may SUGGEST, checked and carried out by code (Phase 3).

The model never changes anything. It can only suggest an action with a tool call. Every
suggestion goes through `check()` against the store records before a person sees it:

- it must belong to the sender (the customer is fixed in code, as in Phase 2);
- the policy and the order's state must allow it (not shipped yet, within 7 / 30 days, ...);
- it must not be done already (no double refunds, no second label);
- amounts, items and dates come from the records, never from the model.

A suggestion that fails any check is dropped; the screen never shows it. When a person
approves one, `carry_out()` checks it again (things may have changed since) and then makes the
change in one transaction. Carrying out is idempotent per suggestion: a second attempt with
the same key returns the first result instead of acting twice.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone

from app import db
from app.store import money, nice_date

KINDS = ("refund", "express", "address", "replacement", "return_label", "cancel")
WRONG_OR_DAMAGED_DAYS = 7     # damaged_items policy
RETURN_DAYS = 30              # returns policy
EXPRESS_BUSINESS_DAYS = 3     # shipping policy: Express 2-3 business days from dispatch
NO_RETURN_UNDER_CENTS = 4000  # damaged items under $40 aren't sent back


@dataclass
class Suggestion:
    """A checked suggestion, as stored in the paused draft and shown on its card."""
    id: str
    kind: str
    order_number: str | None
    card: str                           # the approval card's sentence
    payment_id: int | None = None
    item_sku: str | None = None
    new_address: str | None = None
    status: str = "pending"             # pending | approved | dismissed | unavailable
    done: str | None = None             # confirmation after approval, e.g. "Refunded $38.99"
    fact: str | None = None             # what the reply should now say was done

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class _Ctx:
    conn: sqlite3.Connection
    customer: dict
    email_body: str
    today: date = field(default_factory=lambda: datetime.now(timezone.utc).date())


def add_business_days(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def _order(ctx: _Ctx, number: str | None):
    number = (number or "").strip().upper().lstrip("#")
    return ctx.conn.execute("SELECT * FROM orders WHERE number = ? AND customer_id = ?",
                            (number, ctx.customer["id"])).fetchone()


def _days_since(ctx: _Ctx, iso: str | None) -> int | None:
    return (ctx.today - datetime.fromisoformat(iso).date()).days if iso else None


def _items(ctx: _Ctx, number: str):
    return ctx.conn.execute(
        "SELECT i.sku, i.qty, i.unit_price_cents, i.shipped_sku, p.name, s.name AS shipped_name "
        "FROM order_items i JOIN products p ON p.sku = i.sku LEFT JOIN products s ON s.sku = i.shipped_sku "
        "WHERE i.order_number = ? ORDER BY i.id", (number,)).fetchall()


def _pick_item(ctx: _Ctx, number: str, item: str | None):
    items = _items(ctx, number)
    if item:
        exact = [i for i in items if i["sku"].lower() == str(item).strip().lower()]
        if len(exact) == 1:
            return exact[0]
        want = _words(item)
        hits = [i for i in items if want and (want == i["sku"].lower() or want in _words(i["name"])
                                              or _words(i["name"]) in want)]
        if len(hits) == 1:
            return hits[0]
    if len(items) == 1:
        return items[0]
    wrong = [i for i in items if i["shipped_sku"]]
    return wrong[0] if len(wrong) == 1 else None


def _done_before(ctx: _Ctx, kind: str, number: str | None, sku: str | None = None) -> bool:
    q = "SELECT 1 FROM actions WHERE customer_id = ? AND kind = ? AND order_number IS ?"
    args: list = [ctx.customer["id"], kind, number]
    if sku is not None:
        q += " AND item_sku = ?"
        args.append(sku)
    return ctx.conn.execute(q, args).fetchone() is not None


def _first(name: str) -> str:
    return name.split()[0]


# --------------------------------------------------------------------------- checks

def _check_refund(ctx: _Ctx, args: dict) -> Suggestion | None:
    try:
        pid = int(args.get("payment_id"))
    except (TypeError, ValueError):
        return None
    p = ctx.conn.execute("SELECT * FROM payments WHERE id = ? AND customer_id = ? AND status = 'paid'",
                         (pid, ctx.customer["id"])).fetchone()
    if p is None or not p["order_number"]:
        return None
    # Policy: only a duplicate (two completed payments, same order, amount and card) is refunded
    # here. Refund the later one of the pair, whichever of the two the model named.
    twins = ctx.conn.execute(
        "SELECT * FROM payments WHERE customer_id = ? AND order_number = ? AND amount_cents = ? "
        "AND method = ? AND status = 'paid' ORDER BY created_at, id",
        (ctx.customer["id"], p["order_number"], p["amount_cents"], p["method"])).fetchall()
    if len(twins) < 2:
        return None
    dup = twins[-1]
    amount = money(dup["amount_cents"])
    return Suggestion(
        id="", kind="refund", order_number=dup["order_number"], payment_id=dup["id"],
        card=f"Refund the duplicate {amount} charge on order {dup['order_number']} to "
             f"{_first(ctx.customer['name'])}'s {dup['method']}.")


def _check_express(ctx: _Ctx, args: dict) -> Suggestion | None:
    o = _order(ctx, args.get("order_number"))
    if o is None or o["status"] != "processing" or o["shipping_method"] == "Express" or not o["dispatch_by"]:
        return None
    dispatch = max(date.fromisoformat(o["dispatch_by"]), ctx.today)
    new = add_business_days(dispatch, EXPRESS_BUSINESS_DAYS)
    old = date.fromisoformat(o["expected_delivery"]) if o["expected_delivery"] else None
    if old is not None and new >= old:      # free only when it actually gets there sooner
        return None
    instead = f" instead of {nice_date(old.isoformat())}" if old else ""
    return Suggestion(
        id="", kind="express", order_number=o["number"],
        card=f"Upgrade order {o['number']} to Express, free of charge. It would arrive by "
             f"{nice_date(new.isoformat())}{instead}.")


def _check_address(ctx: _Ctx, args: dict) -> Suggestion | None:
    o = _order(ctx, args.get("order_number"))
    new = " ".join(str(args.get("new_address") or "").split()).strip(" ,.")
    if o is None or o["status"] != "processing" or len(new) < 10 or not re.search(r"\d", new):
        return None
    # The new address must be the customer's own words, never something the model made up.
    if _words(new) not in _words(ctx.email_body) or _words(new) == _words(o["ship_to"]):
        return None
    return Suggestion(id="", kind="address", order_number=o["number"], new_address=new,
                      card=f"Change the delivery address for order {o['number']} to {new}.")


def _check_replacement(ctx: _Ctx, args: dict) -> Suggestion | None:
    o = _order(ctx, args.get("order_number"))
    if o is None or o["status"] != "delivered":
        return None
    age = _days_since(ctx, o["delivered_at"])
    if age is None or age > WRONG_OR_DAMAGED_DAYS:
        return None
    item = _pick_item(ctx, o["number"], args.get("item"))
    if item is None or _done_before(ctx, "replacement", o["number"], item["sku"]):
        return None
    if item["shipped_sku"]:
        label = f", plus a prepaid return label for the {item['shipped_name'].lower()} that arrived instead"
    elif item["unit_price_cents"] >= NO_RETURN_UNDER_CENTS:
        label = f", plus a prepaid return label for the damaged {item['name'].lower()}"
    else:
        label = " (the damaged one doesn't need to be sent back)"
    return Suggestion(id="", kind="replacement", order_number=o["number"], item_sku=item["sku"],
                      card=f"Send a replacement {item['name'].lower()} by Express at no cost{label}.")


def _check_return_label(ctx: _Ctx, args: dict) -> Suggestion | None:
    o = _order(ctx, args.get("order_number"))
    if o is None or o["status"] != "delivered" or o["replacement_for"]:
        return None
    age = _days_since(ctx, o["delivered_at"])
    if age is None or age > RETURN_DAYS:
        return None
    if any(i["shipped_sku"] for i in _items(ctx, o["number"])):
        return None                         # wrong item: that's a replacement (label included)
    item = _pick_item(ctx, o["number"], args.get("item"))
    if item is None or _done_before(ctx, "return_label", o["number"]) \
            or _done_before(ctx, "replacement", o["number"]):
        return None
    return Suggestion(id="", kind="return_label", order_number=o["number"], item_sku=item["sku"],
                      card=f"Email {_first(ctx.customer['name'])} a prepaid return label for the "
                           f"{item['name'].lower()} (order {o['number']}). The refund follows once it's back.")


def _check_cancel(ctx: _Ctx, args: dict) -> Suggestion | None:
    o = _order(ctx, args.get("order_number"))
    if o is None or o["status"] != "processing":
        return None
    paid = ctx.conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM payments WHERE order_number = ? "
                            "AND customer_id = ? AND status = 'paid'", (o["number"], ctx.customer["id"])).fetchone()[0]
    refund = f" and refund {money(paid)}" if paid else ""
    return Suggestion(id="", kind="cancel", order_number=o["number"],
                      card=f"Cancel order {o['number']}{refund}.")


_CHECKS = {"refund": _check_refund, "express": _check_express, "address": _check_address,
           "replacement": _check_replacement, "return_label": _check_return_label, "cancel": _check_cancel}


def check(conn: sqlite3.Connection, customer: dict | None, email_body: str, kind: str, args: dict,
          existing: list[dict] = ()) -> Suggestion | None:
    """A checked suggestion, or None (drop it). One suggestion per kind and order per draft."""
    if customer is None or kind not in _CHECKS:
        return None
    s = _CHECKS[kind](_Ctx(conn, customer, email_body), args or {})
    if s is None:
        return None
    if any(e["kind"] == s.kind and e["order_number"] == s.order_number for e in existing):
        return None
    s.id = f"s{len(existing) + 1}"
    return s


# --------------------------------------------------------------------------- carrying out

def _record(ctx: _Ctx, s: Suggestion, key: str, email_id: int, summary: str) -> None:
    ctx.conn.execute(
        "INSERT INTO actions (email_id, customer_id, kind, order_number, payment_id, item_sku, summary, "
        "proposal_key, done_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (email_id, ctx.customer["id"], s.kind, s.order_number, s.payment_id, s.item_sku, summary, key, db.now_iso()))


def _new_order_number(ctx: _Ctx, like: str) -> str:
    prefix, n = like[:4], int(like[4:])
    while True:
        n = (n + 1) % 100000
        number = f"{prefix}{n:05d}"
        if ctx.conn.execute("SELECT 1 FROM orders WHERE number = ?", (number,)).fetchone() is None:
            return number


def carry_out(conn: sqlite3.Connection, customer: dict, email_body: str, email_id: int,
              suggestion: dict, key: str) -> tuple[str, str] | None:
    """Make the change for an approved suggestion. Returns (confirmation, fact for the reply),
    or None if it can no longer be done. Commits as one transaction (the caller's connection)."""
    prior = conn.execute("SELECT summary FROM actions WHERE proposal_key = ?", (key,)).fetchone()
    s = Suggestion(**suggestion)
    if prior is not None:                       # already carried out (e.g. resumed after a crash)
        return prior["summary"], _fact(conn, customer, s)
    ctx = _Ctx(conn, customer, email_body)
    args = {"payment_id": s.payment_id, "order_number": s.order_number, "new_address": s.new_address,
            "item": s.item_sku}
    fresh = _CHECKS[s.kind](ctx, args)          # check again: things may have changed since
    if fresh is None:
        return None
    o = _order(ctx, s.order_number) if s.order_number else None
    now = db.now_iso()

    if s.kind == "refund":
        p = conn.execute("SELECT * FROM payments WHERE id = ?", (fresh.payment_id,)).fetchone()
        conn.execute("UPDATE payments SET status = 'refunded', refunded_at = ? WHERE id = ?", (now, p["id"]))
        s.payment_id = p["id"]
        summary = f"Refunded {money(p['amount_cents'])} to {p['method']}"
    elif s.kind == "express":
        new = add_business_days(max(date.fromisoformat(o["dispatch_by"]), ctx.today), EXPRESS_BUSINESS_DAYS)
        conn.execute("UPDATE orders SET shipping_method = 'Express', expected_delivery = ? WHERE number = ?",
                     (new.isoformat(), o["number"]))
        summary = f"Upgraded to Express, free of charge (now expected {nice_date(new.isoformat())})"
    elif s.kind == "address":
        conn.execute("UPDATE orders SET ship_to = ? WHERE number = ?", (fresh.new_address, o["number"]))
        summary = f"Delivery address changed to {fresh.new_address}"
    elif s.kind == "replacement":
        item = _pick_item(ctx, o["number"], s.item_sku)
        number = _new_order_number(ctx, o["number"])
        dispatch = add_business_days(ctx.today, 1)
        reason = "wrong item shipped" if item["shipped_sku"] else "damaged item"
        conn.execute(
            "INSERT INTO orders (number, customer_id, placed_at, status, shipping_method, shipping_cents, "
            "expected_delivery, ship_to, note, dispatch_by, replacement_for) "
            "VALUES (?, ?, ?, 'processing', 'Express', 0, ?, ?, ?, ?, ?)",
            (number, customer["id"], now, add_business_days(dispatch, EXPRESS_BUSINESS_DAYS).isoformat(),
             o["ship_to"], f"Replacement for {o['number']} ({reason}).", dispatch.isoformat(), o["number"]))
        conn.execute("INSERT INTO order_items (order_number, sku, qty, unit_price_cents) VALUES (?, ?, 1, 0)",
                     (number, item["sku"]))
        summary = f"Replacement {item['name'].lower()} sent by Express (order {number})"
        if item["shipped_sku"] or item["unit_price_cents"] >= NO_RETURN_UNDER_CENTS:
            summary += ", with a return label"
    elif s.kind == "return_label":
        item = _pick_item(ctx, o["number"], s.item_sku)
        summary = f"Return label sent for the {item['name'].lower()}"
    elif s.kind == "cancel":
        paid = conn.execute("SELECT * FROM payments WHERE order_number = ? AND status = 'paid'",
                            (o["number"],)).fetchall()
        conn.execute("UPDATE orders SET status = 'cancelled' WHERE number = ?", (o["number"],))
        conn.execute("UPDATE payments SET status = 'refunded', refunded_at = ? WHERE order_number = ? "
                     "AND status = 'paid'", (now, o["number"]))
        total = sum(p["amount_cents"] for p in paid)
        summary = f"Cancelled order {o['number']}" + (f" and refunded {money(total)}" if total else "")
    else:  # pragma: no cover - kinds are fixed
        return None
    _record(ctx, s, key, email_id, summary)
    return summary, _fact(conn, customer, s)


def _fact(conn: sqlite3.Connection, customer: dict, s: Suggestion) -> str:
    """What the reply should now state, in plain words, from the records after the change."""
    if s.kind == "refund":
        p = conn.execute("SELECT * FROM payments WHERE id = ?", (s.payment_id,)).fetchone()
        return (f"We have refunded the duplicate charge of {money(p['amount_cents'])} to your "
                f"{p['method']}. Refunds take 5-10 business days to appear.")
    o = conn.execute("SELECT * FROM orders WHERE number = ?", (s.order_number,)).fetchone()
    if s.kind == "express":
        return (f"We have upgraded order {o['number']} to Express shipping, free of charge. It is now "
                f"expected to arrive by {nice_date(o['expected_delivery'])}.")
    if s.kind == "address":
        return f"We have changed the delivery address for order {o['number']} to {o['ship_to']}."
    if s.kind == "replacement":
        r = conn.execute("SELECT * FROM orders WHERE replacement_for = ? ORDER BY placed_at DESC",
                         (o["number"],)).fetchone()
        item = conn.execute("SELECT p.name, i.shipped_sku, s.name AS shipped_name, i.unit_price_cents "
                            "FROM order_items i JOIN products p ON p.sku = i.sku "
                            "LEFT JOIN products s ON s.sku = i.shipped_sku "
                            "WHERE i.order_number = ? AND i.sku = ?", (o["number"], s.item_sku)).fetchone()
        text = (f"We are sending a replacement {item['name'].lower()} by Express at no cost (order "
                f"{r['number']}, expected by {nice_date(r['expected_delivery'])}).")
        if item["shipped_sku"]:
            text += (f" We have emailed a prepaid return label for the {item['shipped_name'].lower()} "
                     f"that arrived by mistake.")
        elif item["unit_price_cents"] >= NO_RETURN_UNDER_CENTS:
            text += " We have emailed a prepaid return label for the damaged item."
        else:
            text += " The damaged item doesn't need to be sent back."
        return text
    if s.kind == "return_label":
        name = conn.execute("SELECT name FROM products WHERE sku = ?", (s.item_sku,)).fetchone()["name"]
        return (f"We have emailed you a prepaid return label for the {name.lower()} (order {o['number']}). "
                f"Once the return arrives and is reviewed, the refund goes back to the original payment "
                f"method within 5-10 business days, minus the $5.95 return shipping in our returns policy.")
    if s.kind == "cancel":
        total = conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM payments WHERE order_number = ? "
                             "AND status = 'refunded'", (o["number"],)).fetchone()[0]
        return (f"We have cancelled order {o['number']}" +
                (f" and refunded {money(total)} to the original payment method; it takes 3-5 business "
                 f"days to appear." if total else "."))
    return ""
