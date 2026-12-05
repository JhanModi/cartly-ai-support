"""Returns arriving (Phase 6): items a return label was sent for, until they're back and refunded.

Marking an item received records its condition and asks app/actions.py for a refund suggestion.
That check is the same kind as the AI's suggestions in Phase 3:
- the item had a return label;
- it's marked received;
- it hasn't been refunded before;
- the amount comes from the records and the returns policy text.
A person approves or dismisses the card. Approving goes through `actions.carry_out`, which checks
again and is idempotent (proposal key `return-<id>`). Replacement return labels aren't listed:
the customer already got a new item, so no refund is due.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

from app import actions, db
from app.store import nice_date

CONDITIONS = ("unopened", "opened")
SHOW_DONE_DAYS = 14


class ReturnProblem(Exception):
    def __init__(self, message: str, conflict: bool = False):
        super().__init__(message)
        self.conflict = conflict


def _row(conn: sqlite3.Connection, action_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT a.id AS action_id, a.email_id, a.customer_id, a.order_number, a.item_sku, a.done_at, "
        "c.name AS customer, c.email AS customer_email, p.name AS item, r.id AS return_id, r.condition, "
        "r.received_at, r.suggestion, r.status, r.done "
        "FROM actions a JOIN customers c ON c.id = a.customer_id JOIN products p ON p.sku = a.item_sku "
        "LEFT JOIN returns r ON r.action_id = a.id WHERE a.id = ? AND a.kind = 'return_label'",
        (action_id,)).fetchone()


def listing(conn: sqlite3.Connection) -> list[dict]:
    """On their way, waiting for a refund decision, and recently finished; newest label first."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=SHOW_DONE_DAYS)).isoformat()
    ids = [r[0] for r in conn.execute("SELECT id FROM actions WHERE kind = 'return_label' ORDER BY done_at DESC, id DESC")]
    out = []
    for action_id in ids:
        r = _row(conn, action_id)
        if r is None or (r["status"] in ("approved", "dismissed", "none") and (r["received_at"] or "") < cutoff):
            continue
        card = None
        if r["status"] == "pending" and r["suggestion"]:
            s = json.loads(r["suggestion"])
            card = {"text": s["card"]}
        if r["return_id"] is None:
            state = "on_the_way"
        else:
            state = {"pending": "decide", "approved": "refunded", "dismissed": "no_refund", "none": "no_refund"}[r["status"]]
        out.append({"id": r["action_id"], "customer": r["customer"], "item": r["item"], "order": r["order_number"],
                    "label_sent": nice_date(r["done_at"]), "state": state, "card": card,
                    "received": nice_date(r["received_at"]) if r["received_at"] else None,
                    "condition": r["condition"], "done": r["done"]})
    return out


def _customer(conn: sqlite3.Connection, customer_id: int) -> dict:
    return dict(conn.execute("SELECT id, name, email, joined_at FROM customers WHERE id = ?", (customer_id,)).fetchone())


def mark_received(conn: sqlite3.Connection, action_id: int, condition: str) -> None:
    if condition not in CONDITIONS:
        raise ReturnProblem("Please choose whether the item is unopened or opened.")
    r = _row(conn, action_id)
    if r is None:
        raise ReturnProblem("This return isn't on the list anymore. Please refresh the page.", conflict=True)
    if r["return_id"] is not None:
        raise ReturnProblem("This item has already been marked as received.", conflict=True)
    cur = conn.execute("INSERT INTO returns (action_id, condition, received_at, status) VALUES (?, ?, ?, 'pending')",
                       (action_id, condition, db.now_iso()))
    s = actions.check_return_refund(conn, _customer(conn, r["customer_id"]), cur.lastrowid)
    if s is None:
        conn.execute("UPDATE returns SET status = 'none', done = 'Received, no refund due' WHERE id = ?", (cur.lastrowid,))
    else:
        conn.execute("UPDATE returns SET suggestion = ? WHERE id = ?", (json.dumps(s.to_dict()), cur.lastrowid))


def decide(conn: sqlite3.Connection, action_id: int, decision: str) -> None:
    if decision not in ("approve", "dismiss"):
        raise ReturnProblem("That request didn't look right. Please refresh the page and try again.")
    r = _row(conn, action_id)
    if r is None or r["return_id"] is None or r["status"] != "pending" or not r["suggestion"]:
        raise ReturnProblem("This refund isn't waiting for a decision anymore. Please refresh the page.", conflict=True)
    if decision == "dismiss":
        conn.execute("UPDATE returns SET status = 'dismissed', done = 'Received, refund dismissed' WHERE id = ?",
                     (r["return_id"],))
        return
    customer = _customer(conn, r["customer_id"])
    email = conn.execute("SELECT body FROM emails WHERE id = ?", (r["email_id"],)).fetchone()
    result = actions.carry_out(conn, customer, email["body"] if email else "", r["email_id"],
                               json.loads(r["suggestion"]), key=f"return-{r['return_id']}")
    if result is None:
        conn.execute("UPDATE returns SET status = 'none', done = 'Received, refund no longer possible' WHERE id = ?",
                     (r["return_id"],))
        raise ReturnProblem("This refund can't be made anymore. Please refresh the page.", conflict=True)
    conn.execute("UPDATE returns SET status = 'approved', done = ? WHERE id = ?", (result[0], r["return_id"]))
