"""PII protection for tool calling: assistant tool_calls arguments in, and out.

Text content of every message (role "tool" included) is redacted by Redactor.redact_messages
as before. This module adds the one place PII can hide outside `content`: the JSON string
in `tool_calls[].function.arguments`, both in the request history and in the reply.

Arguments are handled as JSON when they parse: every string value (and key) is redacted or
restored on its own and the object is re-serialised, so a restored value with a quote or
backslash can't break the JSON. Arguments that don't parse are treated as plain text.

Why a separate module: gateway/pii.py is frozen (pii_v2) while its user holdout round is
pending; any edit there changes the detector fingerprint. This module only uses the
Redactor's per-request mapping, never logs values, and adds no detectors.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from gateway.pii import PLACEHOLDER_RE, Redactor, RestoreStats


def _map_strings(obj: Any, fn: Callable[[str], str]) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, dict):
        return {(fn(k) if isinstance(k, str) else k): _map_strings(v, fn) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_map_strings(v, fn) for v in obj]
    return obj


def _map_arguments(arguments: str, fn: Callable[[str], str]) -> str:
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return fn(arguments)
    return json.dumps(_map_strings(parsed, fn), ensure_ascii=False)


def _tool_calls(message: Any) -> list[dict]:
    calls = message.get("tool_calls") if isinstance(message, dict) else None
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def _arguments_of(call: dict) -> str | None:
    fn = call.get("function")
    args = fn.get("arguments") if isinstance(fn, dict) else None
    return args if isinstance(args, str) else None


def redact_messages(redactor: Redactor, messages: list[dict]) -> list[dict]:
    """Redactor.redact_messages plus the arguments of assistant tool_calls."""
    arg_texts = [a for m in messages for c in _tool_calls(m) if (a := _arguments_of(c)) is not None]
    # A literal placeholder typed into arguments must never be "restored" into a real value.
    for t in arg_texts:
        for m in PLACEHOLDER_RE.finditer(t):
            redactor._next[m.group(1)] = max(redactor._next[m.group(1)], int(m.group(2)))
    out = redactor.redact_messages(messages)
    for m in out:
        for call in _tool_calls(m):
            args = _arguments_of(call)
            if args is not None:
                call["function"]["arguments"] = _map_arguments(args, redactor.redact_text)
    return out


def restore_response(redactor: Redactor, data: dict) -> RestoreStats:
    """Restore placeholders in choices[].message.content and tool_calls arguments, in place."""
    stats, seen = RestoreStats(), set()
    restore = lambda text: redactor.restore_text(text, stats, seen)  # noqa: E731
    for choice in data.get("choices") or []:
        msg = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(msg, dict):
            continue
        if isinstance(msg.get("content"), str):
            msg["content"] = restore(msg["content"])
        for call in _tool_calls(msg):
            args = _arguments_of(call)
            if args is not None:
                call["function"]["arguments"] = _map_arguments(args, restore)
    stats.absent = len(set(redactor._by_placeholder) - seen)
    return stats


def tool_text(messages: list[dict], tools: list | None) -> str:
    """Tool definitions and call arguments as text, for the prompt-size estimate."""
    parts = [json.dumps(tools)] if tools else []
    parts += [a for m in messages for c in _tool_calls(m) if (a := _arguments_of(c)) is not None]
    return "\n".join(parts)


def count_tool_calls(data: dict) -> int:
    return sum(len(_tool_calls(c.get("message"))) for c in data.get("choices") or [] if isinstance(c, dict))
