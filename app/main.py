"""Cartly Support: an AI-assisted support inbox (Phase 2: knows the store).

    uv run uvicorn app.main:app --port 8001

Serves one plain HTML/CSS/JS page and a small JSON API. Reply drafts come from an agent
(app/agent.py) that calls the LLM gateway over HTTP (CARTLY_GATEWAY_URL, default
http://127.0.0.1:8000/v1) and looks up the sender's own store records.
Messages returned to the page are friendly, user-facing text only; technical detail
goes to the server log.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import db, drafts, seed, store

STATIC = Path(__file__).resolve().parent / "static"
DRAFT_FAILED = "Couldn't draft a reply right now, please try again."
NOT_FOUND = "This email isn't in the inbox anymore."

log = logging.getLogger("cartly")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed.ensure_seeded()
    app.state.llm = drafts.build_llm()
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


@app.get("/api/emails/{email_id}")
def open_email(email_id: int):
    with db.connect() as conn:
        email = db.get_email(conn, email_id)
        if email is None:
            return _message(404, NOT_FOUND)
        if not email["is_read"]:
            db.mark_read(conn, email_id)
            email["is_read"] = True
        email["customer"] = store.customer_card(conn, email["sender_email"])
        return email


@app.post("/api/emails/{email_id}/draft")
async def draft(email_id: int, request: Request):
    with db.connect() as conn:
        email = db.get_email(conn, email_id)
        # The agent's scope is decided here, in code, from the sender's address only.
        customer = store.customer_for_email(conn, email["sender_email"]) if email else None
    if email is None:
        return _message(404, NOT_FOUND)
    try:
        text, sources = await drafts.draft_reply(request.app.state.llm, email, customer)
    except drafts.DraftUnavailable as e:
        log.warning("draft failed for email %s: %s", email_id, e)
        return _message(503, DRAFT_FAILED)
    return {"draft": text, "based_on": sources}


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
        return {"email": db.get_email(conn, email_id), "summary": db.summary(conn)}
