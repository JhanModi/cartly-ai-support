"""Step 4a: PII redaction by provider trust, placeholder restore, log redaction.

Main gateway: a is trusted (like a local model), b has no `trusted` key, so the
fail-safe default (untrusted) applies and b only ever sees redacted text.
fast = [a, b], premium = [b, a].
"""

from __future__ import annotations

import json

import httpx
import pytest

from conftest import BASE_GATEWAY_ENV, TIERS, _stop, provider_a, provider_b, start_gateway
from helpers import chat_body

EMAIL = "jane.doe@example.com"
EMAIL2 = "ops-team@corp.example.org"
PHONE = "+44 20 7946 0958"
CARD = "4111 1111 1111 1111"
SSN = "123-45-6789"
KEY = "gsk_A1b2C3d4E5f6G7h8I9j0K1l2"
IP = "203.0.113.42"
RAW_VALUES = (EMAIL, EMAIL2, PHONE, CARD, SSN, KEY, IP)

TEXT = f"Contact {EMAIL} or {PHONE}. Card {CARD}, SSN {SSN}, key {KEY}, from {IP}."
PLACEHOLDERS = ("[EMAIL_1]", "[PHONE_1]", "[CARD_1]", "[SSN_1]", "[SECRET_1]", "[IPV4_1]")


def _sent_text(fake) -> str:
    """Everything the provider received, as one string (messages, params, all of it)."""
    return json.dumps(fake.last_request()["body"])


def _content(resp: httpx.Response) -> str:
    return resp.json()["choices"][0]["message"]["content"]


def _assert_no_raw(text: str) -> None:
    for v in RAW_VALUES:
        assert v not in text, f"raw PII {v!r} leaked"


def test_untrusted_provider_never_sees_raw_pii_and_client_gets_originals(client, fake_b, gateway):
    resp = client.post("/v1/chat/completions", json=chat_body(TEXT, model="premium"))
    assert resp.status_code == 200
    assert resp.headers["x-gateway-attempts"] == "b:200"

    sent = fake_b.last_request()["body"]["messages"][0]["content"]
    _assert_no_raw(sent)
    for ph in PLACEHOLDERS:
        assert ph in sent

    assert _content(resp) == f"Echo: {TEXT}"  # placeholders restored for this client

    log = gateway.request_log(resp.headers["x-request-id"])
    assert log["pii_redacted"] == {"EMAIL": 1, "PHONE": 1, "CARD": 1, "SSN": 1, "SECRET": 1, "IPV4": 1}
    assert log["pii_restored"] == 6 and log["pii_absent"] == 0
    assert log["pii_mangled_restored"] == 0 and log["pii_mangled_unrestored"] == 0


def test_every_message_and_text_part_is_redacted(client, fake_b):
    body = {
        "model": "premium",
        "messages": [
            {"role": "system", "content": f"Escalate to {EMAIL2}."},
            {"role": "user", "content": [{"type": "text", "text": f"I am {EMAIL}"}]},
        ],
    }
    assert client.post("/v1/chat/completions", json=body).status_code == 200
    sent = _sent_text(fake_b)
    _assert_no_raw(sent)
    assert "[EMAIL_1]" in sent and "[EMAIL_2]" in sent


def test_same_value_gets_the_same_placeholder(client, fake_b):
    client.post("/v1/chat/completions", json=chat_body(f"{EMAIL}, again {EMAIL}, and {EMAIL2}", model="premium"))
    sent = fake_b.last_request()["body"]["messages"][0]["content"]
    assert sent == "[EMAIL_1], again [EMAIL_1], and [EMAIL_2]"


def test_trusted_provider_gets_the_original(client, fake_a, gateway):
    resp = client.post("/v1/chat/completions", json=chat_body(TEXT, model="fast"))
    assert resp.headers["x-gateway-attempts"] == "a:200"
    assert fake_a.last_request()["body"]["messages"][0]["content"] == TEXT
    assert _content(resp) == f"Echo: {TEXT}"
    assert "pii_redacted" not in gateway.request_log(resp.headers["x-request-id"])


