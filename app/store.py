"""Store records: the customer card for the screen, and lookups scoped to ONE customer.

`CustomerScope` is what the agent's tools run on. It is created in code from the email's
sender address; nothing the model writes can change which customer it reads. An order that
belongs to someone else gets exactly the same answer as an order that doesn't exist.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app import dates, db

STATUS_LABEL = {"processing": "Being prepared", "shipped": "On its way",
                "delivered": "Delivered", "cancelled": "Cancelled"}
POLICY_TOPICS = ("returns", "shipping", "student_discount", "gift_wrapping", "damaged_items",
                 "address_changes", "cancellations", "billing", "accounts")
POLICY_SOURCE = {"returns": "the returns policy", "shipping": "the shipping policy",
                 "student_discount": "the student discount rules", "gift_wrapping": "the gift wrapping policy",
                 "damaged_items": "the damaged items policy", "address_changes": "the address change policy",
                 "cancellations": "the cancellation policy", "billing": "the billing policy",
                 "accounts": "the account help guide"}
WRONG_OR_DAMAGED_DAYS = 7     # damaged_items policy
RETURN_DAYS = 30              # returns policy
EXPRESS_BUSINESS_DAYS = 3     # shipping policy: Express 2-3 business days from dispatch
NOT_ON_ACCOUNT = "There is no order with that number on this customer's account."


def money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def nice_date(value: str | None) -> str | None:
    """'2026-12-20' or an ISO timestamp -> 'Sun, Dec 20'."""
    if not value:
        return None
    d = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value).date()
    return f"{d:%a}, {d:%b} {d.day}"


def customer_for_email(conn: sqlite3.Connection, email: str) -> dict | None:
    r = conn.execute("SELECT id, name, email, joined_at FROM customers WHERE lower(email) = lower(?)",
                     (email,)).fetchone()
    return dict(r) if r else None


def paid_twins(conn: sqlite3.Connection, customer_id: int, order_number: str, amount_cents: int,
               method: str) -> list[sqlite3.Row]:
    """Completed payments for one order with the same amount and card, oldest first.
    Two or more is a duplicate charge (billing policy)."""
    return conn.execute(
        "SELECT * FROM payments WHERE customer_id = ? AND order_number = ? AND amount_cents = ? "
        "AND method = ? AND status = 'paid' ORDER BY created_at, id",
        (customer_id, order_number, amount_cents, method)).fetchall()


def _payment_lines(conn: sqlite3.Connection, customer_id: int, number: str) -> tuple[list[dict], str | None]:
    """The order's payments for the card, with a duplicate charge pulled out as one plain line."""
    pays = conn.execute("SELECT amount_cents, method, status FROM payments WHERE order_number = ? "
                        "ORDER BY created_at, id", (number,)).fetchall()
    twice, seen = None, set()
    for p in pays:
        if p["status"] == "paid" and (p["amount_cents"], p["method"]) not in seen:
            seen.add((p["amount_cents"], p["method"]))
            twins = paid_twins(conn, customer_id, number, p["amount_cents"], p["method"])
            if len(twins) >= 2 and twice is None:
                twice = (p["amount_cents"], p["method"], len(twins))
    lines = []
    for p in pays:
        if twice and p["status"] == "paid" and (p["amount_cents"], p["method"]) == twice[:2]:
            continue
        lines.append({"amount": money(p["amount_cents"]), "status": p["status"].capitalize()})
    if twice is None:
        return lines, None
    label = "Charged twice" if twice[2] == 2 else f"Charged {twice[2]} times"
    return lines, f"{label}: " + " + ".join([money(twice[0])] * twice[2])


def _items(conn: sqlite3.Connection, number: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT i.qty, i.unit_price_cents, p.name, s.name AS shipped_name FROM order_items i "
        "JOIN products p ON p.sku = i.sku LEFT JOIN products s ON s.sku = i.shipped_sku "
        "WHERE i.order_number = ? ORDER BY i.id", (number,)).fetchall()


def _item_summary(items: list[sqlite3.Row]) -> str:
    names = [f"{it['qty']} × {it['name']}" if it["qty"] > 1 else it["name"] for it in items]
    if len(names) <= 2:
        return " and ".join(names)
    return f"{names[0]} and {len(names) - 1} more items"


def _date_label(o: sqlite3.Row) -> str:
    if o["status"] == "delivered":
        return f"Delivered {nice_date(o['delivered_at'])}"
    if o["status"] == "cancelled":
        return "Cancelled"
    return f"Expected {nice_date(o['expected_delivery'])}" if o["expected_delivery"] else "Date to be confirmed"


def _card_notes(conn: sqlite3.Connection, o: sqlite3.Row) -> list[str]:
    notes = []
    if o["replacement_for"]:
        notes.append(f"Replacement for order {o['replacement_for']}")
    labels = conn.execute("SELECT kind, summary FROM actions WHERE order_number = ? AND "
                          "(kind = 'return_label' OR (kind = 'replacement' AND summary LIKE '%return label%'))",
                          (o["number"],)).fetchall()
    if labels:
        notes.append("Return label sent")
    return notes


def customer_card(conn: sqlite3.Connection, email: str) -> dict:
    """What the screen shows beside an email: friendly words, order numbers only."""
    c = customer_for_email(conn, email)
    if c is None:
        return {"known": False, "orders": []}
    orders = conn.execute("SELECT * FROM orders WHERE customer_id = ? ORDER BY placed_at DESC", (c["id"],)).fetchall()
    out = []
    for o in orders:
        payments, charged_twice = _payment_lines(conn, c["id"], o["number"])
        out.append({
            "number": o["number"], "items": _item_summary(_items(conn, o["number"])),
            "status": STATUS_LABEL[o["status"]], "status_key": o["status"], "date": _date_label(o),
            "shipping": o["shipping_method"],
            "payments": payments,
            "charged_twice": charged_twice,
            "address": o["ship_to"] if o["status"] == "processing" else None,
            "notes": _card_notes(conn, o),
        })
    return {
        "known": True,
        "name": c["name"],
        "customer_since": f"{datetime.fromisoformat(c['joined_at']):%B %Y}",
        "orders": out,
    }


