"""Cartly Support: an AI-assisted support inbox (Phase 5: smart triage).

    uv run uvicorn app.main:app --port 8001

Serves one plain HTML/CSS/JS page and a small JSON API. Reply drafts come from an agent
(app/agent.py) that calls the LLM gateway over HTTP (CARTLY_GATEWAY_URL, default
http://127.0.0.1:8000/v1), looks up the sender's own store records and may suggest actions.
Suggestions are checked in code; a person approves or dismisses each one, and only then does
code carry it out. Paused drafts are saved by a LangGraph checkpointer. After a reply is sent, a
background step writes short notes about the customer to a LangGraph store (app/memory.py); the
next draft for that customer starts with them. Every email that arrives is triaged once in the
background (app/triage.py, OpenAI Agents SDK, model CARTLY_TRIAGE_MODEL): team, urgency and a
one-line summary for the inbox; a failed email gets one more try, then simply shows no tags.
Messages returned to the page are friendly, user-facing text only; technical detail
goes to the server log.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.store.sqlite.aio import AsyncSqliteStore
from pydantic import BaseModel

from app import db, drafts, memory, metrics, repeat, returns, seed, store, triage, usage

STATIC = Path(__file__).resolve().parent / "static"
DRAFT_FAILED = "Couldn't draft a reply right now, please try again."
NOT_FOUND = "This email isn't in the inbox anymore."
ACTION_GONE = "This suggestion isn't available anymore. Please refresh the page."
ACTION_FAILED = "Couldn't save that right now, please try again."
NOTE_GONE = "This note has already been removed."
DEFAULT_FOLLOWUP_DELAY_S = 5.0
DEFAULT_TRIAGE_MODEL = "premium"   # fast agreed on 13 of 17, the rule needed 15 (C5.4)
DEFAULT_TRIAGE_TIMEOUT_S = 60.0
DEFAULT_TRIAGE_PACE_S = 8.0        # gap between triage runs: stays inside the free per-minute limits
TRIAGE_POLL_S = 2.0                # also picks up a demo reset made while the app runs

log = logging.getLogger("cartly")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed.ensure_seeded()
    app.state.llm = drafts.build_llm()
    app.state.locks = defaultdict(asyncio.Lock)   # one decision at a time per email
    app.state.tasks = set()                       # background memory steps (kept so they aren't lost)
    async with AsyncSqliteSaver.from_conn_string(str(db.checkpoints_path())) as saver, \
            AsyncSqliteStore.from_conn_string(str(db.memory_path())) as mem:
        await mem.setup()
        app.state.checkpointer = saver
        app.state.memory = mem
        with db.connect() as conn:
            pending = db.memory_pending_ids(conn)
        for email_id in pending:                  # sent before a restart, notes not written yet
            _background(app, email_id, delay=0)
        app.state.triage_model = _triage_model()
        app.state.triage_wake = asyncio.Event()
        worker = asyncio.create_task(_triage_worker(app))
        app.state.tasks.add(worker)
        yield
        for task in list(app.state.tasks):
            task.cancel()


app = FastAPI(title="Cartly Support", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _message(status: int, text: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"message": text})


@app.exception_handler(RequestValidationError)
async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
    return _message(400, "That request didn't look right. Please refresh the page and try again.")


@app.exception_handler(Exception)
async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
    log.exception("unexpected error on %s %s", request.method, request.url.path)
    return _message(500, "Something went wrong. Please try again.")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/health", include_in_schema=False)
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/summary")
def get_summary() -> dict:
    with db.connect() as conn:
        return db.summary(conn)


@app.get("/api/emails")
def list_emails(status: str = "waiting"):
    if status not in ("waiting", "done"):
        return _message(400, "Unknown folder.")
    with db.connect() as conn:
        return {"emails": db.list_emails(conn, status), "summary": db.summary(conn)}


def _load(email_id: int) -> tuple[dict | None, dict | None]:
    with db.connect() as conn:
        email = db.get_email(conn, email_id)
        # The agent's scope is decided here, in code, from the sender's address only.
        customer = store.customer_for_email(conn, email["sender_email"]) if email else None
    return email, customer


def _followup_delay() -> float:
    try:
        return max(0.0, float(os.environ.get("CARTLY_FOLLOWUP_DELAY_S", DEFAULT_FOLLOWUP_DELAY_S)))
    except ValueError:
        return DEFAULT_FOLLOWUP_DELAY_S


def _env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.environ.get(name) or default))
    except ValueError:
        return default


def _triage_model():
    url = (os.environ.get("CARTLY_TRIAGE_URL") or drafts.gateway_url()).rstrip("/")
    try:
        timeout = float(os.environ.get("CARTLY_TRIAGE_TIMEOUT_S") or DEFAULT_TRIAGE_TIMEOUT_S)
    except ValueError:
        timeout = DEFAULT_TRIAGE_TIMEOUT_S
    return triage.build_model(url, os.environ.get("CARTLY_TRIAGE_MODEL") or DEFAULT_TRIAGE_MODEL, timeout)


async def _triage_worker(app_: FastAPI) -> None:
    """Triage arriving emails one at a time; never blocks the inbox. At most two attempts each."""
    wake: asyncio.Event = app_.state.triage_wake
    pace = _env_float("CARTLY_TRIAGE_PACE_S", DEFAULT_TRIAGE_PACE_S)
    while True:
        wake.clear()
        try:
            with db.connect() as conn:
                email = db.next_to_triage(conn)
                customer = store.customer_for_email(conn, email["sender_email"]) if email else None
        except Exception:  # noqa: BLE001 - e.g. the database is being reset; try again shortly
            log.exception("triage: couldn't read the inbox")
            email = None
        if email is None:
            try:
                await asyncio.wait_for(wake.wait(), TRIAGE_POLL_S)
            except asyncio.TimeoutError:
                pass
            continue
        try:
            with usage.tracking("triage", email["id"]):
                result = await triage.run(app_.state.triage_model, email, customer)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - TriageFailed or anything unexpected: no tags
            with db.connect() as conn:
                state = db.triage_failed(conn, email)
            log.warning("triage failed for email %s (now %s): %s", email["id"], state, e)
        else:
            with db.connect() as conn:
                db.save_triage(conn, email, result.team, result.urgent, result.reason, result.summary)
            log.info("triage email=%s team=%s urgent=%s", email["id"], result.team, result.urgent)
        await asyncio.sleep(pace)


def _background(app_: FastAPI, email_id: int, delay: float) -> None:
    task = asyncio.create_task(_after_send(app_, email_id, delay))
    app_.state.tasks.add(task)
    task.add_done_callback(app_.state.tasks.discard)


async def _after_send(app_: FastAPI, email_id: int, delay: float) -> None:
    """Write the customer's notes, then let any demo follow-up arrive (at least `delay` after Send)."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        with db.connect() as conn:
            email = db.get_email(conn, email_id)
            customer = store.customer_for_email(conn, email["sender_email"]) if email else None
            done = db.action_rows_for_email(conn, email_id)
        if email is not None and email["status"] == "done":
            with usage.tracking("memory", email_id):
                await memory.remember(app_.state.llm, app_.state.memory, email, customer, email["reply_body"] or "",
                                      done)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - memory is best effort; the reply is already sent
        log.exception("memory step failed for email %s", email_id)
    await asyncio.sleep(max(0.0, delay - (loop.time() - started)))
    with db.connect() as conn:
        if db.deliver_followups(conn, email_id):
            log.info("follow-up arrived for email %s", email_id)
            app_.state.triage_wake.set()          # triage the new arrival right away
        db.memory_done(conn, email_id)


