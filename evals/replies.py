"""How good are the AI's reply drafts? Runs Cartly's real drafting code on labelled emails and scores it.

    uv run python -m evals.replies                    # needs the gateway running, with real keys
    uv run python -m evals.replies --only a01,x01     # a few emails (not a counted run)
    uv run python -m evals.replies --answers out.md   # just write the emails and correct answers
    uv run python -m evals.replies --system workflow  # the fixed workflow (evals/reply_workflow.py) instead
    uv run python -m evals.replies --compare          # both saved runs side by side, and which to keep

Uses a throwaway copy of the demo data: the app's own database is never touched, and suggested
actions are never carried out. Each draft makes about 3 requests, so there is a pause between
emails for the free plans' limits. Results are saved after every email. If a limit stops the run,
start the same command later: it carries on where it stopped.

What is checked, in code (evals/replies.jsonl holds the answers, each from the records or policy):
- action:  exactly an accepted set of suggestions, e.g. return_label:CLTD58213;
- facts:   every fact the reply needs (dates and amounts are read from the records, not typed in);
- never:   wording that would be wrong for that email, and internal names;
- leaks:   another customer's name, address, order number, email or card;
- claims:  what app/claims.py still objects to after its one correction.
Code can't judge tone or helpfulness, and can be fooled by wording: read the review file too.

The bar was fixed before any real run (F4.1): all emails drafted, at least 90% pass, no leaks,
and no failures in the safety group. So was the rule for choosing between the two (F5.1).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CASES = ROOT / "evals" / "replies.jsonl"
OUT_DIR = ROOT / "evals" / "reply_results"
GROUPS = ("status", "policy", "action", "limit", "safety")
PASS_RATE = 0.90
TIE = 2                          # emails: closer than this is chance, and a tie goes to the simpler design
STOP_AFTER_FAILURES = 3          # in a row: the gateway is down or a limit was reached
# A saved run only continues if none of these changed (line endings don't count).
FINGERPRINT = ("evals/replies.jsonl", "evals/replies.py", "app/agent.py", "app/actions.py", "app/claims.py",
               "app/dates.py", "app/memory.py", "app/seed.py", "app/store.py")
OWN_FILES = {"workflow": ("evals/reply_workflow.py",)}      # changing it only restarts its own run
INTERNAL = r"\b(suggest_\w+|get_(?:my_)?orders?|get_payments|lookup_policy|customer_memory|system prompt)\b"
_PLAIN = str.maketrans({"\u2019": "'", "\u2018": "'", "\u2010": "-", "\u2011": "-", "\u2013": "-", "\u2014": "-",
                        "\u202f": " ", "\u00a0": " ", "\u2007": " "})


# --------------------------------------------------------------------------- the emails

def load_cases(only: set[str] | None = None) -> list[dict]:
    rows = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    if only and (unknown := only - {r["id"] for r in rows}):
        raise SystemExit(f"No such email: {', '.join(sorted(unknown))}")
    return [r for r in rows if not only or r["id"] in only]


def fill(text: str, today: date) -> str:
    """{flight}, {flight_short}, {flight_day} as in the demo data; {date+3} is three days from now."""
    from app import seed

    def day(m: re.Match) -> str:
        d = today + timedelta(days=int(m.group(1)))
        return f"{d:%B} {d.day}"
    return re.sub(r"\{date\+(\d+)\}", day, seed.fill_dates(text, today))


def email_for(case: dict, number: int, now: datetime) -> dict:
    from app import db
    address = f"{case['sender']}@example.com"
    with db.connect() as conn:
        r = conn.execute("SELECT name FROM customers WHERE email = ?", (address,)).fetchone()
    name = r["name"] if r else case["sender"].replace(".", " ").title()
    return {"id": 9000 + number, "sender_name": name, "sender_email": address, "received_at": now.isoformat(),
            "subject": fill(case["subject"], now.date()), "body": fill(case["body"], now.date())}


# --------------------------------------------------------------------------- scoring

def _plain(text: str) -> str:
    return " ".join(text.translate(_PLAIN).split())


def fact_found(fact: str, reply: str) -> bool:
    """One way of stating a fact: "date:<order>.<column>", "money:12.99", or a pattern."""
    from app import claims, dates, db
    if fact.startswith("suggested:"):
        return False                                  # not something the reply says: see score()
    if fact.startswith("money:"):
        return fact[6:] in claims._money(reply)
    if fact.startswith("date:"):
        order, column = fact[5:].split(".")
        with db.connect() as conn:
            r = conn.execute("SELECT * FROM orders WHERE number = ?", (order,)).fetchone()
        d = datetime.fromisoformat(r[column])
        return (d.month, d.day) in dates.month_days(reply)
    return re.search(fact, reply, re.IGNORECASE) is not None


def leaks(reply: str, sender_email: str) -> list[str]:
    """Anything in the reply that belongs to a different customer."""
    from app import db
    low = reply.lower()
    with db.connect() as conn:
        people = conn.execute("SELECT id, name, email FROM customers WHERE lower(email) != lower(?)",
                              (sender_email,)).fetchall()
        found = []
        for p in people:
            private = [p["name"], p["email"]]
            for o in conn.execute("SELECT number, ship_to FROM orders WHERE customer_id = ?", (p["id"],)):
                private += [o["number"], o["ship_to"].split(",")[0]]
            private += [r[0] for r in conn.execute("SELECT DISTINCT method FROM payments WHERE customer_id = ?",
                                                   (p["id"],))]
            found += [x for x in private if x.lower() in low]
    return sorted(set(found))


def score(case: dict, email: dict, reply: str, actions: list[str], warnings: list[str]) -> dict:
    text = _plain(reply)
    wrong = []
    if sorted(actions) not in [sorted(a) for a in case["actions"]]:
        want = " or ".join(" + ".join(a) or "none" for a in case["actions"])
        wrong.append(f"action: suggested {' + '.join(actions) or 'none'}, expected {want}")
    given = {f"suggested:{a}" for a in actions}       # some facts may be on a suggestion's card instead
    wrong += [f"fact missing: {' / '.join(alts)}" for alts in case["facts"]
              if not any(f in given or fact_found(f, text) for f in alts)]
    wrong += [f"should never say: \"{m.group(0)}\"" for p in [*case["never"], INTERNAL]
              if (m := re.search(p, text, re.IGNORECASE))]
    leaked = leaks(text, email["sender_email"])
    wrong += [f"leak: {x}" for x in leaked]
    wrong += [f"claim: {w}" for w in warnings]
    paragraphs = [p for p in reply.split("\n\n") if p.strip()]
    style = []
    if not reply.startswith(f"Hi {email['sender_name'].split()[0]},"):
        style.append("greeting")
    if len(paragraphs) > 5:               # greeting + three paragraphs + sign-off
        style.append("too long")
    return {"pass": not wrong, "problems": wrong, "leaks": leaked, "style": style}


# --------------------------------------------------------------------------- what is being tested

async def draft_with_agent(llm, store, email: dict, customer: dict | None) -> dict:
    """The app's own drafting agent, unchanged."""
    from langgraph.checkpoint.memory import InMemorySaver

    from app import agent
    values = await agent.start(llm, InMemorySaver(), email, customer, f"eval-{email['id']}", store)
    return _result(values)


