"""Cartly Support: an AI-assisted support inbox (Phase 3: takes action, with approval).

    uv run uvicorn app.main:app --port 8001

Serves one plain HTML/CSS/JS page and a small JSON API. Reply drafts come from an agent
(app/agent.py) that calls the LLM gateway over HTTP (CARTLY_GATEWAY_URL, default
http://127.0.0.1:8000/v1), looks up the sender's own store records and may suggest actions.
Suggestions are checked in code; a person approves or dismisses each one, and only then does
code carry it out. Paused drafts are saved by a LangGraph checkpointer.
Messages returned to the page are friendly, user-facing text only; technical detail
goes to the server log.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel

from app import db, drafts, seed, store

STATIC = Path(__file__).resolve().parent / "static"
DRAFT_FAILED = "Couldn't draft a reply right now, please try again."
NOT_FOUND = "This email isn't in the inbox anymore."
ACTION_GONE = "This suggestion isn't available anymore. Please refresh the page."
ACTION_FAILED = "Couldn't save that right now, please try again."

log = logging.getLogger("cartly")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed.ensure_seeded()
    app.state.llm = drafts.build_llm()
    app.state.locks = defaultdict(asyncio.Lock)   # one decision at a time per email
    async with AsyncSqliteSaver.from_conn_string(str(db.checkpoints_path())) as saver:
        app.state.checkpointer = saver
        yield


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


def _card(email: dict) -> dict:
    with db.connect() as conn:
        return store.customer_card(conn, email["sender_email"])


@app.get("/api/emails/{email_id}")
async def open_email(email_id: int, request: Request):
    with db.connect() as conn:
        email = db.get_email(conn, email_id)
        if email is None:
            return _message(404, NOT_FOUND)
        if not email["is_read"]:
            db.mark_read(conn, email_id)
            email["is_read"] = True
        email["customer"] = store.customer_card(conn, email["sender_email"])
        email["actions_taken"] = db.actions_for_email(conn, email_id)
        customer = store.customer_for_email(conn, email["sender_email"])
    # A draft paused for approval comes back, even after a restart.
    email["draft"] = await drafts.current(request.app.state.llm, request.app.state.checkpointer, email, customer)
    email.pop("draft_thread", None)
    return email


@app.post("/api/emails/{email_id}/draft")
async def draft(email_id: int, request: Request):
    email, customer = _load(email_id)
    if email is None:
        return _message(404, NOT_FOUND)
    async with request.app.state.locks[email_id]:
        try:
            result = await drafts.start(request.app.state.llm, request.app.state.checkpointer, email, customer)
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
    return {**result, "customer": _card(email)}


class SendBody(BaseModel):
    body: str = ""


@app.post("/api/emails/{email_id}/send")
def send(email_id: int, payload: SendBody):
    reply = payload.body.strip()
    if not reply:
        return _message(400, "Write a reply before sending.")
    with db.connect() as conn:
        email = db.get_email(conn, email_id)
        if email is None:
            return _message(404, NOT_FOUND)
        if email["status"] == "done":
            return _message(409, "This email has already been answered.")
        db.mark_sent(conn, email_id, reply)  # simulated: nothing leaves the app
        # Pending suggestions are simply left undone: nothing happens without an approval.
        sent = db.get_email(conn, email_id)
        sent.pop("draft_thread", None)
        sent["actions_taken"] = db.actions_for_email(conn, email_id)
        return {"email": sent, "summary": db.summary(conn)}
