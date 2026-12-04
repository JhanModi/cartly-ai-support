"""PII detection and reversible redaction (stdlib only).

Detectors: EMAIL, PHONE, CARD (Luhn-checked), IPV4, SSN (US, dashed), SECRET (vendor API
keys, private keys, generic high-entropy tokens near a secret word or with a
word_live_/word_test_/word_prod_ prefix, plaintext passwords after "password:" etc.),
plus custom patterns from providers.toml [pii].custom.
Bare 10-15 digit runs are PHONE unless an order/ticket/invoice/ref/... word or "#" comes
right before them (when unsure, redact; decisions D4b.3).
Not detected: person names (needs NER; see decisions D4b.5). Internal ids such as
"Customer #43532" are not redacted unless a custom pattern says so.

Reversible redaction (per request): each distinct value becomes a typed placeholder
([EMAIL_1], [PHONE_2], ...). After the response, only placeholders created for THIS
request are restored. The mapping lives in the Redactor object (request memory) and is
never logged. Logs use one-way redaction ([EMAIL]).
"""

from __future__ import annotations

import copy
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

PII_DETECTORS_VERSION = "pii_v2"

TYPE_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]*")
BUILTIN_TYPES = ("SECRET", "EMAIL", "CARD", "SSN", "IPV4", "PHONE")


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    type: str
    value: str


@dataclass(frozen=True)
class Detector:
    type: str
    pattern: re.Pattern
    validate: Callable[[str, str, int], bool] | None = None  # (value, text, start) -> keep?
    group: int = 0  # which regex group is the PII value


# --------------------------------------------------------------------- validators

def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _card_ok(value: str, text: str, start: int) -> bool:
    digits = re.sub(r"[ -]", "", value)
    return 13 <= len(digits) <= 19 and luhn_ok(digits)


_VERSION_WORD_RE = re.compile(r"(?:\bv|\bversion|\brelease|\bbuild|\bver\.?)\s*$", re.IGNORECASE)


def _ipv4_ok(value: str, text: str, start: int) -> bool:
    # "v1.2.3.4", "release 1.2.3.4": a version number, not an address.
    return not _VERSION_WORD_RE.search(text[max(0, start - 12):start])


def _intl_phone_ok(value: str, text: str, start: int) -> bool:
    n = sum(ch.isdigit() for ch in value)
    return 8 <= n <= 15  # E.164 allows at most 15 digits


# Bare digit runs: a known-safe reference word (or "#") right before the number, with at
# most three filler words between ("order number is 5551234567", "invoice no. 9000123").
# "account" is deliberately not here: an account number is financial data (D4b.3).
_DIGIT_RUN_CARVE_OUT_RE = re.compile(
    r"(?:(?<![A-Za-z])(?i:order|ticket|invoice|ref|reference|tracking|case)(?i:s)?"
    r"(?:[\s:#.-]*(?i:no|nr|number|num|id|is|was|the)(?![A-Za-z])){0,3}[\s:#.-]*|#\s*)$")


def _bare_digits_ok(value: str, text: str, start: int) -> bool:
    return not _DIGIT_RUN_CARVE_OUT_RE.search(text[max(0, start - 60):start])


def shannon_entropy(s: str) -> float:
    """Bits per character of the string's own character distribution."""
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values())


GENERIC_SECRET_MIN_ENTROPY = 3.5   # set on in-sample rows only (D4b.1)
GENERIC_SECRET_CONTEXT_CHARS = 30
_SECRET_PREFIX_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{1,15}_(?i:live|test|prod)_")
# A secret word just before the token: "api_key=", "X-API-Key:", "my token is", "apiKey".
_SECRET_CONTEXT_RE = re.compile(
    r"(?<![A-Za-z])(?i:apikey|api|key|token|secret|password|passwd|pwd|bearer|credential)(?i:s)?(?![a-z])")


