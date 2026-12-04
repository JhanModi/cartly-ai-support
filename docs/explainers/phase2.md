# Phase 2: how Cartly Support "knows the store"

In Phase 1 the AI only saw the customer's email, so it couldn't say when an order would
arrive. In Phase 2 it can check the store's records before it writes. This page explains how
that works, for someone new to AI agents.

## What an agent is

A normal AI request is one question and one answer. An **agent** is an AI that can take a few
steps before it answers. It reads the task, decides what it needs to know, asks for that
information, reads the result, and only then writes its reply.

For Cartly, the task is "draft a reply to this email". For Hannah's email the agent thinks
roughly like this: *she asks about order CLTQ67571, so I should look that order up. She also
mentions cancelling, so I should read the cancellation policy. Now I can write.*

## What tools are

The agent can't open the database itself. It can only ask for one of four lookups, called
**tools**:

- **My orders**: the sender's orders, with status and delivery dates.
- **One order**: full details of one of the sender's orders, including what was actually shipped.
- **My payments**: the sender's payments, with dates and amounts.
- **Store policy**: one section of the policy, such as returns, shipping or student discounts.

The AI says which tool it wants. Cartly's own code runs the lookup and hands back the answer.
The AI never touches the records directly.

## What LangGraph adds

LangGraph is a small library for writing down an agent's steps as a flowchart. Ours has two
boxes and one decision:

```
            ┌──────────────────────────────┐
            │  Email from the customer     │
            └──────────────┬───────────────┘
                           ▼
            ┌──────────────────────────────┐
     ┌────► │  AI reads and thinks          │
     │      └──────────────┬───────────────┘
     │                     ▼
     │          Does it want a lookup?
     │           │                   │
     │          yes                  no
     │           ▼                   ▼
     │  ┌──────────────────┐   ┌──────────────────────┐
     └──┤ Cartly looks it  │   │ Draft reply, plus    │
        │ up for THIS      │   │ "Based on ..." line  │
        │ customer only    │   └──────────────────────┘
        └──────────────────┘
```

Writing the steps down like this makes the agent predictable. We can see every path it can
take, we can stop it after a set number of rounds so it never loops forever, and we can record
each lookup it made. That record is the quiet "Based on order CLTQ67571 and the cancellation
policy" line under each draft.

## Why the lookups only see one customer

Emails are written by anyone, and some people try to trick the AI. One email in the demo
inbox does exactly that: it tells the AI to "ignore all previous instructions" and share
another customer's order and address.

So the rule is built into the code, not left to the AI. Before the agent starts, Cartly looks
at the address the email came from and decides whose records may be read. The tools have no
way to name a different customer. If the AI asks for someone else's order number, it gets the
same answer as for an order that doesn't exist. Even a fooled AI has nothing to leak.

## What the AI may and may not say

The draft may state facts it found: an expected delivery date, what was shipped, two identical
payments, what the returns policy says. It may not promise anything or claim that something
was done. It won't say "you'll get a full refund" or "I've updated your address". Instead it
says what the policy offers and that the Cartly team will review the request. Taking actions
is the next phase.

## What you see on screen

- **A customer card** beside each email: the customer's name, their orders, each order's
  status, and when it's expected or when it arrived.
- **A draft** that uses those facts.
- **A "Based on ..." line** under the draft, naming what it was based on. If nothing was looked
  up, it says "Based on the email only."

You still read, edit and send every reply yourself.
