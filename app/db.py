"""SQLite storage for the Cartly Support inbox (stdlib sqlite3, one connection per call)."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

DEFAULT_DB = Path(__file__).resolve().parent / "data" / "cartly.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
    id           INTEGER PRIMARY KEY,
    sender_name  TEXT NOT NULL,
    sender_email TEXT NOT NULL,
    subject      TEXT NOT NULL,
    body         TEXT NOT NULL,
    received_at  TEXT NOT NULL,              -- ISO 8601, UTC
    status       TEXT NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'done')),
    is_read      INTEGER NOT NULL DEFAULT 0,
    reply_body   TEXT,
    replied_at   TEXT,                       -- ISO 8601, UTC
    draft_thread TEXT,                       -- the paused draft's checkpoint thread (Phase 3)
    memory_pending INTEGER NOT NULL DEFAULT 0, -- sent, notes not written yet (Phase 4)
    -- Triage (Phase 5): pending -> done, or retry -> done/failed (at most two attempts).
    triage_state   TEXT NOT NULL DEFAULT 'pending' CHECK (triage_state IN ('pending', 'retry', 'done', 'failed')),
    team           TEXT,                     -- Billing / Shipping / Returns / General
    urgent         INTEGER,
    urgent_reason  TEXT,
    triage_summary TEXT,                     -- one line for staff
    -- Draft acceptance (Phase 6)
    ai_draft       TEXT,                     -- the AI's latest version as shown, before any edits
    drafts_made    INTEGER NOT NULL DEFAULT 0, -- first draft + regenerations
    edit_before    TEXT,                     -- largest edit level seen before an approval rewrite
    edit_similarity REAL,                    -- word similarity of sent text to ai_draft (0-1)
    edit_outcome   TEXT                      -- unchanged / light / heavy / no_draft
);

-- Every AI request Cartly made (Phase 6). Cost is computed when read (app/pricing.py).
CREATE TABLE IF NOT EXISTS ai_calls (
    id                INTEGER PRIMARY KEY,
    at                TEXT NOT NULL,         -- ISO 8601, UTC
    purpose           TEXT NOT NULL,         -- draft / triage / memory
    email_id          INTEGER,
    provider          TEXT,                  -- the gateway's x-gateway-provider
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    ok                INTEGER NOT NULL DEFAULT 1
);

-- Synthetic sample history (Phase 6): one aggregate row per day BEFORE the seed day.
CREATE TABLE IF NOT EXISTS daily_history (
    day            TEXT PRIMARY KEY,         -- YYYY-MM-DD, local time
    received       INTEGER NOT NULL,
    answered       INTEGER NOT NULL,
    reply_minutes  REAL NOT NULL,            -- total minutes from arrival to reply, answered emails
    urgent         INTEGER NOT NULL,
    teams          TEXT NOT NULL,            -- JSON {"Billing": n, ...}
    drafts         TEXT NOT NULL,            -- JSON {"unchanged": n, "light": n, "heavy": n, "no_draft": n, "regenerated": n}
    actions        TEXT NOT NULL,            -- JSON {"refunds": n, "refund_cents": n, "express": n, ...}
    tokens         TEXT NOT NULL             -- JSON {provider: [prompt, completion]}
);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Returned items (Phase 6): one row per return label once the item is marked received.
CREATE TABLE IF NOT EXISTS returns (
    id            INTEGER PRIMARY KEY,
    action_id     INTEGER NOT NULL UNIQUE REFERENCES actions(id),   -- the return label
    condition     TEXT NOT NULL CHECK (condition IN ('unopened', 'opened')),
    received_at   TEXT NOT NULL,
    suggestion    TEXT,                      -- the refund card (JSON), checked by app/actions.py
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'dismissed', 'none')),
    done          TEXT
);

-- Demo follow-ups (Phase 4): arrive once, a few seconds after the trigger email is answered.
CREATE TABLE IF NOT EXISTS followups (
    id                INTEGER PRIMARY KEY,
    trigger_email_id  INTEGER NOT NULL REFERENCES emails(id),
    sender_name       TEXT NOT NULL,
    sender_email      TEXT NOT NULL,
    subject           TEXT NOT NULL,
    body              TEXT NOT NULL,
    delivered         INTEGER NOT NULL DEFAULT 0
);

-- Store records (Phase 2). A sender is linked to a customer by email address.
CREATE TABLE IF NOT EXISTS customers (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    email      TEXT NOT NULL UNIQUE,
    joined_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
    sku          TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    price_cents  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    number             TEXT PRIMARY KEY,
    customer_id        INTEGER NOT NULL REFERENCES customers(id),
    placed_at          TEXT NOT NULL,          -- ISO 8601, UTC
    status             TEXT NOT NULL CHECK (status IN ('processing', 'shipped', 'delivered', 'cancelled')),
    shipping_method    TEXT NOT NULL,
    shipping_cents     INTEGER NOT NULL,
    expected_delivery  TEXT,                   -- YYYY-MM-DD
    delivered_at       TEXT,                   -- ISO 8601, UTC
    ship_to            TEXT NOT NULL,
    note               TEXT,                   -- for the support team, e.g. a back-order
    dispatch_by        TEXT,                   -- YYYY-MM-DD, orders not yet shipped
    replacement_for    TEXT                    -- order number this order replaces
);
CREATE TABLE IF NOT EXISTS order_items (
    id                INTEGER PRIMARY KEY,
    order_number      TEXT NOT NULL REFERENCES orders(number),
    sku               TEXT NOT NULL REFERENCES products(sku),
    qty               INTEGER NOT NULL,
    unit_price_cents  INTEGER NOT NULL,
    shipped_sku       TEXT REFERENCES products(sku)   -- set when something else was shipped
);
CREATE TABLE IF NOT EXISTS payments (
    id            INTEGER PRIMARY KEY,
    customer_id   INTEGER NOT NULL REFERENCES customers(id),
    order_number  TEXT REFERENCES orders(number),
    amount_cents  INTEGER NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('paid', 'refunded', 'pending')),
    method        TEXT NOT NULL,
    created_at    TEXT NOT NULL,             -- ISO 8601, UTC
    refunded_at   TEXT                       -- ISO 8601, UTC
);
CREATE TABLE IF NOT EXISTS policies (
    topic  TEXT PRIMARY KEY,
    title  TEXT NOT NULL,
    body   TEXT NOT NULL
);

-- Actions carried out after a person approved them (Phase 3).
CREATE TABLE IF NOT EXISTS actions (
    id            INTEGER PRIMARY KEY,
    email_id      INTEGER REFERENCES emails(id),
    customer_id   INTEGER NOT NULL REFERENCES customers(id),
    kind          TEXT NOT NULL,
    order_number  TEXT REFERENCES orders(number),
    payment_id    INTEGER REFERENCES payments(id),
    item_sku      TEXT,
    summary       TEXT NOT NULL,             -- plain words: "Refunded $38.99 to Visa ending 4417"
    proposal_key  TEXT UNIQUE,               -- draft thread + suggestion id: carrying out is idempotent
    done_at       TEXT NOT NULL              -- ISO 8601, UTC
);
"""
TABLES = ("returns", "ai_calls", "daily_history", "settings", "followups", "actions", "policies", "payments", "order_items", "orders", "products", "customers", "emails")

