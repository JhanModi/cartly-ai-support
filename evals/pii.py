"""PII detector eval: precision and recall per type, in-sample vs out-of-sample.

    uv run python -m evals.pii                    # in-sample rows only (source != "user")
    uv run python -m evals.pii --final            # also the out-of-sample rows (source == "user"), once

Rows (evals/pii.jsonl), one JSON object per line:
    {"id": "u01", "source": "user", "text": "...",
     "entities": [{"type": "EMAIL", "value": "a@b.co"}, {"type": "PHONE", "value": "555-0100", "occurrence": 2}],
     "note": "optional"}
`value` must appear in `text`; `occurrence` (default 1) picks which appearance when it repeats.
A row with "entities": [] is a negative: any detection in it is a false positive.

Scoring is strict: a detection counts only with the exact span and type. Two extra views:
- "covered": the expected text is fully inside detected spans of ANY type, so it was
  redacted even if mislabelled (the privacy view; a phone caught as CARD still doesn't leak);
- boundary / wrong-type errors are listed apart from plain misses.
Types with no detector (NAME, or a custom type the config doesn't define) are reported
in a "no detector" bucket with recall 0, never silently dropped.

Holdout discipline (step 4a): the detectors were frozen in a commit before any "user"
row existed. The out-of-sample group is scored only with --final, only from a clean
gateway/pii.py, once per detector fingerprint, and every --final run is appended to
evals/pii_runs.jsonl (a --force re-run is allowed and recorded as forced). Changing a
detector after seeing those results means a new PII_DETECTORS_VERSION.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import inspect
import json
import math
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from gateway import pii as pii_mod
from gateway.config import ConfigError, parse_pii_config
from gateway.pii import BUILTIN_TYPES, PII_DETECTORS_VERSION, TYPE_NAME_RE, compile_custom, detectors_for, find_spans

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FILE = Path(__file__).with_name("pii.jsonl")
DEFAULT_RUNS_FILE = Path(__file__).with_name("pii_runs.jsonl")
DEFAULT_PROVIDERS_FILE = ROOT / "providers.toml"
FROZEN_PATHS = ("gateway/pii.py",)
USER_SOURCE = "user"
GROUPS = (("in-sample", lambda r: r.source != USER_SOURCE), ("out-of-sample", lambda r: r.source == USER_SOURCE))


class EvalFileError(ValueError):
    pass


@dataclass(frozen=True)
class Expected:
    type: str
    value: str
    start: int
    end: int


@dataclass
class Row:
    id: str
    source: str
    text: str
    expected: list[Expected]
    note: str = ""


def _find_occurrence(text: str, value: str, occurrence: int) -> int:
    pos = -1
    for _ in range(occurrence):
        pos = text.find(value, pos + 1)
        if pos < 0:
            return -1
    return pos


def load_rows(path: Path) -> list[Row]:
    rows, ids = [], set()
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        where = f"line {n}"
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise EvalFileError(f"{where}: invalid JSON ({e})") from None
        if not isinstance(obj, dict):
            raise EvalFileError(f"{where}: expected an object")
        rid, source, text, ents = obj.get("id"), obj.get("source"), obj.get("text"), obj.get("entities")
        if not isinstance(rid, str) or not rid:
            raise EvalFileError(f"{where}: id must be a non-empty string")
        where = f"line {n} ({rid})"
        if rid in ids:
            raise EvalFileError(f"{where}: duplicate id")
        ids.add(rid)
        if not isinstance(source, str) or not source:
            raise EvalFileError(f'{where}: source must be a non-empty string (your rows: "user")')
        if not isinstance(text, str):
            raise EvalFileError(f"{where}: text must be a string")
        if not isinstance(ents, list):
            raise EvalFileError(f"{where}: entities must be a list ([] for a negative row)")
        expected = []
        for i, e in enumerate(ents):
            if not isinstance(e, dict) or not {"type", "value"} <= set(e) or set(e) - {"type", "value", "occurrence"}:
                raise EvalFileError(f"{where}: entities[{i}] needs type and value (and optionally occurrence)")
            t, v, occ = e["type"], e["value"], e.get("occurrence", 1)
            if not isinstance(t, str) or not TYPE_NAME_RE.fullmatch(t):
                raise EvalFileError(f"{where}: entities[{i}].type must be UPPER_CASE, got {t!r}")
            if not isinstance(v, str) or not v:
                raise EvalFileError(f"{where}: entities[{i}].value must be a non-empty string")
            if not isinstance(occ, int) or isinstance(occ, bool) or occ < 1:
                raise EvalFileError(f"{where}: entities[{i}].occurrence must be an integer >= 1")
            start = _find_occurrence(text, v, occ)
            if start < 0:
                raise EvalFileError(f"{where}: entities[{i}] value {v!r} (occurrence {occ}) is not in text")
            expected.append(Expected(t, v, start, start + len(v)))
        spans = sorted((x.start, x.end) for x in expected)
        if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
            raise EvalFileError(f"{where}: entities overlap")
        rows.append(Row(rid, source, text, expected, str(obj.get("note") or "")))
    return rows


# ---------------------------------------------------------------- scoring

@dataclass
class TypeStats:
    tp: int = 0
    fp: int = 0
    fn: int = 0
    covered: int = 0   # expected entities fully redacted by any detection type

    @property
    def n(self) -> int:
        return self.tp + self.fn

    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    def recall(self) -> float | None:
        return self.tp / self.n if self.n else None

    def as_dict(self) -> dict:
        r = lambda x: None if x is None else round(x, 4)  # noqa: E731
        return {"n": self.n, "tp": self.tp, "fp": self.fp, "fn": self.fn, "covered": self.covered,
                "precision": r(self.precision()), "recall": r(self.recall()),
                "recall_ci95": list(wilson(self.tp, self.n)) if self.n else None}


@dataclass
class Error:
    row: Row
    kind: str        # miss | no_detector | boundary | wrong_type | false_positive
    type: str
    value: str
    detail: str = ""


@dataclass
class GroupResult:
    rows: list[Row]
    stats: dict[str, TypeStats] = field(default_factory=dict)
    errors: list[Error] = field(default_factory=list)
    negatives: int = 0
    clean_negatives: int = 0


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)


def score(rows: list[Row], detectors, detected_types: set[str]) -> GroupResult:
    g = GroupResult(rows)

    def st(t: str) -> TypeStats:
        return g.stats.setdefault(t, TypeStats())

    for row in rows:
        found = find_spans(row.text, detectors)
        matched: set[int] = set()
        if not row.expected:
            g.negatives += 1
            g.clean_negatives += not found
        for e in row.expected:
            exact = next((i for i, s in enumerate(found) if (s.start, s.end, s.type) == (e.start, e.end, e.type)), None)
            covering = [s for s in found if s.start < e.end and s.end > e.start]
            covered_chars = set()
            for s in covering:
                covered_chars.update(range(max(s.start, e.start), min(s.end, e.end)))
            if len(covered_chars) == e.end - e.start:
                st(e.type).covered += 1
            if exact is not None:
                st(e.type).tp += 1
                matched.add(exact)
                continue
            st(e.type).fn += 1
            if e.type not in detected_types:
                g.errors.append(Error(row, "no_detector", e.type, e.value))
            elif not covering:
                g.errors.append(Error(row, "miss", e.type, e.value))
            else:
                s = covering[0]
                kind = "boundary" if s.type == e.type else "wrong_type"
                g.errors.append(Error(row, kind, e.type, e.value, f"detected {s.type} {s.value!r}"))
        for i, s in enumerate(found):
            if i in matched:
                continue
            st(s.type).fp += 1
            # Boundary / wrong-type detections were already listed with their expected entity.
            if not any(s.start < e.end and s.end > e.start for e in row.expected):
                g.errors.append(Error(row, "false_positive", s.type, s.value))
    return g


# ---------------------------------------------------------------- audit helpers

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def normalize_newlines(text: str) -> str:
    """CRLF / CR -> LF, so a checkout's line endings can't change a fingerprint."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def fingerprint(custom: tuple[tuple[str, str], ...]) -> str:
    source = normalize_newlines(inspect.getsource(pii_mod))
    desc = json.dumps({"source": source, "custom": list(custom)}, sort_keys=True)
    return f"{PII_DETECTORS_VERSION}:{_sha(desc)}"


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def load_custom(path: Path) -> tuple[tuple[str, str], ...]:
    if not path.exists():
        return ()
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    return parse_pii_config(path, data.get("pii"))


