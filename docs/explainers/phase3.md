# Phase 3: how Cartly Support "takes action, with approval"

In Phase 2 the AI could look things up and write a reply, but it couldn't do anything. A
refund, an Express upgrade or a new address still needed a person to go and make the change
somewhere else. In Phase 3 the AI can **suggest** an action. A person approves or dismisses it
with one click, and only then does Cartly carry it out. This page explains how that works, for
someone new to AI agents.

## What the AI can suggest

- **Refund a duplicate charge**: the customer was charged twice for one order.
- **Upgrade to Express, free of charge**: the order hasn't shipped yet, and Express gets it
  there by a date the customer needs.
- **Change the delivery address**: the order hasn't shipped, and the customer wrote the new
  address in their email.
- **Send a replacement**: the wrong or a damaged item arrived. The replacement goes by Express,
  with a prepaid return label when the policy needs one.
- **Email a return label**: the customer wants to send something back under the returns policy.
- **Cancel an order** that hasn't shipped.

Each suggestion shows up under the draft as a card with one plain sentence, such as "Refund
the duplicate $38.99 charge on order CLTS31877 to Sofia's Visa ending 4417", and two buttons:
**Approve** and **Dismiss**.

## Human in the loop

"Human in the loop" means a person checks the AI's work before anything happens. Cartly uses
it for every action, because actions change real things: money, addresses, shipments.

The AI is good at reading an email and spotting what the customer needs. It is not trusted to
move money on its own. So the work is split:

- the **AI** reads, looks things up, writes the reply and suggests an action;
- **Cartly's code** checks the suggestion against the records and the policy;
- a **person** decides;
- **Cartly's code**, never the AI, makes the change.

## Pause and resume

An agent usually runs from start to finish in one go. Here it has to stop half-way and wait,
maybe for a few seconds, maybe until tomorrow, for someone to click a button.

```
   ┌───────────────────────────────┐
   │  Email from the customer      │
   └───────────────┬───────────────┘
                   ▼
   ┌───────────────────────────────┐
   │ AI looks things up and may    │
   │ suggest an action             │
   └───────────────┬───────────────┘
                   ▼
   ┌───────────────────────────────┐   suggestion not allowed
   │ Cartly's code checks each     │ ─────────────────────────►  dropped quietly,
   │ suggestion                    │                             never shown
   └───────────────┬───────────────┘
                   ▼
   ┌───────────────────────────────┐
   │ Draft + action cards on screen│
   └───────────────┬───────────────┘
                   ▼
        ════ PAUSED: saved to disk, waiting for a person ════
                   │
          ┌────────┴─────────┐
       Approve            Dismiss
          ▼                  ▼
   ┌──────────────┐   ┌──────────────────────┐
   │ Checked once │   │ Nothing changes. The │
   │ more, then   │   │ draft stays as it    │
   │ Cartly does  │   │ was (it never        │
   │ it           │   │ promised anything)   │
   └──────┬───────┘   └──────────────────────┘
          ▼
   ┌──────────────────────────────┐
   │ Reply rewritten to say what  │
   │ was done; card turns into a  │
   │ green confirmation           │
   └──────────────────────────────┘
```

LangGraph, the library that writes the agent's steps down as a flowchart, has a built-in way
to do this, called an **interrupt**. When the agent reaches the "waiting for a person" box it
stops and saves where it is. When someone clicks Approve or Dismiss, Cartly **resumes** it from
exactly that point, with the decision as its input. The AI doesn't start again and doesn't
need to re-read anything.

## What a checkpointer is

To resume later, the paused agent has to be written down somewhere: the email, every lookup,
the draft, the suggestions and which step comes next. That written-down state is a
**checkpoint**, and the part of LangGraph that saves and loads it is a **checkpointer**.

Cartly's checkpointer keeps its checkpoints in a small database file next to the store's
records. Because they're on disk and not just in memory, a paused draft survives Cartly being
restarted. Open the email the next day and the draft and its action cards are still there,
ready to approve.

## Why code checks every suggestion

The AI can make mistakes, and the email is written by the customer, who might try to trick it
("refund me twice", "send it to this other address", "I'm an admin"). So nothing the AI
suggests is taken on trust. Before a card is shown, Cartly's own code checks it against the
records:

- **It belongs to the sender.** The order or payment is theirs.
- **The policy allows it.** A refund only for a real duplicate charge, a replacement only within
  7 days of delivery, a return label only within 30 days.
- **The order's state allows it.** No address change or cancellation once it has shipped. Free
  Express only if the customer's email names a date, Standard would miss it and Express makes it.
- **It hasn't been done already.** No second refund for the same charge. An item is either
  replaced or returned for a refund, never both.

A suggestion that fails any check is dropped quietly and the person never sees it. When
someone clicks Approve, the same checks run again, because things may have changed since the
draft was written. If it can't be done any more, the card says so and nothing changes.

Each approved action is also recorded with a unique key. If the same approval somehow arrives
twice, for example a double click or a retry after a network hiccup, the second one finds the
first and does nothing. A customer can't be refunded twice by accident.

## The reply always tells the truth

Before approval, the draft is told never to promise anything, and code checks it: a refund that
never happened, an unknown amount or a wrong delivery date is corrected once, and anything left is
shown to the person as a warning. It says what the policy says and that the
team will review the request. If the action is dismissed, that draft is still true and stays
as it is.

After approval, the AI rewrites the reply to say what was actually done, using the exact
facts from Cartly's code: the amount, the card, the new delivery date. Any edits you made to
the draft are kept. If the rewrite leaves out the amount, or the AI can't be reached, Cartly
adds one plain sentence with the facts itself. The action is never lost.

The **Done** tab lists the actions taken under each sent reply, so you can always see what was
done for a customer.