PREVIEW_CHARS = 110


def db_path() -> Path:
    return Path(os.environ.get("CARTLY_DB") or DEFAULT_DB)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def is_empty(conn: sqlite3.Connection) -> bool:
    init(conn)
    return conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0] == 0


def _preview(body: str) -> str:
    text = " ".join(body.split())
    return text if len(text) <= PREVIEW_CHARS else text[:PREVIEW_CHARS].rsplit(" ", 1)[0] + "…"


def summary(conn: sqlite3.Connection) -> dict:
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM emails GROUP BY status").fetchall())
    # "sorted" changes whenever triage finishes an email, so the page knows to refresh the list.
    settled = conn.execute("SELECT COUNT(*) FROM emails WHERE triage_state IN ('done', 'failed')").fetchone()[0]
    return {"waiting": counts.get("waiting", 0), "done": counts.get("done", 0), "sorted": settled}


def list_emails(conn: sqlite3.Connection, status: str) -> list[dict]:
    order = "received_at DESC" if status == "waiting" else "replied_at DESC, received_at DESC"
    rows = conn.execute(
        f"SELECT id, sender_name, subject, body, received_at, is_read, status, replied_at, triage_state, team, "
        f"urgent, urgent_reason, triage_summary FROM emails WHERE status = ? ORDER BY {order}", (status,)).fetchall()
    return [{"id": r["id"], "sender_name": r["sender_name"], "subject": r["subject"],
             "preview": _preview(r["body"]), "received_at": r["received_at"],
             "replied_at": r["replied_at"], "is_read": bool(r["is_read"]), "status": r["status"],
             **_tags(r)}
            for r in rows]


def _tags(r: sqlite3.Row) -> dict:
    """Triage tags for the page; all None until triage has succeeded (pending, or both attempts failed)."""
    if r["triage_state"] != "done":
        return {"team": None, "urgent": False, "urgent_reason": None, "summary": None}
    return {"team": r["team"], "urgent": bool(r["urgent"]), "urgent_reason": r["urgent_reason"] if r["urgent"] else None,
            "summary": r["triage_summary"]}


TRIAGE_COLUMNS = ("triage_state", "team", "urgent", "urgent_reason", "triage_summary")
INTERNAL_COLUMNS = ("draft_thread", "memory_pending", "ai_draft", "drafts_made", "edit_before", "edit_similarity",
                    "edit_outcome")


def next_to_triage(conn: sqlite3.Connection) -> dict | None:
    """Newest untriaged email first; second attempts only once no first attempts are waiting."""
    for state in ("pending", "retry"):
        r = conn.execute("SELECT * FROM emails WHERE triage_state = ? ORDER BY received_at DESC, id DESC LIMIT 1",
                         (state,)).fetchone()
        if r is not None:
            return dict(r)
    return None


# Both match the row on id AND arrival time: if the demo data was reset meanwhile, the result
# belongs to an email that no longer exists and is dropped.
_SAME_ROW = "id = ? AND received_at = ? AND triage_state IN ('pending', 'retry')"