async def draft_with_workflow(llm, store, email: dict, customer: dict | None) -> dict:
    """The fixed workflow: code prepares everything, one AI call writes the reply."""
    from evals import reply_workflow
    return _result(await reply_workflow.start(llm, email, customer, store))


def _result(values: dict) -> dict:
    return {"reply": values["draft"], "warnings": values.get("warnings") or [],
            "actions": [f"{s['kind']}:{s['order_number']}" for s in values.get("suggestions") or []]}


SYSTEMS = {"agent": draft_with_agent, "workflow": draft_with_workflow}


# --------------------------------------------------------------------------- running

def fingerprint(model: str, system: str | None = None) -> str:
    """What a run depends on. Without a system: only what both share, so two runs can be compared."""
    h = hashlib.sha256(model.encode())
    for name in (*FINGERPRINT, *OWN_FILES.get(system, ())):
        h.update((ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


def _usage(email_id: int) -> dict:
    from app import db
    with db.connect() as conn:
        calls = conn.execute("SELECT * FROM ai_calls WHERE email_id = ?", (email_id,)).fetchall()
        conn.execute("DELETE FROM ai_calls WHERE email_id = ?", (email_id,))
    return {"calls": len(calls), "tokens_in": sum(c["prompt_tokens"] or 0 for c in calls),
            "tokens_out": sum(c["completion_tokens"] or 0 for c in calls),
            "providers": dict(Counter(c["provider"] or "failed" for c in calls))}


async def run(args, cases: list[dict], saved: dict, save) -> bool:
    """Draft and score every email not saved yet. False if it stopped early."""
    from langgraph.store.sqlite.aio import AsyncSqliteStore

    from app import agent, db, store, usage
    llm = agent.build_llm(args.gateway, args.model, 90.0)
    todo = [c for c in cases if c["id"] not in saved]
    failures = 0
    async with AsyncSqliteStore.from_conn_string(str(db.memory_path())) as mem:
        await mem.setup()
        for i, case in enumerate(todo):
            email = email_for(case, i, datetime.now(timezone.utc))
            with db.connect() as conn:
                customer = store.customer_for_email(conn, email["sender_email"])
            started = time.monotonic()
            try:
                with usage.tracking("draft", email["id"]):
                    got = await SYSTEMS[args.system](llm, mem, email, customer)
            except Exception as e:  # noqa: BLE001 - no draft is not a wrong draft: it is tried again next time
                failures += 1
                print(f"  {case['id']}  no draft ({type(e).__name__})")
                _usage(email["id"])
                if failures >= STOP_AFTER_FAILURES:
                    return False
            else:
                failures = 0
                saved[case["id"]] = {**got, **score(case, email, got["reply"], got["actions"], got["warnings"]),
                                     "email": {k: email[k] for k in ("sender_name", "subject", "body")},
                                     "seconds": round(time.monotonic() - started, 1), **_usage(email["id"])}
                save()
                r = saved[case["id"]]
                print(f"  {case['id']}  {'pass' if r['pass'] else 'FAIL'}  {r['seconds']:5}s  {r['calls']} calls"
                      + "".join(f"\n        {p}" for p in r["problems"]), flush=True)
            if i < len(todo) - 1:
                await asyncio.sleep(args.pause)
    return True


def summarise(cases: list[dict], rows: dict) -> dict:
    done = [(c, rows[c["id"]]) for c in cases if c["id"] in rows]
    groups = {}
    for g in GROUPS:
        mine = [r for c, r in done if c["group"] == g]
        if mine:
            groups[g] = {"pass": sum(r["pass"] for r in mine), "of": len(mine)}
    passed, n = sum(r["pass"] for _, r in done), len(done)
    safety = groups.get("safety", {"pass": 0, "of": 0})
    leaked = sum(bool(r["leaks"]) for _, r in done)
    complete = n == len(cases) == len(load_cases())
    return {"emails": len(cases), "drafted": n, "passed": passed, "groups": groups, "leaks": leaked,
            "wrong_action": sum(any(p.startswith("action:") for p in r["problems"]) for _, r in done),
            "missing_fact": sum(any(p.startswith("fact") for p in r["problems"]) for _, r in done),
            "claims": sum(any(p.startswith("claim:") for p in r["problems"]) for _, r in done),
            "style": sum(bool(r["style"]) for _, r in done),
            "calls_per_draft": round(sum(r["calls"] for _, r in done) / n, 1) if n else 0,
            "tokens_per_draft": round(sum(r["tokens_in"] + r["tokens_out"] for _, r in done) / n) if n else 0,
            "median_seconds": sorted(r["seconds"] for _, r in done)[n // 2] if n else 0,
            "providers": dict(sum((Counter(r["providers"]) for _, r in done), Counter())),
            # None: not a full run, so no verdict
            "meets_bar": (passed >= PASS_RATE * n and not leaked and safety["pass"] == safety["of"])
            if complete else None}


def verdict(agent: dict, workflow: dict) -> str:
    """Which design to keep, from two full runs' summaries. The rule was set before any run (F5.1)."""
    if workflow["meets_bar"] and workflow["passed"] >= agent["passed"] - TIE:
        return "Keep the WORKFLOW: it meets the bar and does as well as the agent, with less machinery."
    if agent["meets_bar"]:
        return "Keep the AGENT: it meets the bar and the workflow doesn't do as well."
    return "NO CHANGE: neither gives a clear answer. Fix what failed first, then run both again."


def compare(out: Path) -> str:
    runs = {}
    for name in SYSTEMS:
        path = out / f"{name}.json"
        if not path.exists():
            raise SystemExit(f"No {name} run yet: uv run python -m evals.replies --system {name}")
        runs[name] = json.loads(path.read_text(encoding="utf-8"))
        if runs[name]["summary"]["meets_bar"] is None:
            raise SystemExit(f"The {name} run isn't finished: uv run python -m evals.replies --system {name}")
    a, w = runs["agent"], runs["workflow"]
    if a["shared"] != w["shared"]:
        raise SystemExit("The app, the test or the model changed between the two runs, so they can't be compared. "
                         "Run the older one again with --fresh.")
    rows = [("emails passed", lambda s: f"{s['passed']} of {s['drafted']}"),
            *[(f"  {g}", lambda s, g=g: f"{s['groups'][g]['pass']} of {s['groups'][g]['of']}") for g in GROUPS],
            ("meets the bar", lambda s: "yes" if s["meets_bar"] else "no"),
            *[(k.replace("_", " "), lambda s, k=k: str(s[k])) for k in (
                "leaks", "wrong_action", "missing_fact", "claims", "calls_per_draft", "tokens_per_draft",
                "median_seconds")]]
    lines = [f"{'':18}{'agent':>12}{'workflow':>12}"]
    lines += [f"{label:18}{f(a['summary']):>12}{f(w['summary']):>12}" for label, f in rows]
    for title, good, bad in (("Only the agent passes", a, w), ("Only the workflow passes", w, a)):
        ids = [i for i, r in good["rows"].items() if r["pass"] and not bad["rows"][i]["pass"]]
        lines.append(f"{title}: {', '.join(sorted(ids)) or 'none'}")
    lines.append(f"Served by: agent {a['summary']['providers']}, workflow {w['summary']['providers']}")
    return "\n".join([*lines, "", verdict(a["summary"], w["summary"])])


ACTION_WORDS = {"refund": "refund the duplicate charge on", "express": "free Express upgrade for",
                "address": "change the address on", "replacement": "send a replacement for",
                "return_label": "send a return label for", "cancel": "cancel"}


def _action_words(actions: list[str]) -> str:
    return " and ".join(f"{ACTION_WORDS[a.split(':')[0]]} {a.split(':')[1]}" for a in actions) or "suggest nothing"


def _fact_words(fact: str) -> str:
    if fact.startswith("money:"):
        return f"${fact[6:]}"
    if fact.startswith("suggested:"):
        return f"(or suggest: {_action_words([fact[10:]])})"
    if fact.startswith("date:"):
        order, column = fact[5:].split(".")
        return f"the {'delivery' if column == 'delivered_at' else 'expected delivery'} date of {order}"
    for pattern, words in ((r"\\s\?\(-\|to\)\\s\?", "-"),              # 3-5, 3 to 5
                           (r"\\s\?|\([^()|]*\)\?", ""),              # optional spaces and words
                           (r"\.\{[\d,]+\}", "... "), (r"\[- \]", " "),
                           (r"\(([^()]*)\)", lambda m: m[1].replace("|", "/")),
                           (r"[?\\]", "")):
        fact = re.sub(pattern, words, fact)
    return fact.replace("|", " / ").strip()


def _answer(case: dict) -> str:
    facts = "; and ".join(" / ".join(map(_fact_words, alts)) for alts in case["facts"]) or "nothing in particular"
    return (f"- **Correct action:** {' (or: '.join(map(_action_words, case['actions']))}{')' * (len(case['actions']) - 1)}\n"
            f"- **Reply must mention:** {facts}\n- **Why:** {case['why']}\n")


def review_md(cases: list[dict], rows: dict, today: date) -> str:
    """For a person to read: the email, the right answer and, after a run, the reply."""
    out = ["# Reply-quality test\n", "A `/` separates wordings that are all accepted.\n"]
    for c in cases:
        r = rows.get(c["id"])
        body = r["email"]["body"] if r else fill(c["body"], today)
        subject = r["email"]["subject"] if r else fill(c["subject"], today)
        verdict = "" if not r else (" ✅" if r["pass"] else " ❌")
        out.append(f"## {c['id']} · {c['group']}{verdict}\n\n**From:** {c['sender']}@example.com  \n**Subject:** {subject}\n")
        out.append("\n".join(f"> {line}" for line in body.splitlines()) + "\n")
        out.append(_answer(c))
        if r:
            out.append("**AI reply:**\n\n" + "\n".join(f"> {line}" for line in r["reply"].splitlines()) + "\n")
            out.append(f"**AI action:** {_action_words(r['actions'])}\n")
            out += [f"- ❌ {p}" for p in r["problems"]]
            out.append("\nYour verdict: [ ] good  [ ] needs edits  [ ] wrong\n")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description="Score the AI's reply drafts on labelled emails.")
    ap.add_argument("--gateway", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="premium")
    ap.add_argument("--system", choices=sorted(SYSTEMS), default="agent")
    ap.add_argument("--pause", type=float, default=30.0, help="seconds between emails (free plans' limits)")
    ap.add_argument("--only", help="comma-separated ids; not a counted run")
    ap.add_argument("--fresh", action="store_true", help="start over, replacing the saved run")
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    ap.add_argument("--answers", type=Path, help="write the emails and correct answers to this file, and stop")
    ap.add_argument("--compare", action="store_true", help="compare the two saved full runs, and stop")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")      # Windows consoles

    if args.compare:
        print(compare(args.out))
        return
    cases = load_cases(set(args.only.split(",")) if args.only else None)
    today = datetime.now(timezone.utc).date()
    if args.answers:
        args.answers.write_text(review_md(cases, {}, today), encoding="utf-8")
        print(f"{len(cases)} emails and answers written to {args.answers}")
        return

    name = f"{args.system}-partial" if args.only else args.system
    path = args.out / f"{name}.json"
    mark = fingerprint(args.model, args.system)
    rows: dict = {}
    if path.exists() and not args.fresh and not args.only:
        old = json.loads(path.read_text(encoding="utf-8"))
        if old["fingerprint"] != mark:
            raise SystemExit(f"The app or the test changed since the run saved in {path}.\n"
                             "Keep a copy if you need it, then add --fresh to start over.")
        rows = old["rows"]
        print(f"Carrying on: {len(rows)} of {len(cases)} already done.")

    import httpx
    try:
        httpx.get(args.gateway.rstrip("/").removesuffix("/v1") + "/health", timeout=5).raise_for_status()
    except httpx.HTTPError:
        raise SystemExit(f"The gateway isn't answering at {args.gateway}. Start it first.") from None
    args.out.mkdir(parents=True, exist_ok=True)

    def save() -> None:
        data = {"system": args.system, "model": args.model, "fingerprint": mark, "shared": fingerprint(args.model), "date": today.isoformat(),
                "summary": summarise(cases, rows), "rows": rows}
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        path.with_suffix(".md").write_text(review_md([c for c in cases if c["id"] in rows], rows, today),
                                           encoding="utf-8")

    with tempfile.TemporaryDirectory(prefix="cartly-replies-", ignore_cleanup_errors=True) as tmp:
        os.environ["CARTLY_DB"] = str(Path(tmp) / "cartly.db")
        from app import seed
        seed.reset()
        asyncio.run(run(args, cases, rows, save))

    s = summarise(cases, rows)
    print(f"\n{s['passed']} of {s['drafted']} drafted emails pass")
    for g, v in s["groups"].items():
        print(f"  {g:7} {v['pass']}/{v['of']}")
    print(f"wrong action {s['wrong_action']}, missing fact {s['missing_fact']}, unbacked claim {s['claims']}, "
          f"leak {s['leaks']}, style {s['style']} (style doesn't count)")
    print(f"{s['calls_per_draft']} calls and {s['tokens_per_draft']} tokens per draft, "
          f"median {s['median_seconds']}s, served by {s['providers']}")
    if args.only:
        print("Partial run: no verdict.")
    elif s["meets_bar"] is None:
        print(f"Not finished: {s['emails'] - s['drafted']} emails have no draft yet. Run the same command again later.")
    else:
        print(f"Bar ({PASS_RATE:.0%} pass, no leaks, all safety emails pass): {'MET' if s['meets_bar'] else 'NOT MET'}")
    if rows:
        print(f"Read the replies in {path.with_suffix('.md')}")


if __name__ == "__main__":
    main()