@dataclass(frozen=True)
class Lookup:
    """A tool result for the model, plus a plain-words source label for the screen (or None)."""
    data: dict
    source: str | None


class CustomerScope:
    """Read-only lookups for one customer (None = the sender has no Cartly account)."""

    def __init__(self, customer: dict | None):
        self.customer = customer

    @property
    def _cid(self) -> int | None:
        return self.customer["id"] if self.customer else None

    def _no_account(self) -> Lookup:
        return Lookup({"result": "This sender has no Cartly account, so there are no orders or payments."}, None)

    def _order(self, conn: sqlite3.Connection, o: sqlite3.Row, detail: bool) -> dict:
        items = _items(conn, o["number"])
        out = {
            "order_number": o["number"],
            "placed": nice_date(o["placed_at"]),
            "status": STATUS_LABEL[o["status"]],
            "shipping": o["shipping_method"],
            "expected_delivery": nice_date(o["expected_delivery"]) if o["status"] in ("processing", "shipped") else None,
            "delivered": nice_date(o["delivered_at"]),
            "items": [{"item": it["name"], "quantity": it["qty"], "price_each": money(it["unit_price_cents"]),
                       **({"actually_shipped": it["shipped_name"]} if it["shipped_name"] else {})}
                      for it in items],
            "total": money(sum(it["qty"] * it["unit_price_cents"] for it in items) + o["shipping_cents"]),
        }
        out |= self._worked_out(conn, o)
        if detail:
            out["shipping_cost"] = money(o["shipping_cents"])
            out["delivery_address"] = o["ship_to"]
            if o["status"] == "processing" and o["dispatch_by"]:
                out["dispatch_date"] = nice_date(o["dispatch_by"])
            if o["replacement_for"]:
                out["replacement_for"] = o["replacement_for"]
            if o["note"]:
                out["note_for_support"] = o["note"]
        return {k: v for k, v in out.items() if v is not None}

    def _worked_out(self, conn: sqlite3.Connection, o: sqlite3.Row) -> dict:
        """What follows from the records and the policy. Models are poor at counting days and at noticing
        a duplicate payment, so code does it."""
        today, out = datetime.now(timezone.utc).date(), {}
        if o["status"] == "delivered":
            for key, days in (("return_deadline", RETURN_DAYS), ("damage_report_deadline", WRONG_OR_DAMAGED_DAYS)):
                last = datetime.fromisoformat(o["delivered_at"]).date() + timedelta(days=days)
                out[key] = f"{nice_date(last.isoformat())} ({'passed' if last < today else 'not passed'})"
        if o["status"] == "processing" and o["shipping_method"] != "Express" and o["dispatch_by"]:
            sent = max(date.fromisoformat(o["dispatch_by"]), today)
            out["delivery_if_upgraded_to_express"] = nice_date(
                dates.add_business_days(sent, EXPRESS_BUSINESS_DAYS).isoformat())
        twice = _payment_lines(conn, self._cid, o["number"])[1]
        if twice:
            out["payment_problem"] = twice
        return out

    def get_my_orders(self) -> Lookup:
        if self._cid is None:
            return self._no_account()
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM orders WHERE customer_id = ? ORDER BY placed_at DESC",
                                (self._cid,)).fetchall()
            orders = [self._order(conn, o, detail=False) for o in rows]
        first = self.customer["name"].split()[0]
        return Lookup({"orders": orders} if orders else {"orders": [], "result": "No orders on this account yet."},
                      f"{first}'s orders")

    def get_order(self, order_number: str) -> Lookup:
        if self._cid is None:
            return self._no_account()
        number = (order_number or "").strip().upper().lstrip("#")
        with db.connect() as conn:
            o = conn.execute("SELECT * FROM orders WHERE number = ? AND customer_id = ?",
                             (number, self._cid)).fetchone()
            if o is None:
                return Lookup({"result": NOT_ON_ACCOUNT}, None)
            return Lookup(self._order(conn, o, detail=True), f"order {o['number']}")

    def get_payments(self) -> Lookup:
        if self._cid is None:
            return self._no_account()
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM payments WHERE customer_id = ? ORDER BY created_at DESC",
                                (self._cid,)).fetchall()
        payments = [{"payment_id": p["id"], "date": nice_date(p["created_at"]), "time": f"{datetime.fromisoformat(p['created_at']):%H:%M:%S} UTC",
                     "amount": money(p["amount_cents"]), "status": p["status"], "card": p["method"],
                     "order_number": p["order_number"]} for p in rows]
        first = self.customer["name"].split()[0]
        return Lookup({"payments": payments}, f"{first}'s payments")

    @staticmethod
    def lookup_policy(topic: str) -> Lookup:
        key = (topic or "").strip().lower().replace(" ", "_").replace("-", "_")
        with db.connect() as conn:
            r = conn.execute("SELECT title, body FROM policies WHERE topic = ?", (key,)).fetchone()
        if r is None:
            return Lookup({"result": "Unknown topic.", "topics": list(POLICY_TOPICS)}, None)
        return Lookup({"policy": r["title"], "text": r["body"]}, POLICY_SOURCE.get(key, "the store policy"))