# ---------------------------------------------------------------- printing

def _pct(x: float | None) -> str:
    return "   -  " if x is None else f"{x * 100:5.1f}%"


def print_group(name: str, g: GroupResult, detected_types: set[str], p) -> dict:
    p(f"\n=== {name}: {len(g.rows)} rows, {sum(len(r.expected) for r in g.rows)} entities, "
      f"{g.negatives} negative rows ({g.clean_negatives} with no detection)")
    if not g.rows:
        p("  (no rows)")
        return {}
    p(f"  {'type':<14}{'n':>4}{'TP':>5}{'FP':>5}{'FN':>5}{'precision':>11}{'recall':>9}  {'recall 95% CI':<15}{'covered':>8}")
    order = [t for t in BUILTIN_TYPES if t in g.stats] + sorted(t for t in g.stats if t not in BUILTIN_TYPES)
    out = {}
    for t in order:
        s = g.stats[t]
        ci = f"[{wilson(s.tp, s.n)[0]:.2f}, {wilson(s.tp, s.n)[1]:.2f}]" if s.n else ""
        cov = f"{s.covered}/{s.n}" if s.n else ""
        tag = "" if t in detected_types else "  (no detector)"
        p(f"  {t:<14}{s.n:>4}{s.tp:>5}{s.fp:>5}{s.fn:>5}{_pct(s.precision()):>11}{_pct(s.recall()):>9}  {ci:<15}{cov:>8}{tag}")
        out[t] = s.as_dict()
    det = TypeStats()
    for t, s in g.stats.items():
        if t in detected_types:
            det.tp, det.fp, det.fn, det.covered = det.tp + s.tp, det.fp + s.fp, det.fn + s.fn, det.covered + s.covered
    allt = sum(s.n for s in g.stats.values())
    all_tp = sum(s.tp for s in g.stats.values())
    p(f"  {'-' * 84}")
    p(f"  {'detected types':<14}{det.n:>4}{det.tp:>5}{det.fp:>5}{det.fn:>5}{_pct(det.precision()):>11}{_pct(det.recall()):>9}"
      f"  {'':<15}{f'{det.covered}/{det.n}':>8}")
    if allt != det.n:
        p(f"  recall over ALL labelled entities, incl. types with no detector: {_pct(all_tp / allt if allt else None)}"
          f" ({all_tp}/{allt})")
    out["_detected_types"] = det.as_dict()
    out["_negatives"] = {"rows": g.negatives, "clean": g.clean_negatives}

    if g.errors:
        p(f"\n  errors ({len(g.errors)}):")
        for e in sorted(g.errors, key=lambda e: (e.kind, e.row.id)):
            extra = f"  [{e.detail}]" if e.detail else ""
            p(f"    {e.row.id:<5} {e.kind:<15} {e.type:<12} {e.value!r}{extra}")
    else:
        p("\n  errors: none")
    return out


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--providers-file", type=Path, default=DEFAULT_PROVIDERS_FILE,
                        help="custom [pii] patterns are read from here (default: providers.toml)")
    parser.add_argument("--final", action="store_true",
                        help='also score the out-of-sample rows (source "user"); recorded, once per fingerprint')
    parser.add_argument("--force", action="store_true", help="allow a repeat or dirty --final run (recorded as forced)")
    parser.add_argument("--runs-file", type=Path, default=DEFAULT_RUNS_FILE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    p = print

    try:
        rows = load_rows(args.file)
    except (OSError, EvalFileError) as e:
        print(f"error: {args.file}: {e}", file=sys.stderr)
        return 2
    try:
        custom = load_custom(args.providers_file)
    except (OSError, tomllib.TOMLDecodeError, ConfigError) as e:
        print(f"error: {args.providers_file}: {e}", file=sys.stderr)
        return 2
    detectors = detectors_for(compile_custom(list(custom)))
    detected_types = set(BUILTIN_TYPES) | {t for t, _ in custom}
    fp = fingerprint(custom)
    commit = _git("rev-parse", "--short", "HEAD")
    dirty = _git("status", "--porcelain", "--", *FROZEN_PATHS)

    in_rows = [r for r in rows if GROUPS[0][1](r)]
    out_rows = [r for r in rows if GROUPS[1][1](r)]
    p(f"PII eval: {args.file}")
    p(f"detectors: {fp}   commit: {commit or '?'}{' (gateway/pii.py has uncommitted changes)' if dirty else ''}")
    p(f"custom types: {[t for t, _ in custom] or 'none'}   rows: {len(rows)} "
      f"(in-sample {len(in_rows)}, out-of-sample {len(out_rows)})")

    if args.final:
        if not out_rows:
            print(f'error: --final scores the out-of-sample rows, and there are none (source "{USER_SOURCE}")',
                  file=sys.stderr)
            return 2
        if dirty and not args.force:
            print(f"error: gateway/pii.py has uncommitted changes; the holdout is scored against committed "
                  f"detectors only:\n{dirty}", file=sys.stderr)
            return 2
        previous = []
        if args.runs_file.exists():
            previous = [json.loads(l) for l in args.runs_file.read_text(encoding="utf-8").splitlines() if l.strip()]
        if any(e.get("fingerprint") == fp for e in previous) and not args.force:
            print(f"error: the out-of-sample rows were already scored with detectors {fp}. They are scored once "
                  "per detector version (use --force to re-run; it is recorded as forced).", file=sys.stderr)
            return 2

    results = {"in-sample": print_group("in-sample (source != \"user\")", score(in_rows, detectors, detected_types),
                                        detected_types, p)}
    if args.final:
        results["out-of-sample"] = print_group('out-of-sample (source "user")',
                                               score(out_rows, detectors, detected_types), detected_types, p)
        entry = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "commit": commit, "dirty": bool(dirty), "fingerprint": fp, "forced": args.force,
            "custom_types": [t for t, _ in custom],
            "rows": {"in-sample": len(in_rows), "out-of-sample": len(out_rows)},
            "out_of_sample_ids": [r.id for r in out_rows],
            "out_of_sample_sha": _sha(json.dumps([[r.id, r.text, [(e.type, e.value, e.start) for e in r.expected]]
                                                  for r in out_rows])),
            "results": results,
        }
        args.runs_file.parent.mkdir(parents=True, exist_ok=True)
        with args.runs_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        p(f"\nrecorded in {args.runs_file}")
    elif out_rows:
        p(f"\n{len(out_rows)} out-of-sample rows not scored. Score them once, with committed detectors: "
          "uv run python -m evals.pii --final")
    return 0


if __name__ == "__main__":
    sys.exit(main())
