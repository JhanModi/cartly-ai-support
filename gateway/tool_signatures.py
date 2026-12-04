"""Gemini thought signatures on tool calls, per provider.

Gemini 3 models attach an opaque signature to tool calls in their OpenAI-compatible replies
(`tool_calls[].extra_content.google.thought_signature`; in a parallel batch only the first
call carries one). The client must send it back unchanged with the conversation history. In
the current turn (everything after the last user message), the first tool call of each
assistant step must carry its signature, or Gemini rejects the request with a 400.

The gateway passes replies through untouched, so signatures reach the client as-is. When
sending history upstream, per provider (`thought_signatures` in providers.toml):

- Providers without the flag never see `extra_content`: other providers may reject unknown
  fields, and the signatures mean nothing to them.
- Providers with the flag get every signature unchanged. A tool call in the current turn
  that has no signature was written by another provider (failover mid-conversation), so it
  gets Google's documented placeholder for calls from a different model. Without it, one
  rate-limited step on Groq would make every later Gemini step in that turn fail.

The caller's message list is never modified; a changed copy is returned when needed.
"""

from __future__ import annotations

import copy
from typing import Any

EXTRA = "extra_content"
# Google's documented value for tool calls that did not come from this Gemini conversation.
OTHER_MODEL_SIGNATURE = "skip_thought_signature_validator"


def _calls(message: dict) -> list[dict]:
    calls = message.get("tool_calls")
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def _signature(call: dict) -> Any:
    extra = call.get(EXTRA)
    google = extra.get("google") if isinstance(extra, dict) else None
    return google.get("thought_signature") if isinstance(google, dict) else None


def _current_turn_start(messages: list[dict]) -> int:
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], dict) and messages[i].get("role") == "user":
            return i + 1
    return 0


def for_provider(messages: list[dict], keep_signatures: bool) -> list[dict]:
    if not keep_signatures:
        if not any(isinstance(m, dict) and (EXTRA in m or any(EXTRA in c for c in _calls(m))) for m in messages):
            return messages
        out = copy.deepcopy(messages)
        for m in out:
            if isinstance(m, dict):
                m.pop(EXTRA, None)
                for c in _calls(m):
                    c.pop(EXTRA, None)
        return out

    start = _current_turn_start(messages)
    missing = [i for i in range(start, len(messages))
               if isinstance(messages[i], dict) and messages[i].get("role") == "assistant"
               and _calls(messages[i]) and not _signature(_calls(messages[i])[0])]
    if not missing:
        return messages
    out = copy.deepcopy(messages)
    for i in missing:
        first = _calls(out[i])[0]
        extra = first.get(EXTRA) if isinstance(first.get(EXTRA), dict) else {}
        google = extra.get("google") if isinstance(extra.get("google"), dict) else {}
        first[EXTRA] = {**extra, "google": {**google, "thought_signature": OTHER_MODEL_SIGNATURE}}
    return out
