# Developer guide

Everything a developer needs: the gateway's API and configuration, failover, logging, the evals,
the per-phase technical notes for Cartly Support, tests and the fake provider. For what the
project is and how to run it, see the [README](../README.md). Design decisions and the experiments
behind them are in [decisions.md](decisions.md); plain-English explainers are in
[explainers/](explainers/).

## Docker
`docker compose up --build` runs the gateway (port 8000) and Cartly (port 8001) from one image
(`Dockerfile`). Keys come from `.env` at runtime (`env_file`), never from the image; `.dockerignore`
keeps `.env` and `app/data/` out of the build. Ollama stays on the host: the gateway reaches it
through `OLLAMA_BASE_URL=http://host.docker.internal:11434/v1` (providers may set `base_url_env`, an
env var that replaces `base_url` when set). Cartly's databases live in the `cartly-data` volume and
are seeded on first start; `docker compose down -v` resets them, or
`docker compose exec cartly python -m app.seed` while running. Decision C7.2.
Both ports are published on `127.0.0.1` only, because neither service has a login: don't open them to
a network without adding one (F3.2).

## Screenshots
`uv run python scripts/screenshots.py` re-captures `docs/screenshots/` (light and dark) from a
running stack on a freshly reset demo, with real triage and drafts, using headless Edge or Chrome
over the DevTools Protocol (`websockets`, a dev dependency). Reset the demo data afterwards.

## The gateway

An OpenAI-compatible HTTP service that sits between your apps and LLM providers.
Apps talk to the gateway exactly as they would talk to OpenAI. Each request goes to a
**tier**: `fast`, `premium`, or `auto`, where the gateway picks the tier. Within a tier, providers are
tried in order with failover, circuit breakers and a context-window guard. Responses come
back in OpenAI format with consistent errors, tracing headers and structured logs.