def test_failover_untrusted_to_trusted(client, fake_a, fake_b):
    fake_b.configure(fail_status=503)
    resp = client.post("/v1/chat/completions", json=chat_body(TEXT, model="premium"))
    assert resp.headers["x-gateway-attempts"] == "b:503,a:200"
    _assert_no_raw(_sent_text(fake_b))
    assert fake_a.last_request()["body"]["messages"][0]["content"] == TEXT
    assert _content(resp) == f"Echo: {TEXT}"


def test_failover_trusted_to_untrusted(client, fake_a, fake_b):
    fake_a.configure(fail_status=503)
    resp = client.post("/v1/chat/completions", json=chat_body(TEXT, model="fast"))
    assert resp.headers["x-gateway-attempts"] == "a:503,b:200"
    assert fake_a.last_request()["body"]["messages"][0]["content"] == TEXT
    _assert_no_raw(_sent_text(fake_b))
    assert _content(resp) == f"Echo: {TEXT}"


def test_user_param_is_redacted_for_untrusted(client, fake_a, fake_b):
    client.post("/v1/chat/completions", json=chat_body("hi", model="premium", user=EMAIL))
    assert fake_b.last_request()["body"]["user"] == "[EMAIL]"
    client.post("/v1/chat/completions", json=chat_body("hi", model="fast", user=EMAIL))
    assert fake_a.last_request()["body"]["user"] == EMAIL


def test_logs_never_contain_raw_pii(client, fake_a, fake_b, gateway):
    # Upstream error messages that echo PII (from either provider) are redacted in logs too.
    fake_b.configure(fail_status=500, error_message=f"bad request from {EMAIL} card {CARD}")
    fake_a.configure(fail_status=400, error_message=f"rejected {SSN} key {KEY}")
    resp = client.post("/v1/chat/completions", json=chat_body(TEXT, model="premium", user=EMAIL))
    assert resp.status_code >= 400
    _assert_no_raw(resp.text)

    log = gateway.request_log(resp.headers["x-request-id"])
    errors = [a.get("upstream_error", "") for a in log["attempts"]]
    assert "[EMAIL]" in errors[0] and "[CARD]" in errors[0]
    assert "[SSN]" in errors[1] and "[SECRET]" in errors[1]

    # And a successful request through the trusted provider, which gets raw text.
    fake_a.configure()
    fake_b.configure()
    client.post("/v1/chat/completions", json=chat_body(TEXT, model="fast"))
    gateway.request_log(client.post("/v1/chat/completions", json=chat_body("flush")).headers["x-request-id"])
    _assert_no_raw(gateway.log_text())


def test_mangled_and_dropped_placeholders_are_counted(client, fake_b, gateway):
    text = f"From {EMAIL} cc {EMAIL2}, call {PHONE}, SSN {SSN}, card {CARD}"
    fake_b.configure(reply="Reach [email_1] or EMAIL_2 or [PHONE 1]; SSN [SSN_1].")
    resp = client.post("/v1/chat/completions", json=chat_body(text, model="premium"))
    assert resp.status_code == 200
    # Exact and repairable forms are restored; a bare EMAIL_2 is left as is (not guessed).
    assert _content(resp) == f"Reach {EMAIL} or EMAIL_2 or {PHONE}; SSN {SSN}."
    log = gateway.request_log(resp.headers["x-request-id"])
    assert log["pii_restored"] == 1            # [SSN_1]
    assert log["pii_mangled_restored"] == 2    # [email_1], [PHONE 1]
    assert log["pii_mangled_unrestored"] == 1  # EMAIL_2
    assert log["pii_absent"] == 1              # [CARD_1] never came back


def test_literal_placeholder_in_user_text_is_never_restored_to_someone_elses_value(client, fake_b):
    text = f"My template uses [EMAIL_1]; my real address is {EMAIL}."
    resp = client.post("/v1/chat/completions", json=chat_body(text, model="premium"))
    sent = fake_b.last_request()["body"]["messages"][0]["content"]
    assert sent == "My template uses [EMAIL_1]; my real address is [EMAIL_2]."
    assert _content(resp) == f"Echo: {text}"


def test_customer_number_is_not_redacted_by_default(client, fake_b):
    client.post("/v1/chat/completions", json=chat_body("Customer #43532 wants a refund", model="premium"))
    assert fake_b.last_request()["body"]["messages"][0]["content"] == "Customer #43532 wants a refund"


# --- pii_v2 (step 4b): generic secrets, plaintext passwords, bare digit runs ---------

