"""Reply drafts: runs the agent (app/agent.py) against the gateway and shapes what the page sees.

A draft lives in a LangGraph thread saved by the checkpointer (app/data/<db>-drafts.db), so a
draft paused for approval survives an app restart. The email row remembers its current thread.

Any failure writing the first draft (gateway down or erroring, a malformed reply, a truncated
or empty draft, too many lookup rounds) becomes DraftUnavailable; the page shows one friendly
message and the technical detail goes to the server log only. After an approval the action is
done whatever happens next: if rewording the draft fails, code writes the sentence itself.
"""

from __future__ import annotations

import logging
import os
import uuid

from app import agent, db, metrics, usage

log = logging.getLogger("cartly.drafts")

DEFAULT_GATEWAY_URL = "http://127.0.0.1:8000/v1"
DEFAULT_MODEL = "premium"
DEFAULT_TIMEOUT_S = 60.0  # per gateway call; above the gateway's own total deadline (45 s default)


class DraftUnavailable(Exception):
    """No usable draft. The detail is for logs only."""


def gateway_url() -> str:
    return (os.environ.get("CARTLY_GATEWAY_URL") or DEFAULT_GATEWAY_URL).rstrip("/")


def build_llm():
    return agent.build_llm(gateway_url(), os.environ.get("CARTLY_GATEWAY_MODEL") or DEFAULT_MODEL,
                           float(os.environ.get("CARTLY_DRAFT_TIMEOUT_S") or DEFAULT_TIMEOUT_S))


def view(values: dict | None) -> dict | None:
    """What the page needs: the text, what it's based on, and the action cards (no ids beyond ours)."""
    if not values or not values.get("draft"):
        return None
    cards = [{"id": s["id"], "text": s["card"], "status": s["status"], "done": s.get("done")}
             for s in values.get("suggestions") or [] if s["status"] != "dismissed"]
    return {"draft": values["draft"], "based_on": list(dict.fromkeys(values.get("sources") or [])),
            "actions": cards, "warnings": values.get("warnings") or []}


async def start(llm, checkpointer, email: dict, customer: dict | None, store=None) -> dict:
    thread = f"email-{email['id']}-{uuid.uuid4().hex[:12]}"
    try:
        with usage.tracking("draft", email["id"]):
            values = await agent.start(llm, checkpointer, email, customer, thread, store)
    except Exception as e:  # noqa: BLE001 - every failure looks the same to the user
        raise DraftUnavailable(f"agent failed: {type(e).__name__}: {e}") from None
    result = view(values)
    if result is None:
        raise DraftUnavailable("no draft in the final state")
    with db.connect() as conn:
        db.set_draft_thread(conn, email["id"], thread)
        # Draft acceptance (Phase 6): this is the AI's version the person starts from; count it.
        db.draft_shown(conn, email["id"], result["draft"], new_draft=True)
    log.info("draft ok email=%s thread=%s chars=%d sources=%s suggestions=%s", email["id"], thread,
             len(result["draft"]), result["based_on"], [a["text"] for a in result["actions"]])
    return result


async def current(llm, checkpointer, email: dict, customer: dict | None) -> dict | None:
    if not email.get("draft_thread") or email["status"] != "waiting":
        return None
    try:
        return view(await agent.load(llm, checkpointer, email, customer, email["draft_thread"]))
    except Exception:  # noqa: BLE001 - a missing or unreadable saved draft just means "no draft yet"
        log.exception("couldn't load saved draft for email %s", email["id"])
        return None


async def decide(llm, checkpointer, email: dict, customer: dict | None, action_id: str, decision: str,
                 text: str | None) -> dict | None:
    if not email.get("draft_thread"):
        return None
    if decision == "approve" and text:
        # The person's edits so far are measured now, before the AI rewrites the draft around the
        # approved action; the larger level is kept, so the rewrite can't absorb them (C6.1).
        level, _ = metrics.edit_level(email.get("ai_draft"), text)
        if level in metrics.LEVELS:
            with db.connect() as conn:
                db.note_edit_before(conn, email["id"], metrics.larger(email.get("edit_before"), level))
    with usage.tracking("draft", email["id"]):
        values = await agent.decide(llm, checkpointer, email, customer, email["draft_thread"],
                                    {"id": action_id, "decision": decision, "draft": text or ""})
    log.info("decision email=%s action=%s %s", email["id"], action_id, decision)
    result = view(values)
    if decision == "approve" and result and result.get("draft"):
        with db.connect() as conn:
            db.draft_shown(conn, email["id"], result["draft"], new_draft=False)
    return result