async def _memory_view(request: Request, email: dict, customer: dict | None) -> dict | None:
    if customer is None:
        return None
    return await memory.CustomerMemory(request.app.state.memory, customer).view(exclude_email_id=email["id"])


async def _repeat_badge(request: Request, email: dict, customer: dict | None) -> str | None:
    """Code, not AI: a similar problem in this sender's own history in the last 6 months."""
    if customer is None:
        return None
    try:
        past = await memory.CustomerMemory(request.app.state.memory, customer).conversations(email["id"])
        return repeat.badge(email, past)
    except Exception:  # noqa: BLE001 - a badge is a nice-to-have
        log.exception("repeat badge failed for email %s", email["id"])
        return None


async def _card(request: Request, email: dict) -> dict:
    with db.connect() as conn:
        card = store.customer_card(conn, email["sender_email"])
        customer = store.customer_for_email(conn, email["sender_email"])
    if card.get("known"):
        card["memory"] = await _memory_view(request, email, customer)
    return card


@app.get("/api/emails/{email_id}")
async def open_email(email_id: int, request: Request):
    with db.connect() as conn:
        email = db.get_email(conn, email_id)
        if email is None:
            return _message(404, NOT_FOUND)
        if not email["is_read"]:
            db.mark_read(conn, email_id)
            email["is_read"] = True
        email["actions_taken"] = db.actions_for_email(conn, email_id)
        customer = store.customer_for_email(conn, email["sender_email"])
    email["customer"] = await _card(request, email)
    email["repeat_issue"] = await _repeat_badge(request, email, customer)
    # A draft paused for approval comes back, even after a restart.
    email["draft"] = await drafts.current(request.app.state.llm, request.app.state.checkpointer, email, customer)
    return db.email_view(email)


