"""Manager view numbers (Phase 6): draft acceptance, activity, actions, teams, value and AI cost.

Draft acceptance compares the AI's version as shown with the text actually sent, word by word
(difflib's SequenceMatcher, 0 = nothing in common, 1 = identical):
- unchanged: identical once whitespace is normalised;
- light: similarity >= LIGHT_THRESHOLD;
- heavy: below it;
- no_draft: sent without an AI draft (never counted as AI value).
Edits a person makes before approving an action are measured too, and the larger level wins, so
an AI rewrite after the approval can't absorb them (C6.1).

Days before the seed day come from the synthetic `daily_history`; the seed day and later come
from the live tables, so nothing is counted twice (C6.3). Day boundaries are local time.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher

from app import pricing

LIGHT_THRESHOLD = 0.80   # calibrated on real drafts (C6.1): one sentence added or removed stays light
LEVELS = ("unchanged", "light", "heavy")
TEAMS = ("Billing", "Shipping", "Returns", "General")
CHART_DAYS = 15
DEFAULT_SETTINGS = {"minutes_per_reply": 6.0, "hourly_cost": 25.0}
LIMITS = {"minutes_per_reply": (0.0, 60.0), "hourly_cost": (0.0, 500.0)}
HISTORY_UNTIL = "history_until"   # settings key: first day that comes from live data


# --------------------------------------------------------------------------- draft acceptance

def _words(text: str | None) -> list[str]:
    return (text or "").split()


def similarity(ai: str | None, sent: str | None) -> float:
    a, b = _words(ai), _words(sent)
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def edit_level(ai: str | None, sent: str | None) -> tuple[str, float | None]:
    """(level, similarity) of the sent text against the AI's version."""
    if not ai:
        return "no_draft", None
    score = similarity(ai, sent)
    if _words(ai) == _words(sent):
        return "unchanged", 1.0
    return ("light" if score >= LIGHT_THRESHOLD else "heavy"), round(score, 4)


def larger(a: str | None, b: str | None) -> str | None:
    """The larger of two edit levels (unchanged < light < heavy)."""
    known = [x for x in (a, b) if x in LEVELS]
    return max(known, key=LEVELS.index) if known else (a or b)


# --------------------------------------------------------------------------- settings

def get_settings(conn: sqlite3.Connection) -> dict:
    out = dict(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if r is not None:
            try:
                out[key] = float(r["value"])
            except ValueError:
                pass
    return out


def save_settings(conn: sqlite3.Connection, values: dict) -> dict:
    """Validated save. Raises ValueError with a friendly message."""
    for key, (lo, hi) in LIMITS.items():
        if key not in values:
            continue
        try:
            v = float(values[key])
        except (TypeError, ValueError):
            raise ValueError("Please enter numbers only.") from None
        if not lo <= v <= hi:
            label = "Minutes saved per reply" if key == "minutes_per_reply" else "Staff cost per hour"
            raise ValueError(f"{label} must be between {lo:g} and {hi:g}.")
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, str(v)))
    return get_settings(conn)


def history_until(conn: sqlite3.Connection) -> date | None:
    r = conn.execute("SELECT value FROM settings WHERE key = ?", (HISTORY_UNTIL,)).fetchone()
    return date.fromisoformat(r["value"]) if r else None


# --------------------------------------------------------------------------- per-day numbers

def _local_day(iso: str | None) -> date | None:
    if not iso:
        return None
    return datetime.fromisoformat(iso).astimezone().date()


def _empty_day() -> dict:
    return {"received": 0, "answered": 0, "reply_minutes": 0.0, "urgent": 0, "teams": Counter(),
            "drafts": Counter(), "actions": Counter(), "ai_cost": 0.0, "sample": False}


def _live_days(conn: sqlite3.Connection, start: date) -> dict[date, dict]:
    days: dict[date, dict] = {}

    def day(d: date) -> dict:
        return days.setdefault(d, _empty_day())

    for r in conn.execute("SELECT received_at, replied_at, triage_state, team, urgent, edit_outcome, drafts_made "
                          "FROM emails"):
        rec = _local_day(r["received_at"])
        if rec and rec >= start:
            d = day(rec)
            d["received"] += 1
            if r["triage_state"] == "done":
                d["teams"][r["team"]] += 1
                d["urgent"] += int(bool(r["urgent"]))
        rep = _local_day(r["replied_at"])
        if rep and rep >= start:
            d = day(rep)
            d["answered"] += 1
            d["reply_minutes"] += max(0.0, (datetime.fromisoformat(r["replied_at"])
                                            - datetime.fromisoformat(r["received_at"])).total_seconds() / 60)
            outcome = r["edit_outcome"] or "no_draft"
            d["drafts"][outcome] += 1
            if outcome != "no_draft" and (r["drafts_made"] or 0) > 1:
                d["drafts"]["regenerated"] += 1
    for r in conn.execute("SELECT a.kind, a.done_at, p.amount_cents FROM actions a "
                          "LEFT JOIN payments p ON p.id = a.payment_id"):
        d0 = _local_day(r["done_at"])
        if not d0 or d0 < start:
            continue
        d = day(d0)
        if r["kind"] in ("refund", "return_refund"):
            d["actions"]["refunds"] += 1
            d["actions"]["refund_cents"] += r["amount_cents"] or 0
        elif r["kind"] in ("express", "replacement", "return_label"):
            d["actions"][r["kind"]] += 1
    for r in conn.execute("SELECT at, provider, prompt_tokens, completion_tokens FROM ai_calls"):
        d0 = _local_day(r["at"])
        if d0 and d0 >= start:
            # Priced on the request's own (UTC) day: a later price never rewrites it (C7.1).
            billed = datetime.fromisoformat(r["at"]).astimezone(timezone.utc).date()
            day(d0)["ai_cost"] += pricing.cost_usd(r["provider"], billed, r["prompt_tokens"], r["completion_tokens"])
    return days