def test_v2_secrets_passwords_and_bare_digits_are_redacted(client, fake_b, gateway):
    text = ("Key sk_test_FAKE_ONLY_7x92kLm83p fails, password: hunter2, call 6175550100 "
            "about ticket 6175550198.")
    resp = client.post("/v1/chat/completions", json=chat_body(text, model="premium"))
    assert resp.status_code == 200
    sent = fake_b.last_request()["body"]["messages"][0]["content"]
    assert sent == "Key [SECRET_1] fails, password: [SECRET_2], call [PHONE_1] about ticket 6175550198."
    assert _content(resp) == f"Echo: {text}"
    log = gateway.request_log(resp.headers["x-request-id"])
    assert log["pii_redacted"] == {"SECRET": 2, "PHONE": 1}


def test_v2_known_safe_lookalikes_are_not_redacted(client, fake_b):
    text = ("The password is incorrect; reset your password via the link. Request "
            "550e8400-e29b-41d4-a716-446655440000, order number 5551234567, invoice no. 900012345678, #3029384756.")
    client.post("/v1/chat/completions", json=chat_body(text, model="premium"))
    assert fake_b.last_request()["body"]["messages"][0]["content"] == text


# ---------------------------------------------------------------------------
# Custom patterns and the judge (own gateways)
# ---------------------------------------------------------------------------

CUSTOM_PII = {"custom": [{"type": "CUSTOMER_ID", "pattern": r"(?i)\bcustomer\s*#\s*\d+"}]}


@pytest.fixture(scope="module")
def custom_gateway(fake_a_service, fake_b_service, tmp_path_factory):
    svc = start_gateway(
        tmp_path_factory.mktemp("pii_custom_gateway"),
        [provider_a(fake_a_service.url), provider_b(fake_b_service.url)],
        {**BASE_GATEWAY_ENV, "GATEWAY_BREAKER_THRESHOLD": "1000"},
        TIERS,
        pii=CUSTOM_PII,
    )
    yield svc
    _stop(svc.process)


def test_custom_pattern_from_config(custom_gateway, fake_a, fake_b):
    text = f"Customer #43532 ({EMAIL}) wants a refund"
    with httpx.Client(base_url=custom_gateway.url, timeout=15) as c:
        resp = c.post("/v1/chat/completions", json=chat_body(text, model="premium"))
    assert fake_b.last_request()["body"]["messages"][0]["content"] == "[CUSTOMER_ID_1] ([EMAIL_1]) wants a refund"
    assert _content(resp) == f"Echo: {text}"
    log = custom_gateway.request_log(resp.headers["x-request-id"])
    assert log["pii_redacted"] == {"CUSTOMER_ID": 1, "EMAIL": 1}
    assert "43532" not in custom_gateway.log_text()
    startup = custom_gateway.wait_for_log(lambda l: l.get("event") == "pii_redaction")
    assert startup["custom_types"] == ["CUSTOMER_ID"]
    assert startup["untrusted_providers"] == ["b"] and startup["trusted_providers"] == ["a"]


def test_untrusted_judge_only_sees_redacted_text(fake_a_service, fake_b_service, fake_a, fake_b, tmp_path):
    gw = start_gateway(
        tmp_path,
        [provider_a(fake_a_service.url, trusted=False), provider_b(fake_b_service.url)],
        {**BASE_GATEWAY_ENV, "GATEWAY_BREAKER_THRESHOLD": "1000",
         "GATEWAY_AUTO_ROUTER": "llm_judge", "GATEWAY_JUDGE_TIMEOUT_MS": "2000"},
        TIERS,
    )
    try:
        fake_a.configure(reply="FAST")
        with httpx.Client(base_url=gw.url, timeout=15) as c:
            resp = c.post("/v1/chat/completions", json=chat_body(f"Email {EMAIL} a quick hello", model="auto"))
        assert resp.status_code == 200
        assert resp.headers["x-gateway-route"] == "auto>fast:llm_judge/verdict"
        judge_body, served_body = (json.dumps(b) for b in fake_a.requests())
        assert EMAIL not in judge_body and "[EMAIL_1]" in judge_body
        assert EMAIL not in served_body
        assert _content(resp) == "FAST"
    finally:
        _stop(gw.process)
