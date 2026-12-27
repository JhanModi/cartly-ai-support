"""Phase 5, one quick comparison: triage every demo email with model "fast" and with "premium".

    uv run python evals/triage_compare.py [--gateway http://127.0.0.1:8000/v1] [--out evals/triage_compare.json]

Needs the gateway running (real providers). Uses a throwaway copy of the demo data, so the app's
own database is never touched. Prints team and urgency side by side, and which provider served
each request (the gateway's x-gateway-provider header).

Decision rule, fixed before the run (C5.4): if fast and premium agree on BOTH team and urgency
for at least 15 of the 17 emails, triage uses "fast"; otherwise "premium".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

AGREE_NEEDED = 15


def _emails() -> list[dict]:
    from datetime import datetime, timezone

    from app import db, seed
    seed.reset()
    with db.connect() as conn:
        emails = [dict(r) for r in conn.execute("SELECT * FROM emails ORDER BY received_at DESC")]
    for i, (_, name, address, subject, body) in enumerate(seed.followups(datetime.now(timezone.utc).date())):
        emails.append({"id": 1000 + i, "sender_name": name, "sender_email": address, "subject": subject,
                       "body": body, "received_at": db.now_iso()})
    return emails


def _model(gateway: str, name: str, providers: list[str]):
    import httpx
    from agents import OpenAIChatCompletionsModel
    from openai import AsyncOpenAI

    async def hook(response: httpx.Response) -> None:
        providers.append(response.headers.get("x-gateway-provider", "?"))

    client = AsyncOpenAI(base_url=gateway, api_key="cartly-local", max_retries=0, timeout=90,
                         http_client=httpx.AsyncClient(event_hooks={"response": [hook]}, timeout=90))
    return OpenAIChatCompletionsModel(model=name, openai_client=client)


async def _run_all(gateway: str, name: str, emails: list[dict], pause: float) -> list[dict]:
    from app import db, store, triage
    out = []
    for e in emails:
        providers: list[str] = []
        model = _model(gateway, name, providers)
        with db.connect() as conn:
            customer = store.customer_for_email(conn, e["sender_email"])
        started = time.monotonic()
        row = {"subject": e["subject"], "sender": e["sender_name"]}
        for attempt in (1, 2):          # the app's rule: one more attempt after a failure
            try:
                r = await triage.run(model, e, customer)
                row.update(team=r.team, urgent=r.urgent, reason=r.reason, summary=r.summary, attempts=attempt)
                break
            except triage.TriageFailed as err:
                row.update(team=None, urgent=None, error=str(err)[:120], attempts=attempt)
        row["seconds"] = round(time.monotonic() - started, 1)
        row["providers"] = dict(Counter(providers))
        out.append(row)
        flag = "URGENT" if row.get("urgent") else ("normal" if row.get("urgent") is False else "-")
        print(f"  [{name:7}] {str(row.get('team')):8} {flag:6} {row['seconds']:5}s {row['providers']}  {e['subject'][:50]}")
        if pause:
            await asyncio.sleep(pause)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gateway", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--out", default=str(ROOT / "evals" / "triage_compare.json"))
    ap.add_argument("--premium-pause", type=float, default=8.0, help="seconds between premium emails (free rate limits)")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="cartly-triage-"))
    os.environ["CARTLY_DB"] = str(tmp / "cartly.db")
    emails = _emails()
    print(f"{len(emails)} emails")
    fast = asyncio.run(_run_all(args.gateway, "fast", emails, 0))
    premium = asyncio.run(_run_all(args.gateway, "premium", emails, args.premium_pause))

    rows, agree = [], 0
    for f, p in zip(fast, premium):
        same = f.get("team") is not None and f.get("team") == p.get("team") and f.get("urgent") == p.get("urgent")
        agree += same
        rows.append({"subject": f["subject"], "fast": f, "premium": p, "agree": same})
    decision = "fast" if agree >= AGREE_NEEDED else "premium"
    print(f"\nagree on team AND urgency: {agree}/{len(rows)} (need {AGREE_NEEDED}) -> use {decision}")
    print(f"team only: {sum(r['fast'].get('team') == r['premium'].get('team') for r in rows)}/{len(rows)}; "
          f"urgency only: {sum(r['fast'].get('urgent') == r['premium'].get('urgent') for r in rows)}/{len(rows)}")
    print(f"fast seconds/email: {sum(f['seconds'] for f in fast) / len(fast):.1f}; "
          f"premium: {sum(p['seconds'] for p in premium) / len(premium):.1f}")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps({"agree": agree, "total": len(rows), "decision": decision, "rows": rows},
                                         indent=2), encoding="utf-8")
    print(f"written {args.out}")


if __name__ == "__main__":
    main()
