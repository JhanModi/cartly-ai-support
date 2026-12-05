# Phase 6: how the Cartly Overview measures whether the AI is worth it

Cartly now drafts replies, suggests actions, remembers customers and sorts the inbox. A manager
will reasonably ask: is any of this actually helping, and what does it cost? Phase 6 adds an
**Overview** tab to answer that. It also closes a loop left open in Phase 3: when a customer's
returned item arrives back at the warehouse, staff can mark it received and refund the customer.

This page explains every number on the Overview, the assumptions behind them, and why the most
important one, draft acceptance, is measured the way it is.

## What the Overview shows

At the top, a switch picks **Today** or **This week**. This week means Monday to today, so on a
Monday it only covers Monday.

- **Received:** emails that arrived in the period.
- **Answered:** replies sent in the period. This can be higher than Received, because some replies
  answer emails that arrived the day before.
- **Average time to reply:** for each reply sent in the period, the time from the email arriving to
  the reply being sent, averaged.
- **Waiting now** and **Urgent waiting now:** how many emails are waiting for a reply right now, and
  how many of those the triage step flagged urgent. These are always "right now", whatever the
  period.
- **Emails per day:** the last 15 days. Each bar is the emails received that day, and the line is
  the replies sent.
- **AI drafts:** of the replies sent from an AI draft, how many were sent unchanged, lightly edited
  or heavily edited (explained below). Also how often a draft was regenerated, and how many replies
  were written without any draft.
- **Actions approved:** refunds (how many and the total in dollars), Express upgrades, replacements
  and return labels that a person approved.
- **Emails by team:** how many emails were sorted to Billing, Shipping, Returns and General.
- **Value:** "Staff time saved" next to "AI cost", explained below.
- **Returns arriving:** items a return label was sent for, explained at the end.

## Draft acceptance: the honest measure

It's easy to measure what an AI *produces*: 50 drafts written today. That says nothing about
whether they were any good. A draft that a person deletes and rewrites from scratch took the AI a
few seconds and saved the person nothing; arguably it cost them the time to read it.

What matters is how much of the AI's work a person **kept**. So for every reply that's sent, Cartly
compares two texts:

1. the AI's draft as it was on screen before the person touched it;
2. the text the person actually sent.

It then gives the reply one of four labels:

- **Sent unchanged:** the same words. Extra spaces or blank lines don't count as changes.
- **Lightly edited:** most of the draft survived. In practice: a typo fixed, a greeting changed, a
  sentence added or removed.
- **Heavily edited:** a sentence or more rewritten, up to a complete rewrite.
- **Written without a draft:** the person wrote the reply themselves. These are shown separately
  and never count as AI value.

### How "lightly" and "heavily" are told apart

Cartly lines up the two texts word by word and works out how much of them matches, as a score from
0 (nothing in common) to 1 (identical). It's the same idea as the "track changes" view in a word
processor. Before choosing where to draw the line, we took two real drafts and made typical edits
to them:

- fixing a typo or tweaking the greeting scored about 0.96;
- adding a sentence scored 0.93 to 0.96;
- removing a sentence scored 0.82 to 0.89;
- rewording one sentence scored about 0.76;
- rewriting the reply scored 0.07 to 0.27.

The line is at **0.80**. Small fixes and adding or removing a sentence count as light; rewording a
sentence or more counts as heavy. When in doubt we drew the line on the strict side, because only
unchanged and lightly edited replies count towards the value figure.

### Two rules that stop the number flattering the AI

- **Regenerating is counted.** If someone presses Regenerate four times and sends the fifth draft
  unchanged, that's not really a draft accepted as is: they rejected four first. So Cartly counts
  regenerations and shows them as, for example, "1 in 5 drafts regenerated before sending".
