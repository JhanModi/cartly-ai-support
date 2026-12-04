"""Live: multi-step tool calling through the gateway with the real premium providers.

Run with LIVE=1. Uses the repo's providers.toml entries for groq and gemini, each in a
gateway of its own, so a test can choose which provider answers each step (that's how a
failover in the middle of a turn is reproduced on purpose).
"""

from __future__ import annotations

import json
import os
import tomllib

import httpx
import pytest
from dotenv import dotenv_values

from conftest import REPO_ROOT, _stop, start_gateway

pytestmark = pytest.mark.live

TOOLS = [
    {"type": "function", "function": {
        "name": "get_order", "description": "Full details of one of this customer's orders.",
        "parameters": {"type": "object", "properties": {"order_number": {"type": "string"}},
                       "required": ["order_number"]}}},
    {"type": "function", "function": {
        "name": "lookup_policy", "description": "Read one section of the store policy.",
        "parameters": {"type": "object", "properties": {"topic": {"type": "string",
                       "enum": ["cancellations", "shipping", "returns"]}}, "required": ["topic"]}}},
]
RESULTS = {
    "get_order": {"order_number": "CLTQ67571", "status": "Being prepared", "expected_delivery": "Sun, Dec 20",
                  "contact": "hannah.brooks@example.com"},
    "lookup_policy": {"policy": "Cancellations", "text": "Orders can be cancelled until they ship."},
}
SYSTEM = ("You are a support agent. Before answering, call get_order for the order, then call "
          "lookup_policy for 'cancellations'. Make one tool call per step. Then answer in two sentences.")
USER = "Hi, it's hannah.brooks@example.com. When will order CLTQ67571 arrive, and can I still cancel it?"


def _repo_provider(name: str) -> dict:
    with open(REPO_ROOT / "providers.toml", "rb") as f:
        providers = tomllib.load(f)["providers"]
    return dict(next(p for p in providers if p["name"] == name))


def _require_key(env: str) -> None:
    if not (os.environ.get(env) or dotenv_values(REPO_ROOT / ".env").get(env)):
        pytest.skip(f"{env} is not set in the environment or .env")


def _gateway(tmp_path_factory, name: str):
    _require_key(_repo_provider(name)["api_key_env"])
    tiers = {"fast": {"providers": [name]}, "premium": {"providers": [name]}}
    return start_gateway(tmp_path_factory.mktemp(f"live_{name}"), [_repo_provider(name)], tiers=tiers)


@pytest.fixture(scope="module")
def gemini(tmp_path_factory):
    svc = _gateway(tmp_path_factory, "gemini")
    yield svc
    _stop(svc.process)


@pytest.fixture(scope="module")
def groq(tmp_path_factory):
    svc = _gateway(tmp_path_factory, "groq")
    yield svc
    _stop(svc.process)


def _step(svc, messages: list[dict]) -> dict:
    r = httpx.post(f"{svc.url}/v1/chat/completions", timeout=60,
                   json={"model": "premium", "messages": messages, "tools": TOOLS})
    if r.status_code == 503:
        pytest.skip(f"provider busy or rate-limited: {r.json()['error']['message']}")
    assert r.status_code == 200, r.text
    return r.json()["choices"][0]["message"]


def _with_results(messages: list[dict], reply: dict) -> list[dict]:
    """Append the assistant reply exactly as received, plus a result for each call."""
    return messages + [reply] + [
        {"role": "tool", "tool_call_id": c["id"], "content": json.dumps(RESULTS[c["function"]["name"]])}
        for c in reply["tool_calls"]]


def _signature(call: dict):
    return ((call.get("extra_content") or {}).get("google") or {}).get("thought_signature")


def test_gemini_multi_step_tool_conversation(gemini):
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}]
    tool_steps = 0
    for _ in range(5):
        reply = _step(gemini, messages)
        if not reply.get("tool_calls"):
            break
        tool_steps += 1
        assert _signature(reply["tool_calls"][0]), "Gemini 3 signs the first call of every step"
        # PII: the provider saw a placeholder, the client gets the real address back.
        assert "[EMAIL_" not in json.dumps(reply)
        messages = _with_results(messages, reply)
    assert tool_steps >= 1
    assert reply.get("content") and "Dec" in reply["content"]


def test_gemini_picks_up_a_turn_that_groq_started(groq, gemini):
    """Failover mid-turn: Groq makes the first tool call (no signature), Gemini continues."""
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}]
    first = _step(groq, messages)
    assert first.get("tool_calls"), "Groq should start with a lookup"
    assert not _signature(first["tool_calls"][0])
    messages = _with_results(messages, first)
    for _ in range(4):
        reply = _step(gemini, messages)
        if not reply.get("tool_calls"):
            break
        messages = _with_results(messages, reply)
    assert reply.get("content")


def test_groq_continues_a_turn_that_gemini_started(groq, gemini):
    """The other direction: Gemini's signed step goes to Groq, which never sees the signature."""
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}]
    first = _step(gemini, messages)
    assert first.get("tool_calls") and _signature(first["tool_calls"][0])
    messages = _with_results(messages, first)
    for _ in range(4):
        reply = _step(groq, messages)
        if not reply.get("tool_calls"):
            break
        messages = _with_results(messages, reply)
    assert reply.get("content")