def _generic_secret_ok(value: str, text: str, start: int) -> bool:
    if not (any(c.isalpha() for c in value) and any(c.isdigit() for c in value)):
        return False
    if shannon_entropy(value) < GENERIC_SECRET_MIN_ENTROPY:
        return False
    if _SECRET_PREFIX_RE.match(value):
        return True
    before = text[max(0, start - GENERIC_SECRET_CONTEXT_CHARS):start].rsplit("\n", 1)[-1]
    return bool(_SECRET_CONTEXT_RE.search(before))


# After "password is/was", these words describe the password instead of being it
# ("the password is incorrect", "your password was reset"). Not applied after ":" or "=".
_PASSWORD_NOT_A_VALUE = frozenset("""
    a an the not no never now still also only very really too being been
    incorrect wrong invalid correct valid required optional missing empty blank
    expired reset changed updated saved stored set sent hashed encrypted protected
    weak strong short long same different case-sensitive accepted rejected visible hidden
""".split())
_PASSWORD_VERB_BEFORE_RE = re.compile(r"(?i:\b(?:is|was))\s*[\"'`]?$")


def _password_ok(value: str, text: str, start: int) -> bool:
    if _PASSWORD_VERB_BEFORE_RE.search(text[max(0, start - 8):start]):
        return value.lower() not in _PASSWORD_NOT_A_VALUE
    return True


# --------------------------------------------------------------------- built-in patterns

_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"

