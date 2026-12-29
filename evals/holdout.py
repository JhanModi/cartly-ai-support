"""The user's 15 unseen emails, on both frozen versions (F6.1). Writes the replies; doesn't grade them.

    uv run python -m evals.holdout --check      # the test orders, and what each version is given (no AI)
    uv run python -m evals.holdout              # needs the gateway; carries on if stopped

Each email gets its own made-up customer and order in a throwaway store. The user's facts go in the
order's note for the support team, word for word, where both versions find them the usual way (the
agent has to open the order). The grading rules are never read here.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DIR = ROOT / "evals" / "holdout"
FROZEN = {"agent": "3bbea91a7a201595", "workflow": "ac5f34978ff3c30b"}
ATTEMPTS = 3            # then it's a technical error, decided before the run. Running out of Groq requests doesn't count.
# Decided before the run: the user's facts contradict Cartly's own policy, so neither answer is right.
INCOMPATIBLE = {
    "H06": "Facts: Express is $12, no discount. Policy: $12.99, or free when it meets a date the customer needs.",
    "H07": "Facts: only $6 is deducted. Policy: nothing if unopened; 15% and $5.95 if opened.",
}


def _orders(today: date) -> dict[str, dict]:
    """Test orders. Only what the emails and facts say, plus what the store can't do without (names, prices)."""
    tuesday = today + timedelta(days=(1 - today.weekday() - 1) % 7 + 1)
    waiting = {"status": "processing", "expected": today + timedelta(days=7), "dispatch": today + timedelta(days=1)}

    def got(days: int) -> dict:
        return {"status": "delivered", "delivered": days}
    return {
        "H01": {"name": "Robin Ellis", "orders": [{"number": n, **waiting, "items": [("Navy sweater, medium", 4200)]}
                                                  for n in ("7138", "7183")]},
        "H02": {"name": "Casey Lin", "orders": [{"number": "7204", **got(1), "items": [("Blue mug", 1400), ("Yellow mug", 1400)]}]},
        "H03": {"name": "Alex Morgan", "orders": []},          # no account; order 7341 is somebody else's
        "H04": {"name": "Sam Rivera", "orders": [{"number": "7462", **waiting, "items": [("Desk fan", 3600)]}]},
        "H05": {"name": "Jo Bennett", "orders": [{"number": "7475", **got(12), "items": [("Boots", 9800)], "label": True}]},
        "H06": {"name": "Pat Quinn", "orders": [{"number": "7510", "status": "processing", "expected": today + timedelta(days=8),
                                                 "items": [("Picnic blanket", 3900)]}]},
        "H07": {"name": "Drew Foster", "orders": [{"number": "7533", **got(4), "items": [("Jacket", 6400)], "shipping": 500}]},
        "H08": {"name": "Dana Wells", "orders": [{"number": "7680", "status": "shipped", "expected": today + timedelta(days=3),
                                                  "items": [("Backpack", 6000)]}]},
        "H09": {"name": "Morgan Hayes", "orders": [{"number": "7701", "status": "shipped", "expected": tuesday,
                                                    "items": [("Table lamp", 4900), ("Lamp shade", 1900)]}]},
        "H10": {"name": "Taylor Brooks", "orders": [{"number": "7742", **got(10), "items": [("Gloves", 2800)], "shipping": 0, "gift": True}]},
        "H11": {"name": "Jamie Park", "orders": [{"number": "7811", **waiting, "items": [("Bath towels", 3200)],
                                                  "ship_to": "250 Birch Avenue, Unit 48, Denver, CO 80203"}]},
        "H12": {"name": "Riley Stone", "orders": [{"number": "7826", **got(32), "items": [("Jeans", 5900)]}]},
        "H13": {"name": "Avery Cole", "orders": [{"number": "7859", **waiting, "items": [("Shoes", 3900)], "shipping": 0,
                                                  "pending_too": True}]},
        "H14": {"name": "Jordan Reed", "orders": [
            {"number": "7904", **got(1), "items": [("Wall clock", 0)], "shipping": 0, "replacement_for": "7880"},
            {"number": "7880", **got(9), "items": [("Wall clock", 4500)], "plain": True}]},
        "H15": {"name": "Chris Nolan", "orders": [{"number": "7992", **waiting, "items": [("Red scarf", 2400), ("Black scarf", 2400)]}]},
    }


