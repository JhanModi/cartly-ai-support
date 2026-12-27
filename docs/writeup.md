# Building an AI support inbox I'd actually trust

*What I built, what didn't work, and what the numbers taught me.*

## The problem

Customer support is expensive. A conversation handled by a person costs about $8 on average,
against about $0.10 for self-service (Gartner, 2019). The obvious answer is to let AI write the
replies. But three things get in the way:

- **People don't trust it.** Only 46% of people worldwide say they're willing to trust AI systems
  (KPMG and the University of Melbourne, 2025, 48,340 people in 47 countries).
- **AI makes things up.** A reply that promises a refund the store never agreed to is worse than
  a slow reply.
- **Customer data leaks.** In one study, 8.5% of the prompts employees sent to AI tools contained
  sensitive information, and almost half of those could have exposed customer data (Harmonic
  Security, Q4 2024).

I wanted to see what it takes to build the AI part *properly*: the AI does the slow work, people
keep the decisions, customer data stays protected, and a manager can see whether it's worth the
money.

## What I built

Two pieces, each built in small, numbered steps with a decision log.

**An AI gateway.** One OpenAI-compatible endpoint in front of three providers: Groq and Google
Gemini (free plans) and a small model running on my own laptop through Ollama. Apps ask for a
*tier* ("fast" or "premium"), not a model. The gateway:

- picks a provider and fails over to the next one when a provider is down, slow or rate-limited;
- keeps a circuit breaker per provider, so it stops hammering one that's failing;
- checks that a request fits the model's context window before sending it;
- removes personal data (emails, phone numbers, card numbers, API keys, passwords) before a
  request reaches an outside provider, and puts the real values back in the answer;
- never passes a provider's raw error messages back to the app.

**Cartly Support**, a support inbox for a fictional online store, built on the gateway in six
phases:

1. a basic inbox with AI drafts;
2. drafts written by a LangGraph agent that looks up the store's records, but only ever for the
   customer who sent the email;
3. suggested actions (refunds, Express upgrades, replacements, return labels) that code checks and
   a person approves before anything happens;
4. long-term memory about each customer, with a defence against customers planting false "facts";
5. automatic triage with the OpenAI Agents SDK: a triage agent hands each email to a Billing,
   Shipping, Returns or General specialist, which flags urgency;
6. a manager's Overview: how many AI drafts people actually kept, and the staff time saved against
   the AI cost.

Everything runs with one `docker compose up`.

## Lessons, with the evidence

### 1. No router was worth shipping, so the safe default stayed

The gateway was supposed to route each request automatically: easy questions to the free local
model, hard ones to a premium model. I wrote the rule for success **before** running anything: on
a held-back test set, at most 15% of the prompts that needed premium could be sent to the cheap
model. That's at most 2 misses out of 15.

I built three candidates and tuned them on a separate development set:

- **Hand-written rules (v2)** looked promising on the development set, matching 13 of 37 prompts as
  safe for the cheap model. On the test set they matched **0 of 27**. Each pattern was backed by
  only one or two examples, and new wording didn't fit any of them. That's overfitting, in its
  plainest form.
- **An AI judge** (the small local model deciding, for each request, which tier it needs) was the
  only candidate that saved money: it sent about 41% of requests to the cheap model, with the best
  accuracy (66.7%). But it sent **4 of 15** premium prompts to the cheap model: 26.7%, against a bar
  of 15%.

So no router both met the bar and saved money. The v2 rules met it, but only by sending everything
to premium, and the judge saved money but missed it. `auto` routing therefore defaults to always
using premium, which does the same as the v2 rules with less code. It's tempting to
lower the bar after seeing the results, or to ship the judge anyway for the savings. Both would
have defeated the point of writing the rule first.

The four misses were telling: a short incident summary where the small model invented follow-up
actions, an "out of office" message in Portuguese it mistranslated, years of experience worked out
from a CV with inconsistent arithmetic, and an incomplete `git stash` workflow. They all looked
easy. **The bottleneck wasn't the router, it was the small model**: no judge can tell from a
request alone that the cheap model will get it subtly wrong. Routing is parked until there's a
stronger cheap model and a fresh test set, because this one is now spent.

### 2. PII recall dropped from 100% to 75% on data it hadn't seen

The gateway's personal-data detectors are regular expressions plus validation (for example, the
Luhn checksum for card numbers). On the examples I built them against, they found **38 of 38**
detectable items: 100%.

Then I asked for a holdout: ten rows written by someone else, which I didn't look at until the
detectors were frozen. On those, recall was **6 of 8: 75%**. The two leaks:

- a Stripe-style test key (`sk_test_…`): my list knew OpenAI's `sk-` prefix but not this one;
- a phone number written as a bare run of digits, with no "phone" or "call" before it.

The fix was to fix the *kind* of leak, not the two rows. A generic secret detector looks at shape,
randomness (entropy) and a nearby word like "key" or "token", so a new provider's key format no
longer needs a new rule. Bare digit runs are now treated as phone numbers unless a word like
"order" or "invoice" comes right before them.