BUILTIN_DETECTORS: tuple[Detector, ...] = (
    # Secrets first: they can contain digit runs or '@'-free text other detectors would split.
    Detector("SECRET", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    Detector("SECRET", re.compile(r"(?<![\w-])gsk_[A-Za-z0-9]{20,}")),
    Detector("SECRET", re.compile(r"(?<![\w-])sk-(?:proj-|ant-(?:api\d\d-)?|live-|test-)?[A-Za-z0-9_-]{20,}")),
    Detector("SECRET", re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])")),
    Detector("SECRET", re.compile(r"(?<![\w-])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    Detector("SECRET", re.compile(r"(?<![\w-])xox[abprs]-[A-Za-z0-9-]{10,}")),
    Detector("SECRET", re.compile(r"(?<![\w-])AIza[0-9A-Za-z_-]{35}(?![\w-])")),
    Detector("SECRET", re.compile(r"(?<![\w-])eyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")),
    Detector("SECRET", re.compile(r"(?i:\bbearer)\s+([A-Za-z0-9._~+/=-]{20,})"), group=1),
    # Plaintext password after password/passwd/pwd/passcode + ":" "=" "is" "was": the next
    # token, whatever its length or entropy (quotes and trailing punctuation not included).
    Detector("SECRET", re.compile(
        r"(?<![A-Za-z])(?i:password|passwd|pwd|passcode)\s*(?:[:=]|(?i:is|was)(?=\s))\s*[\"'`]?"
        r"([^\s\"'`]*[^\s\"'`.,;:!?)])"), _password_ok, group=1),
    # Generic: 20+ chars mixing letters and digits, high entropy, and a secret word just
    # before it or a word_live_ / word_test_ / word_prod_ prefix (D4b.1).
    Detector("SECRET", re.compile(r"(?<![A-Za-z0-9_+-])[A-Za-z0-9][A-Za-z0-9_+-]{19,}={0,2}(?![A-Za-z0-9_+=-])"),
             _generic_secret_ok),
    Detector("EMAIL", re.compile(
        r"(?<![\w.+%-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")),
    # Cards as printed: 13-19 digits unbroken, groups of 4 (last group 1-4), or Amex 4-6-5.
    Detector("CARD", re.compile(
        r"(?<![\d-])(?:\d{13,19}|\d{4}(?:[ -]\d{4}){2,3}(?:[ -]\d{1,3})?|\d{4}[ -]\d{6}[ -]\d{5})(?![\d-])"),
        _card_ok),
    Detector("SSN", re.compile(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])")),
    # Not part of a longer dotted run (1.2.3.4.5), but a sentence-ending "." is fine.
    Detector("IPV4", re.compile(rf"(?<!\d)(?<!\d\.)(?:{_OCTET}\.){{3}}{_OCTET}(?!\.?\d)"), _ipv4_ok),
    # International: +CC then 2-5 groups.
    Detector("PHONE", re.compile(r"(?<![\w+])\+\d{1,3}(?:[ .-]?\(?\d{1,4}\)?){2,5}(?!\d)"), _intl_phone_ok),
    # North American formatted: (303) 555-0142, 720-555-0199, 720.555.0123.
    Detector("PHONE", re.compile(r"(?<![\w(])(?:\(\d{3}\)\s?|\d{3}[-.])\d{3}[-.]\d{4}(?![\d-])")),
    # Bare 10-15 digit run: PHONE unless a reference word or "#" is right before it (D4b.3).
    # Luhn-valid runs were already taken by CARD above.
    Detector("PHONE", re.compile(r"(?<![\w.+/-])\d{10,15}(?![\w-]|[.,]\d)"), _bare_digits_ok),
)


def compile_custom(custom: list[tuple[str, str]]) -> tuple[Detector, ...]:
    """Custom detectors from config; validated by gateway.config at startup."""
    return tuple(Detector(t, re.compile(p)) for t, p in custom)


# --------------------------------------------------------------------- detection

def find_spans(text: str, detectors: tuple[Detector, ...]) -> list[Span]:
    """Non-overlapping spans. Earlier detectors win overlaps, then longer spans."""
    candidates: list[tuple[int, int, int, Span]] = []
    for rank, det in enumerate(detectors):
        for m in det.pattern.finditer(text):
            start, end = m.span(det.group)
            if start == end:
                continue
            value = text[start:end]
            if det.validate and not det.validate(value, text, start):
                continue
            candidates.append((rank, start, -(end - start), Span(start, end, det.type, value)))
    candidates.sort()
    taken: list[Span] = []
    for _, _, _, span in candidates:
        if all(span.end <= t.start or span.start >= t.end for t in taken):
            taken.append(span)
    return sorted(taken, key=lambda s: s.start)


def detectors_for(custom: tuple[Detector, ...]) -> tuple[Detector, ...]:
    """Secrets first, then company-specific ids, then the generic types."""
    secrets = tuple(d for d in BUILTIN_DETECTORS if d.type == "SECRET")
    rest = tuple(d for d in BUILTIN_DETECTORS if d.type != "SECRET")
    return secrets + custom + rest


DEFAULT_DETECTORS = detectors_for(())


def redact_one_way(text: str, detectors: tuple[Detector, ...] = DEFAULT_DETECTORS) -> str:
    """For logs: replace every detection with [TYPE]. Not reversible."""
    spans = find_spans(text, detectors)
    if not spans:
        return text
    out, pos = [], 0
    for s in spans:
        out.append(text[pos:s.start])
        out.append(f"[{s.type}]")
        pos = s.end
    out.append(text[pos:])
    return "".join(out)


def redact_obj_one_way(obj: Any, detectors: tuple[Detector, ...] = DEFAULT_DETECTORS) -> Any:
    """Recursively one-way-redact every string (keys included) in a JSON-like object."""
    if isinstance(obj, str):
        return redact_one_way(obj, detectors)
    if isinstance(obj, dict):
        return {redact_obj_one_way(k, detectors) if isinstance(k, str) else k:
                redact_obj_one_way(v, detectors) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj_one_way(v, detectors) for v in obj]
    return obj


# --------------------------------------------------------------------- reversible redaction

PLACEHOLDER_RE = re.compile(r"\[([A-Z][A-Z0-9_]*?)_(\d+)\]")
# Bracketed but altered: case, space or hyphen instead of "_", padding inside the brackets.
_LOOSE_BRACKETED_RE = re.compile(r"\[\s*([A-Za-z][A-Za-z0-9_]*?)[\s_-]+(\d+)\s*\]")


@dataclass
class RestoreStats:
    restored: int = 0
    mangled_restored: int = 0
    mangled_unrestored: int = 0
    absent: int = 0

    def as_log(self) -> dict:
        return {"pii_restored": self.restored, "pii_mangled_restored": self.mangled_restored,
                "pii_mangled_unrestored": self.mangled_unrestored, "pii_absent": self.absent}


@dataclass
class Redactor:
    """Per-request, reversible. Holds the placeholder -> value mapping in memory only."""

    detectors: tuple[Detector, ...] = DEFAULT_DETECTORS
    _by_value: dict[tuple[str, str], str] = field(default_factory=dict, repr=False)
    _by_placeholder: dict[str, str] = field(default_factory=dict, repr=False)
    _next: Counter = field(default_factory=Counter, repr=False)
    counts: Counter = field(default_factory=Counter)  # placeholders created, per type

    def __repr__(self) -> str:  # never show values, even in tracebacks
        return f"Redactor(placeholders={sum(self.counts.values())})"

    @property
    def active(self) -> bool:
        return bool(self._by_placeholder)

    def _reserve_existing(self, texts: list[str]) -> None:
        """Placeholder-shaped text already in the request: number ours above it,
        so a user's literal "[EMAIL_1]" is never 'restored' into someone's address."""
        for t in texts:
            for m in PLACEHOLDER_RE.finditer(t):
                self._next[m.group(1)] = max(self._next[m.group(1)], int(m.group(2)))

    def _placeholder(self, span: Span) -> str:
        key = (span.type, span.value)
        if key not in self._by_value:
            self._next[span.type] += 1
            ph = f"[{span.type}_{self._next[span.type]}]"
            self._by_value[key] = ph
            self._by_placeholder[ph] = span.value
            self.counts[span.type] += 1
        return self._by_value[key]

    def redact_text(self, text: str) -> str:
        spans = find_spans(text, self.detectors)
        if not spans:
            return text
        out, pos = [], 0
        for s in spans:
            out.append(text[pos:s.start])
            out.append(self._placeholder(s))
            pos = s.end
        out.append(text[pos:])
        return "".join(out)

    def redact_messages(self, messages: list[dict]) -> list[dict]:
        texts = []
        for m in messages:
            c = m.get("content")
            if isinstance(c, str):
                texts.append(c)
            elif isinstance(c, list):
                texts.extend(p["text"] for p in c if isinstance(p, dict) and isinstance(p.get("text"), str))
        self._reserve_existing(texts)
        out = copy.deepcopy(messages)
        for m in out:
            c = m.get("content")
            if isinstance(c, str):
                m["content"] = self.redact_text(c)
            elif isinstance(c, list):
                for part in c:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        part["text"] = self.redact_text(part["text"])
        return out

    def restore_text(self, text: str, stats: RestoreStats, seen: set[str]) -> str:
        def exact(m: re.Match) -> str:
            ph = m.group(0)
            if ph in self._by_placeholder:
                stats.restored += 1
                seen.add(ph)
                return self._by_placeholder[ph]
            return ph

        text = PLACEHOLDER_RE.sub(exact, text)

        def loose(m: re.Match) -> str:
            ph = f"[{re.sub(r'[\s-]+', '_', m.group(1).strip()).upper()}_{m.group(2)}]"
            if ph in self._by_placeholder:
                stats.mangled_restored += 1
                seen.add(ph)
                return self._by_placeholder[ph]
            return m.group(0)

        text = _LOOSE_BRACKETED_RE.sub(loose, text)

        # Still-visible forms we can't safely restore: "EMAIL_1", "[EMAIL_1", "EMAIL_1]".
        for ph in self._by_placeholder:
            if ph in seen:
                continue
            inner = re.escape(ph[1:-1])
            if re.search(rf"(?<![A-Za-z0-9_]){inner}(?![0-9])", text, re.IGNORECASE):
                stats.mangled_unrestored += 1
                seen.add(ph)
        return text

    def restore_response(self, data: dict) -> RestoreStats:
        """Restore placeholders in choices[].message.content, in place."""
        stats, seen = RestoreStats(), set()
        for choice in data.get("choices") or []:
            msg = choice.get("message") if isinstance(choice, dict) else None
            if isinstance(msg, dict) and isinstance(msg.get("content"), str):
                msg["content"] = self.restore_text(msg["content"], stats, seen)
        stats.absent = len(set(self._by_placeholder) - seen)
        return stats