def _history_days(conn: sqlite3.Connection, until: date | None) -> dict[date, dict]:
    days: dict[date, dict] = {}
    for r in conn.execute("SELECT * FROM daily_history"):
        d0 = date.fromisoformat(r["day"])
        if until is not None and d0 >= until:
            continue
        d = _empty_day()
        d.update(received=r["received"], answered=r["answered"], reply_minutes=r["reply_minutes"],
                 urgent=r["urgent"], sample=True)
        d["teams"].update(json.loads(r["teams"]))
        d["drafts"].update(json.loads(r["drafts"]))
        d["actions"].update(json.loads(r["actions"]))
        d["ai_cost"] = sum(pricing.cost_usd(p, d0, t[0], t[1]) for p, t in json.loads(r["tokens"]).items())
        days[d0] = d
    return days


def _sum(days: list[dict]) -> dict:
    out = _empty_day()
    for d in days:
        for k in ("received", "answered", "reply_minutes", "urgent", "ai_cost"):
            out[k] += d[k]
        for k in ("teams", "drafts", "actions"):
            out[k].update(d[k])
    return out


def _used(drafts: Counter) -> int:
    return drafts["unchanged"] + drafts["light"]


def _saved(drafts: Counter, s: dict) -> float:
    return _used(drafts) * s["minutes_per_reply"] / 60 * s["hourly_cost"]


def _period(d: dict, s: dict) -> dict:
    drafts = d["drafts"]
    with_draft = sum(drafts[k] for k in LEVELS)
    pct = {k: (round(100 * drafts[k] / with_draft) if with_draft else 0) for k in LEVELS}
    regenerated = drafts["regenerated"]
    acts = d["actions"]
    return {
        "received": d["received"],
        "answered": d["answered"],
        "avg_reply_minutes": round(d["reply_minutes"] / d["answered"]) if d["answered"] else None,
        "urgent": d["urgent"],
        "teams": {t: d["teams"][t] for t in TEAMS},
        "drafts": {"sent_with_draft": with_draft, "percent": pct, "counts": {k: drafts[k] for k in LEVELS},
                   "no_draft": drafts["no_draft"], "regenerated": regenerated,
                   "regenerated_one_in": round(with_draft / regenerated) if regenerated else None},
        "actions": {"refunds": acts["refunds"], "refund_total": round(acts["refund_cents"] / 100, 2),
                    "express": acts["express"], "replacements": acts["replacement"],
                    "return_labels": acts["return_label"]},
        "value": {"replies_used": _used(drafts), "staff_saved": round(_saved(drafts, s), 2),
                  "ai_cost": round(d["ai_cost"], 4)},
    }


def overview(conn: sqlite3.Connection, today: date | None = None) -> dict:
    today = today or datetime.now().astimezone().date()
    s = get_settings(conn)
    until = history_until(conn)
    first = today - timedelta(days=CHART_DAYS - 1)
    week_start = today - timedelta(days=today.weekday())
    start = min(first, week_start)
    live = _live_days(conn, until or start)
    hist = _history_days(conn, until)
    days = {}
    for i in range((today - start).days + 1):
        d0 = start + timedelta(days=i)
        days[d0] = hist.get(d0) if until and d0 < until else live.get(d0)
        days[d0] = days[d0] or {**_empty_day(), "sample": bool(until and d0 < until)}
    waiting = conn.execute("SELECT COUNT(*) FROM emails WHERE status = 'waiting'").fetchone()[0]
    urgent_waiting = conn.execute("SELECT COUNT(*) FROM emails WHERE status = 'waiting' AND triage_state = 'done' "
                                  "AND urgent = 1").fetchone()[0]
    chart = []
    for i in range(CHART_DAYS):
        d0 = first + timedelta(days=i)
        d = days[d0]
        chart.append({"date": d0.isoformat(), "label": f"{d0:%b} {d0.day}", "weekday": f"{d0:%a}",
                      "received": d["received"], "answered": d["answered"],
                      "staff_saved": round(_saved(d["drafts"], s), 2), "ai_cost": round(d["ai_cost"], 4),
                      "sample": d["sample"]})
    week = [days[week_start + timedelta(days=i)] for i in range((today - week_start).days + 1)]
    return {
        "today": {**_period(days[today], s), "label": "Today"},
        "week": {**_period(_sum(week), s), "label": "This week", "since": f"{week_start:%a} {week_start:%b} {week_start.day}",
                 "includes_sample": any(d["sample"] for d in week)},
        "waiting": waiting,
        "urgent_waiting": urgent_waiting,
        "chart": chart,
        "sample_before": f"{until:%b} {until.day}" if until and any(c["sample"] for c in chart) else None,
        "settings": s,
    }