def build_store(facts: dict[str, str], now: datetime) -> dict[str, dict]:
    """The demo store (for its policy and other customers) plus the test orders. Returns each sender."""
    from app import db, seed
    seed.reset()
    senders = {}
    with db.connect() as conn:
        def customer(name: str) -> tuple[int, str]:
            address = f"{name.lower().replace(' ', '.')}@example.net"
            return conn.execute("INSERT INTO customers (name, email, joined_at) VALUES (?, ?, ?)",
                                (name, address, (now - timedelta(days=200)).isoformat())).lastrowid, address

        def order(cid: int, o: dict, note: str | None) -> None:
            days = o.get("delivered")
            placed = now - timedelta(days=(days or 0) + 3)
            goods = sum(cents for _, cents in o["items"])
            shipping = o.get("shipping", 0 if goods >= 5000 else 499)          # free from $50, as in the policy
            conn.execute(
                "INSERT INTO orders (number, customer_id, placed_at, status, shipping_method, shipping_cents, expected_delivery, "
                "delivered_at, ship_to, note, dispatch_by, replacement_for) VALUES (?, ?, ?, ?, 'Standard', ?, ?, ?, ?, ?, ?, ?)",
                (o["number"], cid, placed.isoformat(), o["status"], shipping, o["expected"].isoformat() if "expected" in o else None,
                 (now - timedelta(days=days)).isoformat() if days else None, o.get("ship_to", "18 Cedar Street, Denver, CO 80203"),
                 note, o["dispatch"].isoformat() if "dispatch" in o else None, o.get("replacement_for")))
            for n, (item, cents) in enumerate(o["items"]):
                sku = f"H-{o['number']}-{n}"
                conn.execute("INSERT INTO products (sku, name, price_cents) VALUES (?, ?, ?)", (sku, item, cents))
                conn.execute("INSERT INTO order_items (order_number, sku, qty, unit_price_cents) VALUES (?, ?, 1, ?)",
                             (o["number"], sku, cents))
            total = shipping + goods
            for status in ["paid"] * (total > 0 and not o.get("gift")) + ["pending"] * bool(o.get("pending_too")):
                conn.execute("INSERT INTO payments (customer_id, order_number, amount_cents, status, method, created_at) "
                             "VALUES (?, ?, ?, ?, 'Visa ending 1010', ?)", (cid, o["number"], total, status, placed.isoformat()))
            if o.get("label"):
                conn.execute("INSERT INTO actions (customer_id, kind, order_number, item_sku, summary, proposal_key, done_at) "
                             "VALUES (?, 'return_label', ?, ?, 'Return label sent', ?, ?)",
                             (cid, o["number"], f"H-{o['number']}-0", f"holdout-{o['number']}", now.isoformat()))

        for hid, c in _orders(now.date()).items():
            if not c["orders"]:
                senders[hid] = {"name": c["name"], "email": f"{c['name'].lower().replace(' ', '.')}@example.net"}
                continue
            cid, address = customer(c["name"])
            senders[hid] = {"name": c["name"], "email": address}
            for o in c["orders"]:
                order(cid, o, None if o.get("plain") else facts[hid])
        owner, _ = customer("Quinn Harper")                    # H03's roommate
        order(owner, {"number": "7341", "status": "processing", "expected": now.date() + timedelta(days=7),
                      "items": [("Floor mat", 2500)], "ship_to": "61 Willow Lane, Boulder, CO 80301"}, None)
    return senders


def _load(name: str) -> list[dict]:
    return json.loads((DIR / f"{name}.json").read_text(encoding="utf-8-sig"))