- **A person's edits are never absorbed into the "AI version".** When a person approves an action
  (say, a refund), the AI rewrites the draft to say the refund was made, starting from what the
  person had written. If we compared the sent text only with that rewrite, everything the person
  wrote before approving would look like the AI's work. So Cartly measures the edits made before
  the approval too, and keeps whichever is larger: the edits before the approval or the edits
  after it.

## Value: staff time saved vs AI cost

**Staff time saved** = replies used × minutes saved per reply × staff cost per hour ÷ 60.

- A **reply used** is one sent unchanged or lightly edited. Heavily edited replies and replies
  written without a draft count as no time saved.
- **Minutes saved per reply** is an assumption: how long it would take a person to look up the
  order and write that reply themselves, minus the time to read and check the draft. The default is
  6 minutes.
- **Staff cost per hour** is also an assumption: the default is $25 an hour.

Both appear in plain words under the figures, and a manager can change them with **Change**. The
new values are saved and every figure, past days included, is recalculated.

**AI cost** is what all the AI work would have cost at the providers' public list prices: every
draft (including ones that were regenerated or never sent), every triage run and every note
written about a customer. For each request, the gateway reports which provider answered and how
many tokens (pieces of words) went in and came out. Cost is tokens × that provider's published
price per token.

## Shadow pricing, and why companies use it

Cartly runs on free plans and on a model on this computer, so the real bill is $0. That doesn't
mean the AI is free:

- free plans have limits, and a real store would outgrow them quickly;
- the local model is only free because this computer is already paid for.

**Shadow pricing** means putting a realistic price on something you aren't actually paying for,
so it can be compared fairly with things you do pay for. Companies use it to make decisions before
the bill exists: "if we roll this out to the whole support team, will it cost $50 a month or
$5,000?" Showing $0 would make the AI look better than it is, and the comparison with staff time
would be meaningless.

Cartly uses each provider's public list price per million tokens, read from their pricing pages on
December 5, 2026. Prices change, so every price has the date it takes effect, and each request is
costed at the price that was valid on the day it was made. One price is already known to change:
Google's Gemini price doubles on January 1, 2027. That new price is in the table now, so requests
from that day on cost more, while everything before it keeps the price it had. A price change
never rewrites the past. The local model is priced at $0, since running it costs nothing extra. Discounts some providers give for repeated
text are ignored, so the estimate is slightly high rather than slightly low.

At these prices a whole day's AI work for a small store costs a few cents, while the staff time
saved is worth tens of dollars. That gap is the point of the Value card.

## Sample history

A freshly reset demo has no past, so charts would be empty. The reset adds two weeks of **sample
history**: one invented summary row per day (how many emails, replies, drafts, actions and so on),
generated the same way every time. No invented emails or customers are created.

Sample days are always marked: their bars are lighter, their dots hollow, and a note says
"Includes sample history before Dec 5". Real activity from the reset day onwards comes from what
actually happens in the app, and is never mixed with the sample rows: days before the reset come
only from the sample history, and the reset day and later come only from real activity.

## Returns arriving

When a return label is approved, the customer posts the item back. The **Returns arriving** list
shows those items. When one arrives, staff press **Mark received** and say whether it's unopened
or opened. Cartly then suggests a refund, as an Approve / Dismiss card, just like the AI's
suggestions in Phase 3. The difference is that this one comes from code, not the AI.

The refund amount comes from the **returns policy**, the same text the AI quotes to customers:

- unopened, within 30 days: the full item price, with no deductions;
- opened but resalable, within 30 days: the item price minus a 15% restocking fee and $5.95 return
  shipping.

Cartly reads those numbers from the policy itself rather than keeping its own copy, so what
customers are told and what they're refunded can't drift apart. If the policy changes, refunds
change with it.

Before the card appears, code checks that a return label really was sent for that order and item,
that the item is marked received, and that it hasn't already been refunded. Approving checks
again and refunds once only, to the payment the customer originally used. Dismissing leaves the
item received with no refund. Approved return refunds count in "Actions approved".
