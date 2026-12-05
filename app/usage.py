"""Records every AI request Cartly makes (Phase 6): purpose, email, provider and tokens.

All three kinds of AI work (drafts, triage, memory notes) talk to the gateway through an httpx
client made by `http_client()`. Its response hook reads the gateway's `x-gateway-provider` header
and the response's `usage`, and writes one row to `ai_calls`. What the request was for comes
from a context variable set where each kind of work starts (`with tracking("draft", email_id)`),
so nothing has to be threaded through LangChain or the Agents SDK.
"""

from __future__ import annotations

import contextvars
import json
import logging
from contextlib import contextmanager
from typing import Iterator

import httpx

from app import db

log = logging.getLogger("cartly.usage")

PURPOSES = ("draft", "triage", "memory")
_current: contextvars.ContextVar[tuple[str, int | None]] = contextvars.ContextVar("cartly_ai_purpose",
                                                                                 default=("other", None))


@contextmanager
def tracking(purpose: str, email_id: int | None) -> Iterator[None]:
    token = _current.set((purpose, email_id))
    try:
        yield
    finally:
        _current.reset(token)


def record(purpose: str, email_id: int | None, provider: str | None, prompt_tokens: int | None,
           completion_tokens: int | None, ok: bool) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO ai_calls (at, purpose, email_id, provider, prompt_tokens, completion_tokens, ok) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (db.now_iso(), purpose, email_id, provider, prompt_tokens, completion_tokens, int(ok)))


async def _on_response(response: httpx.Response) -> None:
    if not response.request.url.path.endswith("/chat/completions"):
        return
    purpose, email_id = _current.get()
    provider = response.headers.get("x-gateway-provider")
    prompt = completion = None
    ok = response.status_code == 200
    if ok:
        try:
            await response.aread()
            usage = json.loads(response.content).get("usage") or {}
            prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
        except Exception:  # noqa: BLE001 - a malformed body is the client's problem, not ours
            ok = False
    try:
        record(purpose, email_id, provider if provider and provider != "none" else None, prompt, completion, ok)
    except Exception:  # noqa: BLE001 - tracking must never break the request
        log.exception("couldn't record an AI call")


def http_client(timeout_s: float) -> httpx.AsyncClient:
    """The client every AI request goes through, so every request is recorded."""
    return httpx.AsyncClient(timeout=timeout_s, event_hooks={"response": [_on_response]})
