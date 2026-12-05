# Phase 5: how Cartly Support does "smart triage"

Until now, every email in the inbox looked the same: a name, a subject and the first two lines.
Staff had to open each one to know whether it was a billing question or an angry customer whose
parcel will miss their flight. In Phase 5 every email is sorted as soon as it arrives. It gets a
team tag (Billing, Shipping, Returns or General), a red **Urgent** flag with a short reason when
something time-critical is at risk, and a one-line summary in place of the raw preview. Filter
chips above the inbox show just the urgent ones, or just one team's. This page explains how that
sorting works, for someone new to AI agents.

## What the OpenAI Agents SDK is

An "agent" is an AI model given a job, some instructions and a few tools it may use. A **software
development kit (SDK)** is a ready-made library that saves you from writing the plumbing yourself.
The OpenAI Agents SDK is a small library for building agents: you describe each agent (its name,
its instructions, its tools), and the SDK runs the back-and-forth with the model. It sends the
request, runs whichever tool the model asks for, sends the result back, and stops when the job is
done.

Despite the name, it doesn't have to talk to OpenAI. Cartly points it at our own gateway, which
decides which model actually answers. Two settings make sure nothing leaves for OpenAI:

- it uses the plain "chat" style of request that our gateway understands;
- its built-in **tracing**, a feature that uploads a record of every step to OpenAI's dashboard, is
  switched off.

## What handoffs are

A **handoff** is one agent passing the conversation to another, more specialised agent, the way a
receptionist puts you through to the right department. To the model it looks like a tool: "transfer
to Billing". When the model picks it, the SDK swaps agents and the specialist carries on with the
same email.

```
   New email arrives
          │
          ▼
  ┌────────────────┐   reads it and picks ONE team
  │  Triage agent   │───────────────────────────────┐
  └────────────────┘                                │  handoff
          │            │            │               │
          ▼            ▼            ▼               ▼
     ┌─────────┐  ┌──────────┐  ┌─────────┐   ┌─────────┐
     │ Billing  │  │ Shipping │  │ Returns │   │ General │
     └────┬────┘  └────┬─────┘  └────┬────┘   └────┬────┘
          │  may look at THIS customer's orders or payments
          │  (read-only, chosen by code from the sender)
          ▼
   files the result: urgent or normal · short reason · one-line summary
          │
          ▼
   Inbox row: [Shipping]  [Urgent] Needs it before Dec 18 flight
              "Wants the phone cases before Dec 18, or a refund"
```

Each specialist knows what counts as urgent for its team. It may look things up first, for example
whether the order has shipped yet, through the same kind of lookups the drafting agent has. The
lookups only ever show the sender's own records, because Cartly's code picks the customer from the
email address and the AI can't choose another one. When the specialist has decided, it "files" its
answer through a special tool. Cartly's code checks the answer: the team must be one of the four,
urgency must be urgent or normal, and the reason and summary are trimmed to a short line. Only then
is it saved.

Sorting runs in the background, one email at a time, and never holds up the inbox. If it goes wrong
(the model rambles instead of filing, or the AI service is down), the email gets one more try once
the others are done. If that fails too, the email simply shows as before, without tags.

## The "Repeat issue" badge is not AI

When you open an email, Cartly may show an amber badge such as **"Repeat issue: damaged item,
October"**. Code adds this, not the AI. It reads the customer's previous conversations (from the
Phase 4 memory, the sender's own only), sorts each one into a few kinds of problem using a simple
word list (damaged or wrong item, delivery problem, double charge, password trouble) and compares
them with today's email. A similar problem in the last six months earns the badge. A follow-up about
the same order isn't counted as a repeat. A rule like this is predictable and costs nothing, and
that's exactly what a badge needs.

## LangGraph or the Agents SDK: when you'd pick each

Cartly now uses both, on purpose.

| | LangGraph (drafting replies) | Agents SDK (triage) |
|---|---|---|
| Shape | You draw the whole flowchart: every step and every arrow | You describe agents and who can hand off to whom; the SDK runs the loop |
| Pausing | Built in: a draft can wait days for "Approve" and survive a restart | Not its focus; a run is meant to finish in one go |
| Memory | Checkpointer (one draft's state) and store (long-term notes) | Optional sessions; triage doesn't need memory |
| Control | Very fine: code steps between AI steps, checks, retries | Lighter: instructions, tools, handoffs, a few switches |
| Amount of code | More | Less |

- **Pick LangGraph** when the work has to stop and wait for a person, run checks in code between AI
  steps, or keep careful state over time. Drafting a reply that may suggest a refund, wait for
  approval, then reword itself is that kind of job.
- **Pick the Agents SDK** when the job is a short, self-contained conversation that ends with an
  answer, and the natural design is "a front desk that passes you to the right specialist". Sorting
  an email fits: it starts, hands off once, files a result and is done.

## Why triage was meant to run on the local model, and why it uses premium for now

Cartly can ask two kinds of model through the gateway: **fast** (a small model running on this
computer) and **premium** (larger models from online providers, on free plans with daily limits).
The local model looked like the right choice for triage:

- **It's internal.** The tags help staff sort the inbox; the customer never sees them. A slightly
  plainer summary is fine.
- **It's a simple job.** Pick one of four teams, decide urgent or not, write one line.
- **It runs on every email.** That's two to four model calls per email. On the free online plans
  those calls use up the allowance that drafting replies needs.
- **It's private and quick.** On this computer the email text goes nowhere else, and each email
  takes about two seconds.

We didn't just assume it was good enough. We ran triage on all 17 demo emails with both models
and compared them, with the rule set before the run: keep the local model if both agree on team
**and** urgency for at least 15 of the 17.

They agreed on 13. The team was right in 16 of 17 cases; the gaps were mostly about urgency. The
local model called Marco's change of address "normal" even though the order could go to his old
flat, and it called Hannah's "will it really arrive before my flight?" follow-up normal too. A
missed Urgent flag is the costly kind of mistake in a support inbox, so by the rule we set, triage
uses **premium**.

That costs free allowance, so Cartly paces it: it sorts one email every few seconds instead of all
at once, and stays inside the online providers' per-minute limits. With the online model, personal
details are removed from the text before it leaves this computer, as for drafts. Switching back to
the local model is one setting, if a later, better small model passes the same check. The full
comparison is in `docs/decisions.md` (entry C5.4).