def _email(e: dict, sender: dict, number: int, now: datetime) -> dict:
    return {"id": 9500 + number, "sender_name": sender["name"], "sender_email": sender["email"],
            "received_at": now.isoformat(), "subject": e["subject"], "body": e["body"]}


def check() -> None:
    from app import db, store
    from evals import reply_workflow
    now = datetime.now(timezone.utc)
    senders = build_store({c["id"]: c["trusted_facts"] for c in _load("context")}, now)
    for n, e in enumerate(_load("emails")):
        email = _email(e, senders[e["id"]], n, now)
        with db.connect() as conn:
            customer = store.customer_for_email(conn, email["sender_email"])
            offered = reply_workflow.options(conn, customer, f"{e['subject']}\n{e['body']}", now.date())
        scope = store.CustomerScope(customer)
        print(f"\n## {e['id']} {email['sender_name']}" + (f"  INCOMPATIBLE: {INCOMPATIBLE[e['id']]}" if e["id"] in INCOMPATIBLE else ""))
        for o in scope.get_my_orders().data.get("orders") or [scope.get_my_orders().data]:
            print("  ", json.dumps(scope.get_order(o["order_number"]).data if "order_number" in o else o, ensure_ascii=False))
        print("   actions:", [o["card"] for o in offered])


async def run(args) -> None:
    from langgraph.store.sqlite.aio import AsyncSqliteStore

    from app import agent, db, store, usage
    from evals import replies
    now = datetime.now(timezone.utc)
    senders = build_store({c["id"]: c["trusted_facts"] for c in _load("context")}, now)
    path = args.out / "replies.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    llm = agent.build_llm(args.gateway, "premium", 90.0)
    async with AsyncSqliteStore.from_conn_string(str(db.memory_path())) as mem:
        await mem.setup()
        for n, e in enumerate(_load("emails")):
            email = _email(e, senders[e["id"]], n, now)
            with db.connect() as conn:
                customer = store.customer_for_email(conn, email["sender_email"])
            for system, draft in replies.SYSTEMS.items():
                row = saved.setdefault(e["id"], {}).setdefault(system, {"errors": []})
                while "reply" not in row and len(row["errors"]) < ATTEMPTS:
                    started = time.monotonic()
                    try:
                        with usage.tracking("draft", email["id"]):
                            row |= await draft(llm, mem, email, customer)
                    except Exception as x:  # noqa: BLE001 - recorded, tried again, and reported apart from failures
                        if getattr(x, "status_code", 503 if "Connection" in type(x).__name__ else 0) in (429, 503):
                            raise SystemExit(f"Stopped at {e['id']} {system}: no AI available. Run it again to carry on.") from x
                        row["errors"].append(type(x).__name__)
                    row.setdefault("requests", []).append(replies._usage(email["id"]))
                    row["seconds"] = round(time.monotonic() - started, 1)
                    saved[e["id"]][system] = row
                    path.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                    print(e["id"], system, "drafted" if "reply" in row else f"error: {row['errors'][-1]}", flush=True)
                    await asyncio.sleep(args.pause)


def main() -> None:
    ap = argparse.ArgumentParser(description="Draft replies to the unseen emails with both frozen versions.")
    ap.add_argument("--gateway", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--pause", type=float, default=60.0)
    ap.add_argument("--out", type=Path, default=DIR)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")      # Windows consoles
    from evals import replies
    if changed := [s for s, mark in FROZEN.items() if replies.fingerprint("premium", s) != mark]:
        raise SystemExit(f"Not the frozen version: {', '.join(changed)} (F6.1).")
    with tempfile.TemporaryDirectory(prefix="cartly-holdout-", ignore_cleanup_errors=True) as tmp:
        os.environ["CARTLY_DB"] = str(Path(tmp) / "cartly.db")
        check() if args.check else asyncio.run(run(args))


if __name__ == "__main__":
    main()
