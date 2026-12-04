"""Measure uncapped reply lengths per provider, to set default_max_output_tokens.

    uv run python -m evals.output_lengths [--providers ollama,groq] [--out evals/output_lengths.jsonl]
    uv run python -m evals.output_lengths --only-failed   # re-measure rows without a result, in place

Sends every prompt in evals/routing.jsonl straight to each provider (same payload the
gateway builds, including extra_body) with NO max tokens, and records completion_tokens,
reasoning_tokens (where reported), finish_reason and latency. Prints p50/p95/max per
provider. Completion tokens include reasoning tokens (that is what the cap must cover).
A 429 is retried after Retry-After (or 20 s), up to MAX_429_RETRIES times.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import httpx

from gateway.config import load_settings
from gateway.router import build_payload

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = Path(__file__).with_name("routing.jsonl")
TIMEOUT_S = 240
GROQ_PAUSE_S = 2.5  # stay well under free-tier request limits
MAX_429_RETRIES = 6


def percentile(values: list[int], q: float) -> int:
    s = sorted(values)
    return s[max(0, math.ceil(q * len(s)) - 1)] if s else 0


def messages_of(row: dict) -> list[dict]:
    return row.get("messages") or [{"role": "user", "content": row["prompt"]}]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--providers", default="ollama,groq")
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("output_lengths.jsonl"))
    parser.add_argument("--only-failed", action="store_true",
                        help="keep successful rows in --out and re-measure only the ones without a result")
    args = parser.parse_args(argv)
    settings = load_settings()
    rows = [json.loads(l) for l in PROMPTS.read_text(encoding="utf-8").splitlines() if l.strip()]

    selected = args.providers.split(",")
    kept: dict[tuple[str, str], dict] = {}
    others: list[dict] = []   # --only-failed: rows of providers not selected now, kept as they were
    if args.only_failed and args.out.exists():
        for line in args.out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec["provider"] not in selected:
                    others.append(rec)
                elif rec.get("status") == 200:
                    kept[(rec["provider"], rec["id"])] = rec

    results: dict[str, list[dict]] = {}
    with httpx.Client() as client, args.out.open("w", encoding="utf-8") as out:
        for rec in others:
            out.write(json.dumps(rec) + "\n")
        for name in selected:
            provider = settings.provider(name)
            if not provider.enabled:
                print(f"{name}: disabled ({provider.disabled_reason}), skipped")
                continue
            headers = {"Authorization": f"Bearer {provider.api_key}"} if provider.api_key else {}
            results[name] = []
            for row in rows:
                if (name, row.get("id")) in kept:
                    rec = kept[(name, row.get("id"))]
                    results[name].append(rec)
                    out.write(json.dumps(rec) + "\n")
                    continue
                payload = build_payload(provider, messages_of(row), {}, None)
                t0 = time.perf_counter()
                rec = {"provider": name, "id": row.get("id"), "model": provider.model}
                try:
                    for _ in range(MAX_429_RETRIES + 1):
                        r = client.post(f"{provider.base_url}/chat/completions", json=payload,
                                        headers=headers, timeout=TIMEOUT_S)
                        if r.status_code != 429:
                            break
                        wait = float(r.headers.get("retry-after") or 20)
                        print(f"  {name}/{row.get('id')}: 429, waiting {wait:.0f}s", flush=True)
                        time.sleep(min(wait, 120))
                        t0 = time.perf_counter()
                    rec["latency_s"] = round(time.perf_counter() - t0, 2)
                    rec["status"] = r.status_code
                    if r.status_code == 200:
                        d = r.json()
                        u = d.get("usage") or {}
                        details = u.get("completion_tokens_details") or {}
                        rec.update(
                            completion_tokens=u.get("completion_tokens"),
                            reasoning_tokens=details.get("reasoning_tokens"),
                            prompt_tokens=u.get("prompt_tokens"),
                            finish_reason=d["choices"][0].get("finish_reason"),
                        )
                except httpx.HTTPError as e:
                    rec.update(latency_s=round(time.perf_counter() - t0, 2), error=type(e).__name__)
                results[name].append(rec)
                out.write(json.dumps(rec) + "\n")
                out.flush()
                print(json.dumps(rec), flush=True)
                if name == "groq":
                    time.sleep(GROQ_PAUSE_S)

    print("\nsummary (completion tokens include reasoning tokens)")
    for name, recs in results.items():
        ok = [r for r in recs if isinstance(r.get("completion_tokens"), int)]
        comp = [r["completion_tokens"] for r in ok]
        reas = [r["reasoning_tokens"] for r in ok if isinstance(r.get("reasoning_tokens"), int)]
        lat = [r["latency_s"] for r in ok]
        print(f"  {name}: n={len(ok)}/{len(recs)}  completion p50={percentile(comp, .5)} "
              f"p95={percentile(comp, .95)} max={max(comp, default=0)}"
              + (f"  reasoning p50={percentile(reas, .5)} p95={percentile(reas, .95)} max={max(reas)}" if reas else "")
              + f"  latency p50={sorted(lat)[len(lat) // 2] if lat else 0}s max={max(lat, default=0)}s"
              + f"  finish={ {f: sum(r.get('finish_reason') == f for r in ok) for f in {r.get('finish_reason') for r in ok}} }")
    return 0


if __name__ == "__main__":
    sys.exit(main())
