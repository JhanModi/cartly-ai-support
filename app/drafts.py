"""Reply drafts: runs the agent (app/agent.py) against the gateway and cleans up the result.

Any failure (gateway down or erroring, a malformed reply, a truncated or empty draft, too
many lookup rounds) becomes DraftUnavailable; the page shows one friendly message and the
technical detail goes to the server log only.
"""

from __future__ import annotations

import logging
import os
import re

from app import agent

log = logging.getLogger("cartly.drafts")

DEFAULT_GATEWAY_URL = "http://127.0.0.1:8000/v1"
DEFAULT_MODEL = "premium"
SIGN_OFF_NAME = "Cartly Support"
SIGN_OFF = f"Best wishes,\n{SIGN_OFF_NAME}"
DEFAULT_TIMEOUT_S = 60.0  # per gateway call; above the gateway's own total deadline (45 s default)


class DraftUnavailable(Exception):
    """No usable draft. The detail is for logs only."""


def gateway_url() -> str:
    return (os.environ.get("CARTLY_GATEWAY_URL") or DEFAULT_GATEWAY_URL).rstrip("/")


def build_llm():
    return agent.build_llm(gateway_url(), os.environ.get("CARTLY_GATEWAY_MODEL") or DEFAULT_MODEL,
                           float(os.environ.get("CARTLY_DRAFT_TIMEOUT_S") or DEFAULT_TIMEOUT_S))


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
# Some models put narrow/no-break spaces before numbers (order + U+202F + CLTQ67571) and
# non-breaking hyphens; they look odd in the reply box and in customers' mail clients.
_ODD_SPACES = str.maketrans({chr(0x202F): " ", chr(0x00A0): " ", chr(0x2007): " ", chr(0x2011): "-"})


async def draft_reply(llm, email: dict, customer: dict | None) -> tuple[str, list[str]]:
    try:
        result = await agent.write_draft(llm, email, customer)
    except Exception as e:  # noqa: BLE001 - every failure looks the same to the user
        raise DraftUnavailable(f"agent failed: {type(e).__name__}: {e}") from None
    text = _THINK_RE.sub("", result.text).translate(_ODD_SPACES)
    text = "\n".join(line.rstrip() for line in text.splitlines()).strip()  # markdown "  " line breaks
    if result.finish_reason == "length":
        # A reply cut off mid-sentence is worse than asking to try again.
        raise DraftUnavailable("draft truncated")
    if not text:
        raise DraftUnavailable("empty draft")
    if not text.rstrip(" .!").endswith(SIGN_OFF_NAME):
        text = f"{text}\n\n{SIGN_OFF}"   # every reply goes out signed, whichever model wrote it
    log.info("draft ok email=%s chars=%d sources=%s", email["id"], len(text), result.sources)
    return text, result.sources