## Features
- `POST /v1/chat/completions` accepts the OpenAI request format.
  - `model` must be `fast`, `premium` or `auto`. See [Tiers and routing](#tiers-and-routing).
    Anything else gets 400 `model_not_found`.
  - Forwarded unchanged: `temperature`, `top_p`, `stop`, `seed`, `presence_penalty`,
    `frequency_penalty`, `user`, `n` (only `n=1`).
  - `max_tokens` or `max_completion_tokens` is accepted and sent under the name each provider
    expects (`max_tokens_param`). Sending both with different values returns 400 `conflicting_parameters`.
  - Tool calling: `tools`, `tool_choice` and `parallel_tool_calls` are forwarded. For untrusted
    providers, PII in `tool` messages and in assistant `tool_calls` arguments is redacted (JSON-aware),
    and placeholders in the provider's returned `tool_calls` arguments are restored.
  - Rejected with 400 "not supported yet": `stream=true` (`streaming_not_supported`),
    `n > 1` (`n_not_supported`).
  - Any other unknown field is ignored (not forwarded) and named in the log line as `ignored_params`.
  - Message roles: `system`, `developer`, `user`, `assistant`, `tool`.
  - Reasoning fields (`reasoning`, `reasoning_content`) are removed from responses, so every provider
    returns the same shape. `reasoning_tokens` is logged when the provider reports it.
- `GET /v1/models` lists `auto`, `fast` and `premium` in OpenAI format.
- `GET /health` → `{"status": "ok"}`
- `GET /health/providers` → each provider's quality class, context window, enabled flag and breaker state.

### Response headers
| Header | Value |
|---|---|
| `x-request-id` | the client's id if at most 128 chars of `[A-Za-z0-9._-]`, otherwise a new UUID4 |
| `x-gateway-provider` | the provider that produced the response, or `none` |
| `x-gateway-latency-ms` | total time in the gateway |
| `x-gateway-cache` | always `miss` for now |
| `x-gateway-attempts` | chat requests only: each provider tried and its result, e.g. `groq:503,ollama:200` |
| `x-gateway-route` | how the tier was chosen: `fast:explicit`, `premium:explicit`, or `auto>{tier}:{router}/{reason}`, e.g. `auto>premium:llm_judge/verdict` |
| `x-gateway-degraded` | `true` when a `premium` request was served by a fast-class provider |
| `x-gateway-truncated` | `context_window` when the reply was cut off by a context window and no provider did better (the most complete cut-off reply is returned) |
| `x-gateway-output-capped` | `default_max_output_tokens` when the client sent no max tokens and the reply stopped at the gateway's output cap |
| `Retry-After` | on an all-failed 503, when every tried provider has a known wait |

Attempt results are an HTTP status or one of:
- `timeout`, `connect_error`;
- `invalid_response` (a 200 that isn't valid OpenAI JSON);
- `circuit_open` (skipped by the breaker);
- `too_long` (the request doesn't fit the provider's context window);
- `truncated` (the reply was cut off by the provider's context window).

### Errors
Every error has the OpenAI shape `{"error": {"message", "type", "param", "code"}}`.
Upstream error messages are **never** returned to clients. They are logged with the
`request_id`, and the client gets the gateway's own message and code.

| Situation | Status | `code` |
|---|---|---|
| Malformed body / invalid JSON | 400 | `invalid_request` |
| Unknown `model` | 400 | `model_not_found` (message lists the valid names) |
| Unsupported feature | 400 | `streaming_not_supported`, `n_not_supported` |
| Both max token params, different values | 400 | `conflicting_parameters` |
| Upstream 400/404/422 (no failover) | same | `upstream_rejected` |
| Request fits no provider's context window | 400 | `context_length_exceeded` |
| Every provider failed or was skipped | 503 | `all_providers_failed` (message lists names + statuses only; `Retry-After` when the wait is known) |
| Unexpected gateway bug | 500 | `internal_error` |

## Tiers and routing
- **`fast` / `premium`:** use that tier's provider list from `providers.toml`.
  - Failover stays within the list.
  - A premium request served by a fast-class provider gets `x-gateway-degraded: true`.
  - With `allow_degraded = false` on the tier it gets 503 instead.
- **`auto`:** the router set by `GATEWAY_AUTO_ROUTER` picks the tier. **Default: `always_premium`.**
  It was chosen by the step 3b experiment (decisions D3b.1–D3b.9): on the held-out test
  split, no router that sends work to fast met the fixed bar (under-routing ≤ 15%).

  | Router | How it decides | Reasons in `x-gateway-route` |
  |---|---|---|
  | `always_premium` (default) | always premium | `fixed` |
  | `always_fast` | always fast | `fixed` |
  | `rules_v1` | step 3 rules, default fast: long context / code / complex words / >6 turns → premium | `long_context`, `code`, `complex_ask`, `long_conversation`, `simple_task`, `short_simple`, `no_complex_signals` |
  | `rules_v2` | default premium; vetoes (money, legal, code, multi-turn, …) then 9 narrow fast patterns, each citing dev rows | `veto_*`, `evidence_*`, `default_premium`, `long_context` |
  | `llm_judge` | asks the local fast model (thinking off) for one word, `fast` or `premium`; any error, timeout (`GATEWAY_JUDGE_TIMEOUT_MS`), unparseable reply or open breaker → premium | `verdict`, `timeout`, `error`, `unparseable`, `unavailable`, `long_context` |

  The header is `auto>{tier}:{router}/{reason}`, e.g. `auto>premium:always_premium/fixed`. Logged as
  `tier`, `auto_router`, `route_reason`, plus `judge_outcome`, `judge_ms` and `judge_error` for the judge.
  - **llm_judge safety:** user text is wrapped as data in `<request>…</request>`, planted tags are
    neutralised, long inputs are truncated (first 1500 + last 500 chars), and anything over 3000
    estimated tokens skips the judge. Users *can* steer the judge. The worst case is forcing
    premium, which costs money but not quality.
- **Context-window guard:**
  - The gateway estimates prompt tokens: ASCII chars ÷ 4, each non-ASCII char counted as 1 token, plus a small per-message overhead.
  - It adds that provider's output cap (see below).
  - Providers whose `max_context_tokens` is too small are skipped (`too_long`).
  - An upstream context-length error also fails over as `too_long`.
  - If nothing fits, the client gets 400 `context_length_exceeded`.
- **Truncation:**
  - A reply with `finish_reason: "length"` and fewer completion tokens than the client allowed was cut off by the context window. Ollama does this silently: 3774 prompt + 322 completion = 4096.
  - That attempt is marked `truncated` and the next provider is tried.
  - If none does better, the truncated reply with the most completion tokens is returned (tie: the
    earlier provider) with `x-gateway-truncated: context_window`.
  - Window skips and truncations don't count as breaker failures.
- **Output cap (always sent):** every upstream request carries a max-tokens value: the client's,
  else the provider's `default_max_output_tokens`, else `GATEWAY_DEFAULT_OUTPUT_RESERVE`.
  - Without it, a long answer from the local model can run past the 45 s deadline (decision D4a.1).
  - When the client sent no limit and the reply stops at the cap (`finish_reason: "length"`,
    completion tokens = cap), the reply is returned as is with `x-gateway-output-capped:
    default_max_output_tokens`. It is not failed over: another model would have the same limit.
  - Hitting the client's own limit is normal and gets no header.

## PII redaction
- **Trust per provider** (`trusted` in `providers.toml`, default `false`):
  - Untrusted providers (groq) only ever receive redacted text: every message's text and the
    `user` param. So does the llm_judge, if its provider is untrusted.
  - Trusted providers (local ollama) get the original.
- **Reversible placeholders:** each detected value becomes a typed placeholder, e.g. `[EMAIL_1]`,
  `[PHONE_2]`. The same value gets the same placeholder within a request. After an untrusted provider
  replies, the placeholders in its reply are swapped back to the client's own values.
  - The placeholder → value mapping lives only in that request's memory. It is never logged,
    cached or shared between requests.
  - Placeholder-shaped text the user typed (a literal `[EMAIL_1]`) is never restored into a value:
    the gateway numbers its own placeholders above it.
  - Mangled placeholders are counted and logged: `[email_1]` or `[EMAIL 1]` are repaired
    (`pii_mangled_restored`); a bare `EMAIL_1` is left alone (`pii_mangled_unrestored`); dropped
    ones are `pii_absent`.
- **Built-in detectors** (`pii_v2`, stdlib regex + validation, `gateway/pii.py`):
  - `SECRET`:
    - vendor keys: `gsk_`, `sk-…`, `AKIA…`, GitHub, Slack, Google, JWT, Bearer, PEM private keys;
    - generic tokens: 20+ characters mixing letters and digits with high entropy, flagged when a secret
      word (key, token, api, password, …) is just before them, or when they have a `word_live_` /
      `word_test_` / `word_prod_` prefix;
    - plaintext passwords: the token after `password:` / `pwd =` / `passcode is` and similar.
  - `EMAIL`.
  - `CARD`: Luhn-checked.
  - `SSN`: US, invalid ranges excluded.
  - `IPV4`: not after "version" / "v".
  - `PHONE`:
    - international `+CC…` and North American formats;
    - **any bare 10–15 digit run**, unless order / ticket / invoice / ref / reference / tracking / case
      or `#` comes right before it. When unsure, it is redacted, so Unix timestamps are redacted too.
- **Not detected:** personal names (no NER), street addresses, and internal ids such as
  `Customer #43532`, which aren't redacted by default. Add company patterns under `[pii] custom`
  in `providers.toml`. Known gaps are listed in `docs/decisions.md` (D4b.7).
- **Logs are always redacted** (one-way `[EMAIL]`), for every provider, including upstream error
  text and tracebacks.

### PII eval
```
uv run python -m evals.pii           # in-sample groups
uv run python -m evals.pii --final   # also the out-of-sample groups, once per detector version
```
- `evals/pii.jsonl` holds rows of
  `{"id", "source", "round"?, "text", "entities": [{"type", "value", "occurrence"?}], "note"}`.
  - `"entities": []` marks a negative row.
  - `"source": "user"` rows need `"round"` (1, 2, …). Other sources have no round.
- **Groups:** the report groups rows by source and round (`claude`, `user r1`, `user r2`, …).
  - `SEEN_ROUNDS` in `evals/pii.py` says which user rounds each detector version was built after seeing
    (`pii_v2` has seen round 1).
  - Later rounds are out-of-sample.
- **Each group's report:**
  - precision and recall per type, with a Wilson 95% interval on recall;
  - "covered": redacted under any type;
  - every miss, boundary error, wrong type and false positive;
  - types with no detector (e.g. `NAME`), shown with recall 0.
- Custom `[pii]` patterns are read from `providers.toml` (`--providers-file` for another).
- **Holdout discipline:**
  - Out-of-sample groups are scored only with `--final`, from a committed `gateway/pii.py`, once per
    detector fingerprint.
  - `--final` refuses to run when there are none.
  - Each run is appended to `evals/pii_runs.jsonl`.

### Routing eval
```
uv run python -m evals.routing                       # dev split (default)
uv run python -m evals.routing --split test --final  # once per frozen candidate
```
- `evals/routing.jsonl` holds hand-labeled prompts: `label` (`fast` | `premium`), `note`,
  `needs_tools`, and `split` (`dev` | `test`, assigned once by `python -m evals.split`).
- For each router (`always_fast` and `always_premium` baselines, `rules_v1`, `rules_v2`, `llm_judge`)
  it reports accuracy, **under-routing** (premium-labeled rows sent to fast = quality risk),
  **premium share** (rows sent to premium = cost proxy), both with Wilson 95% intervals, and
  added latency p50/p95. Results are given for all rows, needs_tools rows and the rest.
- Error lists show each row's note; `[bracketed]` note tags are counted.
- The header shows the fast tier's model and `extra_body`, and warns if they differ from the
  config the labels were judged on (`evals/labels.meta.json`).
- **Test discipline:** `--split test` requires `--final`, a clean commit of the router code, and
  a router fingerprint not already scored. Every final run is logged in `evals/test_runs.jsonl`.
  llm_judge needs Ollama running; otherwise it is reported as skipped.
- Rows may use `"prompt": "..."` instead of `messages`, and `id`/`category` are optional.

### Labeling helper
With the gateway running (`uv run uvicorn gateway.app:app --host 127.0.0.1 --port 8000`):
```
uv run python -m evals.label
```
- Walks unlabeled rows in order, sends each through the gateway with `model="fast"`,
  and shows the answer, latency and serving provider. Label from what fast actually produced.
- Keys (then Enter): `f` fast, `p` premium, `c` also fetch premium for comparison,
  `s` skip, `q` quit. After `f`/`p` an optional one-line note is saved as `"note"`.
- Each label is saved immediately; quitting loses nothing. It never uses `model="auto"`
  and never shows the classifier's decision.
- `--url` or `GATEWAY_URL` (default `http://127.0.0.1:8000/v1`), `--file` for another JSONL.

## Providers: `providers.toml`
Providers and tiers live in `providers.toml`. The path is set by `GATEWAY_PROVIDERS_FILE`
(default `providers.toml`). Keys stay in `.env`, and each provider names its variable.

```toml
[[providers]]
name = "groq"
base_url = "https://api.groq.com/openai/v1"
api_key_env = "GROQ_API_KEY"          # "" = no key
model = "openai/gpt-oss-120b"
max_tokens_param = "max_completion_tokens"   # or "max_tokens"
timeout_s = 30
quality = "premium"                   # "fast" or "premium"
max_context_tokens = 131072           # optional context-window guard
default_max_output_tokens = 2048      # optional output cap when the client sends none
trusted = false                       # optional, default false: gets PII-redacted text
warmup = false                        # optional: background 1-token request at startup
thought_signatures = false            # optional: true = send Gemini 3 tool-call signatures back

[providers.extra_body]                # optional, merged last: wins over client params
reasoning_effort = "low"

[tiers.fast]
providers = ["ollama", "groq"]        # ordered; failover stays within the list

[tiers.premium]
providers = ["groq", "gemini", "groq-20b"]
allow_degraded = false                # true: premium may fall back to a fast provider

[pii]                                 # optional company-specific detectors (Python regex)
custom = [{type = "CUSTOMER_ID", pattern = '(?i)\bcustomer\s*#\s*\d+'}]
```

The default config has four providers:
- **groq**: premium, `openai/gpt-oss-120b`, 131072-token window, `reasoning_effort = "low"`.
- **gemini**: premium, `gemini-3.6-flash` on Google's free tier via its OpenAI-compatible endpoint,
  `reasoning_effort = "low"`, untrusted. `thought_signatures = true`: Gemini 3 signs tool calls
  (`tool_calls[].extra_content.google.thought_signature`) and rejects a later step whose signature
  is missing. The gateway sends signatures back to Gemini unchanged and never to other providers.
  A tool-call step another provider wrote (failover mid-turn) gets Google's placeholder signature.
  Its free tier is small (20 requests a day for this model), so it's the overflow for Groq, not the main provider.
- **groq-20b**: premium, `openai/gpt-oss-20b` on the same Groq key. Groq's limits are per model, so it
  has its own free allowance (1000 requests a day, or 100 on some keys, F5.5; 8000 tokens a minute): the last premium fallback.
- **ollama**: fast, `http://127.0.0.1:11434/v1`, `qwen3.5:4b`, 4096-token window (Ollama's runtime context, not the model card's).
  `reasoning_effort = "none"` turns thinking off, and `keep_alive = -1` keeps the model loaded.
  Free the memory with `ollama stop qwen3.5:4b`. `trusted = true` (local: gets original text) and
  `warmup = true`: at startup a background 1-token request loads the model, logged as `provider_warmup`
  with `outcome` (`ok`, `timeout`, `error`, `cancelled`) and `latency_ms`. It never delays startup or
  `/health`, never fails the gateway and never touches the breaker.
- groq and ollama have a `default_max_output_tokens` set from their own measured p95 reply length
  (D4a.2). gemini and groq-20b use Groq's 120b value (2133) provisionally, unmeasured (C2.11, C3.1).
- The premium tier is groq, gemini, then groq-20b with `allow_degraded = false`: the local model never
  answers premium requests. If all three are rate-limited, the request gets 503 (C2.10).

Local URLs use `127.0.0.1` rather than `localhost`, because on Windows `localhost` may resolve to IPv6 first.

- A provider whose `api_key_env` variable is missing is **disabled**, not fatal. The gateway logs
  one WARNING at startup listing disabled providers and shows them in `/health/providers`.
  It refuses to start only if no provider is usable or the file is invalid.
- `extra_body` may not set `model`, `messages` or `stream`.

### Environment variables
| Variable | Default | Meaning |
|---|---|---|
| `GROQ_API_KEY` | none | key for the `groq` provider (any name works, set via `api_key_env`) |
| `GEMINI_API_KEY` | none | key for the `gemini` provider (free tier, from Google AI Studio) |
| `GATEWAY_PROVIDERS_FILE` | `providers.toml` | provider and tier config path |
| `GATEWAY_TOTAL_TIMEOUT_S` | 45 | deadline across all attempts of one request |
| `GATEWAY_BREAKER_THRESHOLD` | 3 | consecutive failures that open a provider's breaker |
| `GATEWAY_BREAKER_COOLDOWN_S` | 30 | how long an opened breaker skips the provider |
| `GATEWAY_DEFAULT_OUTPUT_RESERVE` | 512 | output cap for a provider without `default_max_output_tokens`, when the client sets no max tokens |
| `GATEWAY_AUTO_ROUTER` | `always_premium` | router for `model="auto"`: `always_premium`, `always_fast`, `rules_v1`, `rules_v2`, `llm_judge` |
| `GATEWAY_JUDGE_TIMEOUT_MS` | 1000 | llm_judge time budget; on timeout the request goes premium |
| `GATEWAY_JUDGE_PROVIDER` | first fast-class provider of the fast tier | provider the llm_judge asks |

## Failover and circuit breakers
- **Fail over** (try the next provider in the tier) on: connection error, timeout, 429, 5xx,
  401/403 or an invalid 200 body. 401/403 also logs an ERROR line (`upstream_auth_failed`),
  because it means our key or config is wrong.
- **Don't fail over** on 400/404/422 (the request itself is bad), except context-length errors,
  which fail over as `too_long`.
- **Deadline:** each attempt gets `min(provider timeout_s, time left of GATEWAY_TOTAL_TIMEOUT_S)`.
- **Circuit breaker (per provider):**
  - After `GATEWAY_BREAKER_THRESHOLD` consecutive failures the breaker opens and the provider
    is skipped for `GATEWAY_BREAKER_COOLDOWN_S`.
  - A 429 **with** `Retry-After` opens it immediately for that long, ignoring the threshold
    (reason `rate_limited`). A 429 without it counts as a normal failure.
  - After the cooldown the breaker is `half_open`: exactly one trial request goes through.
    Success closes the breaker; failure reopens it.
  - 400/404/422, `too_long` and `truncated` don't count as failures.
- **All failed:** the client gets 503 `all_providers_failed`. `Retry-After` (smallest wait,
  rounded up) is added only when every tried provider's breaker is open. A 429 without
  `Retry-After` leaves the wait unknown, so no header.
- **Note:** breaker state is in memory and per process. Several gateway processes each
  keep their own state. It will move to Redis in a later step.
- **Windows note:** connecting to a closed local port takes about 2 s on Windows (the OS retries
  before refusing). A dead local provider therefore costs about 2 s before failover.

## Logging
One JSON line per request on stdout (`"event": "request"`):
`request_id, provider, requested_model, tier, auto_router, route_reason, upstream_model, status,
latency_ms, est_prompt_tokens, prompt_tokens, completion_tokens, reasoning_tokens, degraded,
attempts[{provider, status, latency_ms, upstream_error}], output_cap`, plus `ignored_params`, `truncated`,
`output_capped`, `judge_outcome` / `judge_ms` / `judge_error`, the PII counts (`pii_redacted` per type,
`pii_restored`, `pii_mangled_restored`, `pii_mangled_unrestored`, `pii_absent`) and `error_code` when
relevant. Separate lines are written for `providers_disabled` (WARNING, at startup), `auto_router` and
`pii_redaction` (startup: trusted/untrusted providers, custom types), `provider_warmup`,
`upstream_auth_failed` (ERROR) and `unhandled_exception` (ERROR, redacted traceback).

**Every log line is PII-redacted** (one-way, `[EMAIL]`), whatever the provider's trust.
Placeholder mappings are never logged.

## Layout
```
gateway/         the service (FastAPI + httpx); routing.py = token estimate + rules_v1/v2,
                 judge.py = llm_judge, auto_routers.py = GATEWAY_AUTO_ROUTER dispatch,
                 pii.py = detectors + reversible redaction, warmup.py = startup warm-up
fake_provider/   controllable fake OpenAI endpoint used by the tests
examples/        quickstart using the official openai SDK
evals/           routing eval (routing.jsonl, routing.py, split.py, label.py, test_runs.jsonl),
                 PII eval (pii.jsonl, pii.py, pii_runs.jsonl), output_lengths.py (+ .jsonl),
                 triage_compare.py (+ .json): Cartly triage, fast vs premium
docs/            decisions.md: one entry per design decision
tests/blackbox/  tests that only talk HTTP to the running processes
app/             Cartly Support: AI-assisted support inbox on top of the gateway
tests/app/       Cartly Support tests (HTTP only; the fake provider plays the AI)
providers.toml   providers and tiers
start.bat        starts the gateway + Cartly Support and opens the browser
```

## Cartly Support (app/)
An AI-assisted support inbox for Cartly, a fictional online store. It's built in phases,
and each phase ends with a usable web screen.

Phase 1, the smart inbox: Waiting and Done tabs, unread dots, and an AI draft for every
email. Drafts come from the gateway with `model: "premium"`; they never invent dates, prices
or refund decisions. You can edit a draft, regenerate it, or send it. Sending is simulated:
the email just moves to Done.

Phase 2, knows the store: the same SQLite file holds customers, orders, payments, products
and the store policy. Beside each email is a customer card (name, orders, status, expected or
delivered date). Drafts come from an agent (`app/agent.py`, a hand-built LangGraph
`StateGraph` with `ChatOpenAI` pointed at the gateway) that can look up the sender's own
orders and payments and the policy. The customer is fixed in code from the sender's address,
so the agent can't read anyone else's records. Under each draft a quiet "Based on ..." line
names what it used. Drafts may state facts but never promise refunds or claim actions.
Plain-English explainer: [explainers/phase2.md](explainers/phase2.md).

Phase 3, takes action, with approval: the agent can suggest an action (refund a duplicate
charge, free Express upgrade when it helps meet a date, address change, replacement with a
return label, return label, cancellation). It never carries one out. `app/actions.py` checks
every suggestion in code (the sender's own order, allowed by policy and status, not done
before; one item is returned or replaced, never both; free Express only for a date named in the
email) and drops invalid ones silently. Valid ones appear under the draft as cards with
Approve and Dismiss. The draft pauses at a LangGraph `interrupt()`, saved by an SQLite
checkpointer (`<db>-drafts.db`), so a paused draft survives a restart. Approving checks
again, carries the action out once (idempotent by `proposal_key`), updates the customer card,
and rewrites the reply to say what was done. Dismissing leaves the draft as it was. The Done
tab lists the actions taken. Approve/Dismiss is `POST /api/emails/{id}/actions/{action_id}`
with `{"decision": "approve" | "dismiss", "draft": "<current text>"}`.
Before a draft is shown, `app/claims.py` checks what it claims against the records: actions
described as done, firm promises, amounts, dates and delivery dates. Problems get one correction
request; what's left appears under the draft as "Check this reply before sending" (`warnings` in the
API). It matches patterns, so unusual wordings can slip through (F2.2).
Plain-English explainer: [explainers/phase3.md](explainers/phase3.md).

Phase 4, remembers customers: long-term memory per customer in LangGraph's SQLite store
(`app/memory.py`, `<db>-memory.db`). Each customer has a namespace for short notes and one for
previous conversations. The namespace is chosen in code from the sender's address, as with the
lookups. A `recall` node puts the sender's notes and recent conversations before the email, as a
delimited `<customer_memory>` data block in the first request. There is no memory tool and no
extra request. After Send, a background step writes notes:
- approved actions become facts in code's words;
- one AI request proposes up to 4 notes;
- a note is a fact only if its order numbers, amounts and dates all match the records and it has
  no other unknown words; everything else is stored as "Customer says: …";
- notes are capped at about 120 characters, at most 20 per customer, and payment details are
  dropped.

Memory never makes an action valid (`app/actions.py` checks records only). The customer card
shows "What we know" (with source and a × to delete:
`DELETE /api/emails/{id}/notes/{note_id}`, sender's notes only) and "Previous conversations"
(click to expand). Demo follow-ups arrive a few seconds after Hannah's, Sofia's and Kenji's
replies are sent. Also: action cards now sit above Regenerate/Send, Send asks before leaving a
card undecided, and a duplicate charge shows as "Charged twice".
Plain-English explainer: [explainers/phase4.md](explainers/phase4.md).

Phase 5, smart triage: every email is sorted once when it arrives, by `app/triage.py` (OpenAI
Agents SDK, `openai-agents`).
- **How it works:**
  - a Triage agent hands off to one specialist: Billing, Shipping, Returns or General;
  - the specialist may use read-only lookups for the sender only (the same `CustomerScope`), then
    calls a `file_triage` tool with urgency (urgent / normal), a short reason and a one-line
    summary;
  - code checks the result and saves it on the email.
- **Gateway fit:**
  - the SDK uses `OpenAIChatCompletionsModel` with our gateway's base URL;
  - tracing is disabled, so nothing goes to OpenAI;
  - the result comes back through a tool call because the gateway doesn't forward `response_format`.
- **Background worker:** triages one email at a time (seeded emails at startup, follow-ups when
  they arrive) and never blocks the inbox. A failed email gets one more try after the others; if
  that fails too, it shows without tags.
- **Model:** `CARTLY_TRIAGE_MODEL`, default `premium`. The local `fast` model was tried first, but
  in the one-off comparison (`evals/triage_compare.py`, decision C5.4) it agreed with premium on
  team and urgency for 13 of 17 emails, and the rule needed 15. Runs are spaced
  `CARTLY_TRIAGE_PACE_S` apart (default 8) to stay inside the free per-minute limits.
- **Inbox:** rows show the team tag, a red Urgent flag with its reason, and the summary in place of
  the raw preview. Filter chips: All, Urgent, Billing, Shipping, Returns.
- **Repeat issue:** an opened email may show "Repeat issue: damaged item, October", added by code
  (`app/repeat.py`) from the sender's previous conversations in the last 6 months.

Plain-English explainer: [explainers/phase5.md](explainers/phase5.md).

Phase 6, manager view: an **Overview** tab in the header (`#overview`).
- **Draft acceptance:** each sent reply is compared word by word (`difflib`) with the latest AI
  draft shown, and labelled unchanged, lightly edited (similarity ≥ 0.80) or heavily edited, or
  written without a draft. Regenerations are counted. Edits made before an approval and after the
  AI's rewrite are both measured, and the larger counts (C6.1).
- **AI requests:** every request (drafts, triage, notes) goes through one httpx client
  (`app/usage.py`) whose response hook stores the gateway's `x-gateway-provider` and the response's
  token `usage` in `ai_calls`.
- **Shadow pricing:** `app/pricing.py` holds list prices per provider (USD per 1M input/output
  tokens, read 2026-12-05; the local model is $0). AI cost = tokens × list price (C6.3).
- **Overview:** Today / This week (Monday to today): received, answered, average time to reply,
  waiting and urgent waiting now; drafts; actions approved; emails by team; a 15-day chart; and
  "Staff time saved" (replies used × minutes per reply × hourly cost) vs "AI cost". The two
  assumptions are editable (`PUT /api/overview/settings`). Charts are inline SVG, no libraries.
  `GET /api/overview` returns display-ready numbers only (`app/metrics.py`).
- **Sample history:** the seed adds 14 days of synthetic daily totals (`daily_history`, fixed
  random seed). Days before the seed day come from it, later days from real activity; sample days
  are drawn lighter with a note (C6.4).
- **Returns arriving:** items a return label was sent for (`app/returns.py`). "Mark received"
  (unopened / opened) creates a refund card checked in code (`return_refund` in `app/actions.py`:
  label sent, received, never refunded twice). The amount is read from the returns policy text,
  the same text the AI quotes (C6.5). `POST /api/returns/{id}/received` with `{"condition"}`, then
  `POST /api/returns/{id}/decision` with `{"decision": "approve" | "dismiss"}`.

Plain-English explainer: [explainers/phase6.md](explainers/phase6.md).

Phase 7, wrap-up: shadow prices have effective dates (`app/pricing.py`): each request is costed at
the price valid on its own UTC day, so a new price never rewrites past costs. Gemini's
$1.50 / $7.50 price is in the table from Jan 1, 2027 (C7.1). Pure-function tests live in
`tests/unit/`; `tests/blackbox/` and `tests/app/` stay HTTP-only.

```
start.bat                                    :: Windows: gateway + app, opens the browser
uv run uvicorn app.main:app --port 8001      # or just the app (gateway on 8000)
uv run python -m app.seed                    # reset the inbox and store records
```
- **Data:** `app/data/cartly.db` (SQLite, not committed). It is created on first start. Paused
  drafts live in `app/data/cartly-drafts.db` and customer memory in `app/data/cartly-memory.db`.
  Reseeding resets both.
- **Settings:**
  - `CARTLY_GATEWAY_URL` (default `http://127.0.0.1:8000/v1`);
  - `CARTLY_DB`;
  - `CARTLY_GATEWAY_MODEL` (default `premium`);
  - `CARTLY_DRAFT_TIMEOUT_S` (default 60, per gateway call);
  - `CARTLY_FOLLOWUP_DELAY_S` (default 5; how long after Send a demo follow-up arrives);
  - `CARTLY_TRIAGE_MODEL` (default `premium`), `CARTLY_TRIAGE_URL` (default: the gateway URL),
    `CARTLY_TRIAGE_TIMEOUT_S` (default 60, per call), `CARTLY_TRIAGE_PACE_S` (default 8, seconds
    between triage runs).

## Setup
Requires [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 if needed.
Dependencies are pinned, and `[tool.uv] exclude-newer` only allows releases at least about 2 weeks old.

```
uv sync
```
Copy `.env.example` to `.env` and set `GROQ_API_KEY` and `GEMINI_API_KEY`:

```powershell
Copy-Item .env.example .env      # PowerShell
```
```
copy .env.example .env           :: cmd
cp .env.example .env             # bash
```

For the fast tier, install [Ollama](https://ollama.com) and run `ollama pull qwen3.5:4b`.

## Run
```
uv run uvicorn gateway.app:app --port 8000
```
Check provider state:
```
curl http://127.0.0.1:8000/health/providers
```

### Fake provider
```
uv run uvicorn fake_provider.app:app --port 9000
```
Point a provider's `base_url` at `http://127.0.0.1:9000/v1`; any model works, and `api_key_env` can be empty.
Controls:
- env vars `FAKE_FAIL_STATUS` and `FAKE_DELAY_MS`;
- `POST /admin/config` (`fail_status`, `fail_count`, `delay_ms`, `error_message`, `error_code`, `retry_after`, `invalid_json`, `reasoning`, `truncate_at`, `reply`, `script`). A `script` is a list of
  steps, one per chat request: `{"content": "..."}` or `{"tool_calls": [{"name", "arguments"}]}`.
  `thought_signatures: true` acts like Gemini 3 (signs tool calls, 400 on a missing signature);
  `strict_tool_calls: true` rejects tool calls that carry `extra_content`;
  `gateway_provider: "groq"` sends that `x-gateway-provider` header (for apps tested without the
  gateway); `usage: {"prompt_tokens", "completion_tokens"}` fixes the token counts;
- `GET /admin/requests` (bodies of every chat request since the last reset);
- `POST /admin/reset`, `GET /admin/stats`, `GET /admin/last_request`.

## Reply-quality test
44 labelled emails (`evals/replies.jsonl`) scored on the suggested action, the facts, false claims and
leaks. It runs the app's real drafting code against the real AI, on a throwaway copy of the demo data.
Start the gateway, then:

```
uv run python -m evals.replies --only s06,a03,x01   # a quick try: three emails
uv run python -m evals.replies                      # all 44; run it again to carry on after a limit
```

The full run takes about half an hour with the default pause (`--pause 30`). Free plans may stop it; the
same command carries on later. Read `evals/reply_results/agent.md` afterwards: code can't judge tone.
`--answers <file>` writes only the emails and correct answers, for review. The bar and its reasons: F4.1.

### Agent or fixed workflow?
`evals/reply_workflow.py` writes the same drafts without an agent: code loads the records and lists the
possible actions, and one AI call picks from the list and writes the reply. The app doesn't use it. To compare:

```
uv run python -m evals.replies                      # the agent, all 44
uv run python -m evals.replies --system workflow    # the workflow, all 44
uv run python -m evals.replies --compare            # side by side, and which one to keep
```

Don't change the app or the test between the two runs; `--compare` refuses if they changed. The rule for
choosing was set before any run: F5.1.

## Tests
GitHub runs the tests on every pull request and on `main`, on Linux and Windows, and checks that the
Docker setup starts (`.github/workflows/tests.yml`). It uses no keys, so live tests are skipped.

Tests start two fake providers (`a`: fast class, small window; `b`: premium class) and the
gateway as real processes on free ports, and only talk to them over HTTP. Live tests
(`@pytest.mark.live`) use the real `providers.toml` and `.env` and are skipped unless `LIVE=1`.
The Ollama live tests skip with a message if Ollama isn't running or the model isn't pulled.

**PowerShell**
```powershell
uv run pytest
```
```powershell
$env:LIVE = "1"; uv run pytest -m live; Remove-Item Env:LIVE
```

**cmd**
```
uv run pytest
set LIVE=1&& uv run pytest -m live
set LIVE=
```

**bash**
```bash
uv run pytest
LIVE=1 uv run pytest -m live
```

## Example: official OpenAI Python SDK
See [examples/quickstart.py](../examples/quickstart.py), which is tested against the gateway and a fake provider:

```
uv run python examples/quickstart.py "Say hello in five words."
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="unused")
resp = client.chat.completions.create(
    model="auto",  # "fast", "premium", or "auto"
    messages=[{"role": "user", "content": "Say hello in five words."}],
    max_completion_tokens=200,
)
print(resp.choices[0].message.content)
```
The gateway does not check client API keys yet. The SDK just requires a non-empty value.

## Notes on reasoning models
- **qwen3.5:4b via Ollama** puts its thinking in `message.reasoning`, and thinking tokens count against
  `max_tokens`. `reasoning_effort = "none"` turns thinking off (`think = false` does not, through the
  OpenAI-compatible endpoint).
- **gpt-oss-120b via Groq** also returns `message.reasoning`. `reasoning_effort` accepts only
  `low`, `medium` or `high`.
- The gateway strips both fields from responses (D3.7).
- **Cold start:** the first Ollama request after the model unloads takes 3.5–4.2 s, and up to 38 s
  when read from a cold disk. Warm requests take 0.11 s. `keep_alive = -1` keeps the model loaded
  until `ollama stop` or an Ollama restart (D3.9).