@app.post("/api/emails/{email_id}/draft")
async def draft(email_id: int, request: Request):
    email, customer = _load(email_id)
    if email is None:
        return _message(404, NOT_FOUND)
    async with request.app.state.locks[email_id]:
        try:
            result = await drafts.start(request.app.state.llm, request.app.state.checkpointer, email, customer,
                                        request.app.state.memory)
        except drafts.DraftUnavailable as e:
            log.warning("draft failed for email %s: %s", email_id, e)
            return _message(503, DRAFT_FAILED)
    return result


class DecisionBody(BaseModel):
    decision: str
    draft: str = ""


@app.post("/api/emails/{email_id}/actions/{action_id}")
async def decide(email_id: int, action_id: str, payload: DecisionBody, request: Request):
    if payload.decision not in ("approve", "dismiss"):
        return _message(400, "That request didn't look right. Please refresh the page and try again.")
    async with request.app.state.locks[email_id]:
        email, customer = _load(email_id)
        if email is None:
            return _message(404, NOT_FOUND)
        if email["status"] != "waiting" or not email.get("draft_thread"):
            return _message(409, ACTION_GONE)
        try:
            result = await drafts.decide(request.app.state.llm, request.app.state.checkpointer, email, customer,
                                         action_id, payload.decision, payload.draft)
        except Exception:  # noqa: BLE001 - logged; the page gets one friendly message
            log.exception("decision failed for email %s action %s", email_id, action_id)
            return _message(503, ACTION_FAILED)
    if result is None:
        return _message(409, ACTION_GONE)
    return {**result, "customer": await _card(request, email)}


class SendBody(BaseModel):
    body: str = ""


@app.post("/api/emails/{email_id}/send")
async def send(email_id: int, payload: SendBody, request: Request):
    reply = payload.body.strip()
    if not reply:
        return _message(400, "Write a reply before sending.")
    with db.connect() as conn:
        email = db.get_email(conn, email_id)
        if email is None:
            return _message(404, NOT_FOUND)
        if email["status"] == "done":
            return _message(409, "This email has already been answered.")
        # Draft acceptance (Phase 6): sent text vs the AI's version; edits made before an approval
        # rewrite count too (the larger level wins).
        level, score = metrics.edit_level(email.get("ai_draft"), reply)
        if level != "no_draft":
            level = metrics.larger(level, email.get("edit_before"))
        db.mark_sent(conn, email_id, reply, score, level)  # simulated: nothing leaves the app
        # Pending suggestions are simply left undone: nothing happens without an approval.
        sent = db.email_view(db.get_email(conn, email_id))
        sent["actions_taken"] = db.actions_for_email(conn, email_id)
        summary = db.summary(conn)
    # Notes about the customer are written in the background; the reply is sent either way.
    _background(request.app, email_id, delay=_followup_delay())
    return {"email": sent, "summary": summary}


@app.delete("/api/emails/{email_id}/notes/{note_id}")
async def delete_note(email_id: int, note_id: str, request: Request):
    email, customer = _load(email_id)
    if email is None:
        return _message(404, NOT_FOUND)
    # Only the sender's own notes: the namespace comes from the email's sender, never the request.
    if customer is None or not await memory.CustomerMemory(request.app.state.memory, customer).delete_note(note_id):
        return _message(404, NOTE_GONE)
    return {"memory": await _memory_view(request, email, customer)}


# --------------------------------------------------------------------------- manager view (Phase 6)

@app.get("/api/overview")
def get_overview():
    with db.connect() as conn:
        data = metrics.overview(conn)
        data["returns"] = returns.listing(conn)
    return data


class SettingsBody(BaseModel):
    minutes_per_reply: float | None = None
    hourly_cost: float | None = None


@app.put("/api/overview/settings")
def put_settings(payload: SettingsBody):
    values = {k: v for k, v in payload.model_dump().items() if v is not None}
    try:
        with db.connect() as conn:
            metrics.save_settings(conn, values)
            data = metrics.overview(conn)
            data["returns"] = returns.listing(conn)
    except ValueError as e:
        return _message(400, str(e))
    return data


class ReceivedBody(BaseModel):
    condition: str


@app.post("/api/returns/{action_id}/received")
def mark_received(action_id: int, payload: ReceivedBody):
    try:
        with db.connect() as conn:
            returns.mark_received(conn, action_id, payload.condition)
            return {"returns": returns.listing(conn)}
    except returns.ReturnProblem as e:
        return _message(409 if e.conflict else 400, str(e))


class ReturnDecisionBody(BaseModel):
    decision: str


@app.post("/api/returns/{action_id}/decision")
def decide_return(action_id: int, payload: ReturnDecisionBody):
    try:
        with db.connect() as conn:
            returns.decide(conn, action_id, payload.decision)
            return {"returns": returns.listing(conn)}
    except returns.ReturnProblem as e:
        return _message(409 if e.conflict else 400, str(e))