The lesson: a number measured on your own examples tells you almost nothing about new data. It's
also why I didn't trust that detector alone to scan this project's history for leaked keys before
publishing it (see the end).

### 3. "When unsure, choose the safe outcome" kept coming back

The same principle turned up in three unrelated places, each time as a deliberate choice:

- **Routing:** when no router proved itself, requests go to premium. Inside the AI judge, every
  failure (a timeout, an error, an answer that isn't exactly "fast" or "premium") goes to premium
  too. Wrongly choosing premium costs money; wrongly choosing fast costs quality.
- **Privacy:** a bare run of 10 to 15 digits is redacted unless something proves it's harmless,
  such as "order number" right before it. That costs a little: Unix timestamps and one barcode in
  the test set get redacted too. A new provider is treated as untrusted (its requests get redacted)
  until someone marks it trusted.
- **Memory:** a note about a customer only becomes a "fact" if every detail in it matches the
  store's records. Everything else is stored as "Customer says: …". The check is deliberately
  strict: a true note with a word that isn't in the records is shown as a claim. That errs in the
  safe direction.

In each case I also wrote down what the safe choice costs, so it's a decision rather than a reflex.

### 4. The small model was weakest at judgment

The local model (`qwen3.5:4b`) is free, fast and private. It's good at plain work. It struggled
whenever the task was a judgment call:

- **Was its own answer good enough?** I labelled 64 prompts by reading the small model's actual
  answers. It wasn't good enough for 34 of them (53%). That's why customer-facing drafts never fall
  back to it, even when both premium providers are rate-limited: Cartly says "try again" instead.
- **Routing:** as the AI judge it under-routed 4 of 15 premium prompts (lesson 1).
- **Triage urgency:** I compared it with premium on the 17 demo emails, with a rule fixed in
  advance: keep the small model if it agrees on team and urgency for at least 15. It agreed on
  **13**. On the team alone it agreed on 16 of 17, but on urgency only 14. It missed two urgent
  emails that premium caught: an address change before dispatch, and a follow-up about a customer's
  flight. So triage runs on premium.

Sorting was fine. Deciding what matters was not.

### 5. The Agents SDK's tracing default would have sent data to OpenAI

The triage step uses the OpenAI Agents SDK, pointed at my own gateway. By default the SDK also
exports a trace of every run to OpenAI, and those traces include the conversation. Here that
would mean customer emails going to a company the gateway was built to keep them away from.

Tracing is switched off twice: once globally at import, and again on every run. Before adding the
SDK, I checked it in a scratch environment with a guard on every network connection and on the
SDK's trace exporter. The only connection was to my own machine, and **0 traces** were exported.
The LangGraph side has the same kind of default (LangSmith tracing), and that's forced off too.

The lesson: an agent framework's defaults are part of your data-protection story. Read them.

### 6. Gemini's signatures that LangChain dropped

Gemini 3 attaches an opaque "thought signature" to each tool call. On the next request, every
tool-call step in the current turn must carry its signature back, or Gemini rejects the request
with an HTTP 400. LangChain's OpenAI client quietly drops fields it doesn't know when it rebuilds
the conversation, so multi-step agent runs failed on Gemini.

Two fixes:

- In Cartly, a small subclass of LangChain's client keeps each tool call's extra data and puts it
  back on the next request. A test proves it: with the plain client, it fails.
- In the gateway, signatures go back to Gemini byte-for-byte, and providers that don't use them
  never see them. If Groq answers one step of a turn and Gemini the next (after a failover), the
  step without a signature gets Google's documented placeholder. Otherwise one failover would make
  every later Gemini step in that turn fail.

The lesson: "OpenAI-compatible" is a family resemblance, not a guarantee. A gateway is exactly the
place to absorb those differences.

## What else is worth knowing

- **The AI never acts on its own.** It can only *suggest* a refund. Code checks the suggestion
  against the records and the policy, a person approves it, and code carries it out exactly once,
  even if the button is clicked twice.
- **The customer is fixed in code.** The agent's lookup tools take no customer argument at all, so
  no wording in an email can make it read someone else's orders.
- **Measuring value honestly.** The Overview counts only drafts people sent unchanged or lightly
  edited, and counts regenerations against the AI. Because the project runs on free plans, every
  AI request is costed at the providers' public list prices ("shadow pricing"), with dates, so a
  price change never rewrites past costs.
- **Before publishing**, I scanned every version of every file in the git history with two
  scanners: the gateway's own secret detector and gitleaks. I also confirmed that `.env` and the
  database files were never committed.

## What I'd do next

- A stronger cheap model, then a fresh labelled test set to try routing again.
- A name detector for privacy (names are the biggest known gap), tested on a new holdout.
- Shared breaker state (for example Redis) so several gateway instances agree on which provider is
  down.
- Streaming replies, which needs care when a placeholder like `[EMAIL_1]` is split across chunks.
