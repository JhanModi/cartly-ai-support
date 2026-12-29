# Cartly Support: an AI support inbox you can trust, on a gateway you control

[![Tests](https://github.com/JhanModi/cartly-ai-support/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/JhanModi/cartly-ai-support/actions/workflows/tests.yml)

**An AI-assisted customer support inbox for a fictional online store. It drafts replies from the
store's real records, suggests refunds and fixes that a person approves, and keeps customer data
away from AI providers. It runs on its own AI gateway, which handles failover, privacy and cost.**

![The Cartly inbox: emails sorted by team and urgency, with an AI draft beside the customer's order](docs/screenshots/1-inbox-light.png)

## The problem

Support is expensive, and AI that answers customers is hard to trust:

- **Cost.** A support conversation with a person (phone, chat or email) costs about **$8.01 on
  average**, against about $0.10 for self-service, in a Gartner poll of service leaders
  ([Gartner, 2019](https://www.gartner.com/en/newsroom/press-releases/2019-09-25-gartner-says-only-9--of-customers-report-solving-thei)).
- **Trust.** Only **46%** of people worldwide are willing to trust AI systems, in a survey of
  48,340 people in 47 countries
  ([KPMG and the University of Melbourne, 2025](https://kpmg.com/xx/en/our-insights/ai-and-technology/trust-attitudes-and-use-of-ai.html)).
- **Data leaks.** **8.5%** of the prompts employees sent to AI tools contained sensitive
  information, and 45.8% of those could have disclosed customer data
  ([Harmonic Security, Q4 2024, via SiliconANGLE](https://siliconangle.com/2025/01/16/study-finds-nearly-one-ten-generative-ai-prompts-business-disclose-potentially-sensitive-data/)).

So the AI should do the slow part (look things up, write the first draft) while people keep the
decisions, customer data stays protected, and someone can see whether it's worth the money.

## What it looks like

| | |
|---|---|
| ![A draft reply with its "Based on" line naming the records it used](docs/screenshots/2-draft-light.png) | ![A suggested refund with Approve and Dismiss buttons](docs/screenshots/3-approval-before-light.png) |
| **Drafts from the records.** A quiet line says what each draft was based on. | **Actions wait for a person.** The AI suggests; code checks; a person approves. |
| ![After approval: "Refunded $38.99 to Visa ending 4417" and the reply rewritten to say so](docs/screenshots/4-approval-after-light.png) | ![The customer card with "What we know" notes and previous conversations](docs/screenshots/5-customer-memory-light.png) |
| **After approval** the refund is made once and the reply says so. | **Memory.** Notes about each customer, with where each came from. |
| ![The Overview: emails per day, staff time saved vs AI cost](docs/screenshots/6-overview-light.png) | ![Returns arriving: a refund card for a returned item](docs/screenshots/7-returns-light.png) |
| **Overview** for a manager: volume, draft acceptance, staff time saved vs AI cost. | **Returns arriving.** Refunds follow the store's written policy. |

Dark mode versions are in [docs/screenshots/](docs/screenshots/).

## What each part demonstrates

| Part | What it shows | Read more |
|---|---|---|
| **AI gateway** | **AI infrastructure.** One OpenAI-compatible endpoint in front of Groq, Gemini and a local model (Ollama). Failover between providers, circuit breakers, context-window checks, routing measured with evals, and personal data (emails, phone numbers, card numbers, keys) redacted before it reaches an outside provider, then restored. | [developer guide](docs/developer.md) |
| **Drafting** | **A LangGraph agent with scoped tools.** The agent looks up orders, payments and policy, but only ever for the sender: the customer is fixed in code from the email address, so a prompt can't reach anyone else's records. Code then checks each draft for refunds that never happened, unapproved promises and wrong amounts or dates, and warns the person before they send it. | [explainer](docs/explainers/phase2.md) |
| **Approvals** | **Human-in-the-loop.** The agent may only *suggest* a refund, an Express upgrade, a replacement and so on. Code checks each suggestion against the records and policy; the draft pauses (LangGraph `interrupt` with a saved checkpoint) until a person approves; the action runs exactly once. | [explainer](docs/explainers/phase3.md) |
| **Memory** | **Long-term memory with a defence against poisoning.** Short notes per customer, kept across conversations. A note only counts as a fact if it matches the records; anything else is stored as "Customer says: …", so a customer can't talk the AI into believing them. | [explainer](docs/explainers/phase4.md) |
| **Triage** | **Agents SDK handoffs.** Every email is sorted on arrival by a triage agent that hands off to a Billing, Shipping, Returns or General specialist, which flags urgency with a reason. Tracing to OpenAI is switched off. | [explainer](docs/explainers/phase5.md) |
| **Overview** | **Shadow pricing.** The project runs on free plans, so the Overview prices every AI request at the providers' public list prices (dated, so a price change never rewrites the past) and sets that against staff time saved, counting only drafts people actually kept. | [explainer](docs/explainers/phase6.md) |

The story of how it was built, including the experiments that didn't work, is in
[docs/writeup.md](docs/writeup.md).

## How it fits together

```mermaid
flowchart LR
    user([Support agent<br>in the browser]) --> cartly

    subgraph cartly [Cartly Support app]
        ui[Inbox and Overview] --> agents[Drafting agent · LangGraph<br>Triage agents · Agents SDK<br>Memory notes]
        agents --> checks[Action checks<br>in code]
        db[(SQLite: store records,<br>paused drafts, memory)]
        agents --- db
        checks --- db
    end

    agents -- "OpenAI-style requests" --> gw

    subgraph gw [AI gateway]
        route[Tiers and routing] --> pii[PII redaction<br>and restore]
        pii --> fail[Failover and<br>circuit breakers]
    end

    fail --> groq[Groq]
    fail --> gemini[Gemini]
    fail --> ollama[Ollama<br>on this computer]
```

The app never talks to a provider directly: every AI request goes through the gateway, which
picks the provider, removes personal data for outside providers and restores it in the answer.

## How it's tested

- **Automatic tests.** More than 450 tests run on Linux and Windows for every pull request, and
  the Docker setup is built and started too. They use a stand-in AI provider, so they need no keys.
- **Measured, not assumed.** Routing and privacy were scored on labelled examples, including ones
  held back until the end. The routing pass mark was set in advance; no automatic router met it and
  saved money too, so the safe default stayed.
- **Reply quality.** 44 labelled emails check the AI's drafts for the right action, the right
  facts, false claims and data leaks. The pass mark, 40, was set before the first real run.
- **Agent or fixed workflow?** Neither has reached it yet, so a person still has to read every draft:

  | Emails passed | Agent (in the app) | Fixed workflow (one AI call) |
  |---|---|---|
  | First run | 34 of 44 | 35 of 44 |
  | After fixing what it showed | 34 of 44 | 39 of 44 |
  | New, harder emails, graded by reading | 1 of 13 | 3 of 13 |

  The second run is on the emails the fixes came from, so it flatters both. The last row is the
  honest one: both versions were frozen first, and the replies were saved before the grading rules
  were opened. Both do poorly when a customer is unsure, sets a condition or needs an exception, so
  the AI only drafts, and a person checks every reply and action. Every reply is in
  [evals/reply_results/](evals/reply_results/) and [evals/holdout/results.md](evals/holdout/results.md).

How to run them: [docs/developer.md](docs/developer.md). Why things are the way they are:
[docs/decisions.md](docs/decisions.md), which starts with the five decisions that matter most.

## Run it

**With Docker (one command).** You need [Docker Desktop](https://www.docker.com/products/docker-desktop/).
Copy `.env.example` to `.env` and add free API keys for Groq and Google AI Studio, then:

```
docker compose up --build
```

Open http://localhost:8001. The demo data is created on first start. To start over:
`docker compose down -v`.

The local model is optional: install [Ollama](https://ollama.com) on your computer and run
`ollama pull qwen3.5:4b`. The containers reach it on your machine, so it still uses your GPU.
Your keys are read from `.env` when the containers start and are never built into the images.

**Without Docker (Windows).** Install [uv](https://docs.astral.sh/uv/), add the `.env` file as
above, and double-click `start.bat`. On any system: `uv run uvicorn gateway.app:app --port 8000`
and `uv run uvicorn app.main:app --port 8001`.

Setup details, configuration and tests: [docs/developer.md](docs/developer.md).
A three-minute walkthrough: [docs/demo-script.md](docs/demo-script.md).

## What's real vs. sample data

| Real | Sample or simulated |
|---|---|
| Every AI request: drafts, triage and notes come from real models (Groq, Gemini or the local model) through the real gateway. | The store, its customers, orders, products and the 14 inbox emails are fictional. |
| Every check, approval and refund calculation runs in code against the store's records. | Sending a reply is simulated: nothing leaves the app. Refunds and upgrades only change the demo database. |
| Today's numbers on the Overview, counted from what you do in the app. | The 14 days before the demo reset are **sample history**, generated the same way every time and drawn lighter, with a note on screen. |
| Token counts reported by the providers. | AI cost is a **shadow price** (tokens × public list price); the free plans used here bill nothing. |
| The routing and privacy evals, run on labelled datasets in `evals/`. | Those datasets were written for this project, not taken from real customers. |

## License

MIT, see [LICENSE](LICENSE).
