"""Tool calling passes through the gateway (Cartly phase 2), with PII protection.

Main gateway: a is trusted, b is untrusted; fast = [a, b], premium = [b, a].
"""

from __future__ import annotations

import json

TOOLS = [{"type": "function", "function": {
    "name": "get_order", "description": "Look up an order",
    "parameters": {"type": "object", "properties": {"order_number": {"type": "string"}},
                   "required": ["order_number"]}}}]
EMAIL = "hannah.brooks@example.com"
PHONE = "+44 20 7946 0958"


def _history(email: str = EMAIL) -> list[dict]:
    return [
        {"role": "system", "content": "You are a support agent."},
        {"role": "user", "content": f"Where is order CLTQ67571? Contact me at {email}."},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "get_order", "arguments": json.dumps({"order_number": "CLTQ67571", "email": email})}}]},
        {"role": "tool", "tool_call_id": "call_1",
         "content": json.dumps({"status": "processing", "phone": PHONE, "contact": email})},
    ]


def test_tools_and_tool_choice_are_forwarded(client, fake_a):
    fake_a.configure(script=[{"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67571"}}]}])
    resp = client.post("/v1/chat/completions", json={
        "model": "fast", "messages": [{"role": "user", "content": "Where is CLTQ67571?"}],
        "tools": TOOLS, "tool_choice": "auto", "parallel_tool_calls": False})
    assert resp.status_code == 200, resp.text
    sent = fake_a.last_request()["body"]
    assert sent["tools"] == TOOLS and sent["tool_choice"] == "auto" and sent["parallel_tool_calls"] is False

    choice = resp.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls" and choice["message"]["content"] is None
    call = choice["message"]["tool_calls"][0]
    assert call["function"]["name"] == "get_order"
    assert json.loads(call["function"]["arguments"]) == {"order_number": "CLTQ67571"}


def test_tool_history_reaches_a_trusted_provider_unchanged(client, fake_a):
    history = _history()
    resp = client.post("/v1/chat/completions", json={"model": "fast", "messages": history, "tools": TOOLS})
    assert resp.status_code == 200, resp.text
    assert fake_a.last_request()["body"]["messages"] == history


def test_untrusted_provider_never_sees_pii_in_tool_messages_or_arguments(client, fake_b, gateway):
    resp = client.post("/v1/chat/completions", json={"model": "premium", "messages": _history(), "tools": TOOLS})
    assert resp.status_code == 200, resp.text
    sent = fake_b.last_request()["body"]["messages"]
    text = json.dumps(sent)
    assert EMAIL not in text and PHONE not in text
    args = json.loads(sent[2]["tool_calls"][0]["function"]["arguments"])
    assert args == {"order_number": "CLTQ67571", "email": "[EMAIL_1]"}   # same value, same placeholder
    tool_result = json.loads(sent[3]["content"])
    assert tool_result == {"status": "processing", "phone": "[PHONE_1]", "contact": "[EMAIL_1]"}
    assert sent[3]["tool_call_id"] == "call_1" and sent[2]["tool_calls"][0]["id"] == "call_1"
    log = gateway.request_log(resp.headers["x-request-id"])
    assert log["pii_redacted"] == {"EMAIL": 1, "PHONE": 1}
    assert log["tools"] == 1