def save_triage(conn: sqlite3.Connection, email: dict, team: str, urgent: bool, reason: str, summary_: str) -> None:
    conn.execute(f"UPDATE emails SET triage_state = 'done', team = ?, urgent = ?, urgent_reason = ?, triage_summary = ? "
                 f"WHERE {_SAME_ROW}", (team, int(urgent), reason, summary_, email["id"], email["received_at"]))


def triage_failed(conn: sqlite3.Connection, email: dict) -> str | None:
    """One more attempt later after a first failure; no tags after a second. Returns the new state."""
    conn.execute(f"UPDATE emails SET triage_state = CASE triage_state WHEN 'pending' THEN 'retry' ELSE 'failed' END "
                 f"WHERE {_SAME_ROW}", (email["id"], email["received_at"]))
    r = conn.execute("SELECT triage_state FROM emails WHERE id = ?", (email["id"],)).fetchone()
    return r[0] if r else None


def get_email(conn: sqlite3.Connection, email_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["is_read"] = bool(d["is_read"])
    return d


def email_view(email: dict) -> dict:
    """An email for the page: internal columns out, triage tags in the same shape as the list."""
    tags = _tags(email)
    out = {k: v for k, v in email.items() if k not in TRIAGE_COLUMNS and k not in INTERNAL_COLUMNS}
    return {**out, **tags}


def mark_read(conn: sqlite3.Connection, email_id: int) -> None:
    conn.execute("UPDATE emails SET is_read = 1 WHERE id = ?", (email_id,))


def mark_sent(conn: sqlite3.Connection, email_id: int, reply: str, similarity: float | None = None,
              outcome: str | None = None) -> None:
    conn.execute("UPDATE emails SET status = 'done', is_read = 1, reply_body = ?, replied_at = ?, "
                 "draft_thread = NULL, memory_pending = 1, edit_similarity = ?, edit_outcome = ? WHERE id = ?",
                 (reply, now_iso(), similarity, outcome, email_id))


def draft_shown(conn: sqlite3.Connection, email_id: int, text: str, new_draft: bool) -> None:
    """The AI put a version on screen. new_draft: a first draft or a Regenerate (counted)."""
    # A new draft (first or Regenerate) discards the person's earlier edits, so their level resets.
    conn.execute("UPDATE emails SET ai_draft = ?, drafts_made = drafts_made + ?, "
                 "edit_before = CASE WHEN ? THEN NULL ELSE edit_before END WHERE id = ?",
                 (text, int(new_draft), int(new_draft), email_id))


def note_edit_before(conn: sqlite3.Connection, email_id: int, level: str) -> None:
    conn.execute("UPDATE emails SET edit_before = ? WHERE id = ?", (level, email_id))


def memory_done(conn: sqlite3.Connection, email_id: int) -> None:
    conn.execute("UPDATE emails SET memory_pending = 0 WHERE id = ?", (email_id,))


def memory_pending_ids(conn: sqlite3.Connection) -> list[int]:
    return [r[0] for r in conn.execute("SELECT id FROM emails WHERE memory_pending = 1 ORDER BY replied_at")]


def deliver_followups(conn: sqlite3.Connection, trigger_email_id: int) -> int:
    """Put this email's follow-ups in the inbox (once). Returns how many arrived."""
    rows = conn.execute("SELECT * FROM followups WHERE trigger_email_id = ? AND delivered = 0",
                        (trigger_email_id,)).fetchall()
    for f in rows:
        conn.execute("INSERT INTO emails (sender_name, sender_email, subject, body, received_at) "
                     "VALUES (?, ?, ?, ?, ?)", (f["sender_name"], f["sender_email"], f["subject"], f["body"], now_iso()))
        conn.execute("UPDATE followups SET delivered = 1 WHERE id = ?", (f["id"],))
    return len(rows)


def set_draft_thread(conn: sqlite3.Connection, email_id: int, thread: str | None) -> None:
    conn.execute("UPDATE emails SET draft_thread = ? WHERE id = ?", (thread, email_id))


def actions_for_email(conn: sqlite3.Connection, email_id: int) -> list[str]:
    rows = conn.execute("SELECT summary FROM actions WHERE email_id = ? ORDER BY id", (email_id,)).fetchall()
    return [r["summary"] for r in rows]


def action_rows_for_email(conn: sqlite3.Connection, email_id: int) -> list[dict]:
    rows = conn.execute("SELECT kind, order_number, summary, done_at FROM actions WHERE email_id = ? ORDER BY id",
                        (email_id,)).fetchall()
    return [dict(r) for r in rows]


def has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(r["name"] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def _beside(suffix: str) -> Path:
    p = db_path()
    return p.with_name(f"{p.stem}-{suffix}{p.suffix or '.db'}")


def checkpoints_path() -> Path:
    """Where paused drafts are kept (LangGraph checkpointer), next to the main database."""
    return _beside("drafts")


def memory_path() -> Path:
    """Where customer memory is kept (LangGraph store), next to the main database."""
    return _beside("memory")