def test_placeholders_in_returned_tool_call_arguments_are_restored(client, fake_b, gateway):
    tricky = "o.brien+cartly@example.com"
    fake_b.configure(script=[{"tool_calls": [
        {"name": "send_note", "arguments": {"to": "[EMAIL_1]", "note": "Call [PHONE_1] about [EMAIL_1]"}}]}])
    resp = client.post("/v1/chat/completions", json={
        "model": "premium", "tools": TOOLS,
        "messages": [{"role": "user", "content": f"Email {tricky} or call {PHONE}."}]})
    assert resp.status_code == 200, resp.text
    sent = fake_b.last_request()["body"]["messages"][0]["content"]
    assert tricky not in sent and PHONE not in sent

    args = json.loads(resp.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    assert args == {"to": tricky, "note": f"Call {PHONE} about {tricky}"}
    log = gateway.request_log(resp.headers["x-request-id"])
    assert log["pii_restored"] == 3 and log["pii_absent"] == 0 and log["tool_calls"] == 1


def test_literal_placeholder_in_tool_arguments_is_never_restored(client, fake_b):
    history = _history()
    history[2]["tool_calls"][0]["function"]["arguments"] = json.dumps({"template": "[EMAIL_1]", "to": EMAIL})
    fake_b.configure(script=[{"content": "Use [EMAIL_1] and [EMAIL_2]."}])
    resp = client.post("/v1/chat/completions", json={"model": "premium", "messages": history, "tools": TOOLS})
    sent_args = json.loads(fake_b.last_request()["body"]["messages"][2]["tool_calls"][0]["function"]["arguments"])
    assert sent_args == {"template": "[EMAIL_1]", "to": "[EMAIL_2]"}
    assert resp.json()["choices"][0]["message"]["content"] == f"Use [EMAIL_1] and {EMAIL}."


def test_non_json_arguments_are_redacted_as_text(client, fake_b):
    history = _history()
    history[2]["tool_calls"][0]["function"]["arguments"] = f"not json, {EMAIL}"
    assert client.post("/v1/chat/completions",
                       json={"model": "premium", "messages": history, "tools": TOOLS}).status_code == 200
    args = fake_b.last_request()["body"]["messages"][2]["tool_calls"][0]["function"]["arguments"]
    assert args == "not json, [EMAIL_1]"


# ---------------------------------------------------------------- Gemini thought signatures
# b plays Gemini 3 (thought_signatures = true in providers.toml); a is a provider without it.

import httpx  # noqa: E402
import pytest  # noqa: E402

from conftest import BASE_GATEWAY_ENV, TIERS, _stop, provider_a, provider_b, start_gateway  # noqa: E402

SIG_KEY = "Cq8CAa1j9xQ+u3lK0d7m/NYtR2Pz8wq4Hc5Vb1sL6eF0gTkUo9iJ3yXnA7rB2DzW=="   # looks like a real one


@pytest.fixture(scope="module")
def sig_gateway(fake_a_service, fake_b_service, tmp_path_factory):
    svc = start_gateway(
        tmp_path_factory.mktemp("sig_gateway"),
        [provider_a(fake_a_service.url), provider_b(fake_b_service.url, thought_signatures=True)],
        {**BASE_GATEWAY_ENV, "GATEWAY_BREAKER_THRESHOLD": "1000"},
        TIERS,
    )
    yield svc
    _stop(svc.process)


@pytest.fixture
def sig_client(sig_gateway, fake_a, fake_b):
    with httpx.Client(base_url=sig_gateway.url, timeout=15) as c:
        yield c


def _first_step() -> list[dict]:
    return [{"role": "system", "content": "You are a support agent."},
            {"role": "user", "content": "Where is order CLTQ67571?"}]


def _signature(call: dict):
    return ((call.get("extra_content") or {}).get("google") or {}).get("thought_signature")


def test_the_fake_rejects_a_missing_signature(fake_b):
    """Sanity check of the test double itself, without the gateway."""
    fake_b.configure(thought_signatures=True)
    history = _first_step() + [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "get_order", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"}]
    r = httpx.post(f"{fake_b.url}/v1/chat/completions", json={"model": "m", "messages": history}, timeout=5)
    assert r.status_code == 400 and "thought_signature" in r.text


def test_signatures_reach_the_client_and_go_back_unchanged(sig_client, fake_b):
    fake_b.configure(thought_signatures=True, script=[
        {"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67571"}},
                        {"name": "get_order", "arguments": {"order_number": "CLTQ67572"}}]},
        {"tool_calls": [{"name": "get_order", "arguments": {"order_number": "CLTQ67573"}}]},
        {"content": "It ships Dec 20."}])
    messages = _first_step()
    for step in range(2):
        r = sig_client.post("/v1/chat/completions", json={"model": "premium", "messages": messages, "tools": TOOLS})
        assert r.status_code == 200, r.text
        reply = r.json()["choices"][0]["message"]
        assert _signature(reply["tool_calls"][0]), "signature reaches the client"
        messages = messages + [reply] + [
            {"role": "tool", "tool_call_id": c["id"], "content": json.dumps({"status": "processing"})}
            for c in reply["tool_calls"]]
    r = sig_client.post("/v1/chat/completions", json={"model": "premium", "messages": messages, "tools": TOOLS})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "It ships Dec 20."

    # The provider got every assistant step back exactly as it sent it.
    sent = fake_b.last_request()["body"]["messages"]
    assert [m for m in sent if m["role"] == "assistant"] == [m for m in messages if m["role"] == "assistant"]


def test_a_step_from_another_provider_gets_googles_placeholder(sig_client, fake_b):
    """Failover mid-turn: an earlier step was answered by a provider without signatures."""
    fake_b.configure(thought_signatures=True)
    old_turn = [{"role": "assistant", "content": None, "tool_calls": [
        {"id": "old", "type": "function", "function": {"name": "get_order", "arguments": "{}"},
         "extra_content": {"google": {"thought_signature": SIG_KEY}}}]},
        {"role": "tool", "tool_call_id": "old", "content": "{}"},
        {"role": "assistant", "content": "Done."}]
    unsigned = [{"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "get_order", "arguments": "{}"}},
        {"id": "c2", "type": "function", "function": {"name": "get_order", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"},
        {"role": "tool", "tool_call_id": "c2", "content": "{}"}]
    messages = _first_step() + old_turn + [{"role": "user", "content": "And my other order?"}] + unsigned
    r = sig_client.post("/v1/chat/completions", json={"model": "premium", "messages": messages, "tools": TOOLS})
    assert r.status_code == 200, r.text

    sent = fake_b.last_request()["body"]["messages"]
    first, second = sent[-3]["tool_calls"]
    assert _signature(first) == "skip_thought_signature_validator" and "extra_content" not in second
    assert sent[2] == old_turn[0]           # earlier turn untouched, its signature byte-identical
    assert "extra_content" not in messages[-3]["tool_calls"][0]   # the client's copy isn't changed


def test_providers_without_the_flag_never_see_signatures(sig_client, fake_a):
    fake_a.configure(strict_tool_calls=True)   # rejects unknown tool-call fields, like Groq
    messages = _first_step() + [
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "get_order", "arguments": "{}"},
             "extra_content": {"google": {"thought_signature": SIG_KEY}}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"}]
    r = sig_client.post("/v1/chat/completions", json={"model": "fast", "messages": messages, "tools": TOOLS})
    assert r.status_code == 200, r.text
    assert "extra_content" not in json.dumps(fake_a.last_request()["body"])
