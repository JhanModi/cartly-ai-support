"use strict";

// Cartly Support inbox. Plain DOM, no framework. All text goes in via textContent.

const state = {
  folder: "waiting",
  emails: [],
  selectedId: null,
  selected: null,
  drafts: {},   // email id -> { text, basedOn, actions, status: "idle" | "loading" | "ready", busy, error }
  summary: null,
  openConversations: new Set(),   // expanded "Previous conversations" rows
  filter: "all",                  // inbox chip: all | urgent | Billing | Shipping | Returns
};

const FILTERS = [
  { key: "all", label: "All" },
  { key: "urgent", label: "Urgent" },
  { key: "Billing", label: "Billing" },
  { key: "Shipping", label: "Shipping" },
  { key: "Returns", label: "Returns" },
];
const EMPTY_FILTER = {
  urgent: "Nothing urgent here.",
  Billing: "No billing emails here.",
  Shipping: "No shipping emails here.",
  Returns: "No returns emails here.",
};

const $ = (id) => document.getElementById(id);
const listEl = $("list");
const readerEl = $("reader");

// ---------------------------------------------------------------- helpers

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

async function api(path, options = {}) {
  let resp;
  try {
    resp = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch {
    throw new Error("Can't reach Cartly Support right now. Please check that it's running and try again.");
  }
  let data = {};
  try { data = await resp.json(); } catch { /* keep {} */ }
  if (!resp.ok) throw new Error(data.message || "Something went wrong. Please try again.");
  return data;
}

function sameDay(a, b) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

function shortTime(iso) {
  const d = new Date(iso);
  const now = new Date();
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (sameDay(d, now)) return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (sameDay(d, yesterday)) return "Yesterday";
  return d.toLocaleDateString([], { month: "short", day: "numeric" });
}

function longTime(iso) {
  const d = new Date(iso);
  return d.toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

function initials(name) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((p) => p[0].toUpperCase()).join("");
}

function joinWords(items) {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

function firstName(name) {
  return name.split(/\s+/)[0] || name;
}

let toastTimer;
function toast(text) {
  const t = $("toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 2800);
}

// ---------------------------------------------------------------- summary + list

function renderSummary(summary) {
  state.summary = summary;
  const s = $("summary");
  s.textContent = "";
  const w = el("strong", null, String(summary.waiting));
  const d = el("strong", null, String(summary.done));
  s.append(w, " waiting · ", d, " done");
  $("count-waiting").textContent = summary.waiting;
  $("count-done").textContent = summary.done;
}

async function loadList() {
  const data = await api(`/api/emails?status=${state.folder}`);
  state.emails = data.emails;
  renderSummary(data.summary);
  renderList();
}

function matchesFilter(e, key) {
  if (key === "all") return true;
  if (key === "urgent") return e.urgent;
  return e.team === key;
}

function renderChips() {
  const bar = $("chips");
  bar.textContent = "";
  for (const f of FILTERS) {
    const n = state.emails.filter((e) => matchesFilter(e, f.key)).length;
    const chip = el("button", `chip chip-${f.key.toLowerCase()}`);
    chip.type = "button";
    chip.setAttribute("aria-pressed", String(state.filter === f.key));
    if (state.filter === f.key) chip.classList.add("is-active");
    if (!n && f.key !== "all") chip.classList.add("is-zero");
    chip.append(el("span", null, f.label), el("span", "chip-count", String(n)));
    chip.addEventListener("click", () => { state.filter = f.key; renderList(); });
    bar.append(chip);
  }
}

function itemTags(e) {
  if (!e.team && !e.urgent) return null;
  const row = el("div", "item-tags");
  if (e.urgent) {
    const flag = el("span", "flag-urgent", "Urgent");
    row.append(flag);
    if (e.urgent_reason) {
      const reason = el("span", "urgent-reason", e.urgent_reason);
      reason.title = e.urgent_reason;
      row.append(reason);
    }
  }
  if (e.team) row.append(el("span", `team team-${e.team.toLowerCase()}`, e.team));
  return row;
}

function renderList() {
  listEl.textContent = "";
  renderChips();
  if (!state.emails.length) {
    const msg = state.folder === "waiting" ? "Nothing waiting. Nice work!" : "No answered emails yet.";
    listEl.append(el("li", "list-empty", msg));
    return;
  }
  const shown = state.emails.filter((e) => matchesFilter(e, state.filter));
  if (!shown.length) {
    const li = el("li", "list-empty", EMPTY_FILTER[state.filter] || "Nothing here.");
    const all = el("button", "link-button", "Show all");
    all.type = "button";
    all.addEventListener("click", () => { state.filter = "all"; renderList(); });
    li.append(el("br"), all);
    listEl.append(li);
    return;
  }
  for (const e of shown) {
    const li = el("li");
    const btn = el("button", "item");
    btn.type = "button";
    if (!e.is_read) btn.classList.add("is-unread");
    if (e.id === state.selectedId) btn.classList.add("is-selected");
    if (!e.is_read) {
      const dot = el("span", "dot");
      dot.setAttribute("aria-label", "Unread");
      btn.append(dot);
    }
    const top = el("div", "item-top");
    top.append(el("span", "item-name", e.sender_name),
               el("span", "item-time", shortTime(state.folder === "done" && e.replied_at ? e.replied_at : e.received_at)));
    btn.append(top, el("div", "item-subject", e.subject));
    const tags = itemTags(e);
    if (tags) btn.append(tags);
    btn.append(el("div", e.summary ? "item-preview is-summary" : "item-preview", e.summary || e.preview));
    btn.addEventListener("click", () => openEmail(e.id));
    li.append(btn);
    listEl.append(li);
  }
}

// ---------------------------------------------------------------- reader

function renderEmpty() {
  readerEl.textContent = "";
  const box = el("div", "empty");
  const waiting = state.folder === "waiting";
  box.append(el("div", "empty-icon", waiting ? "✉" : "✓"),
             el("p", "empty-title", state.emails.length ? "Pick an email to read" : (waiting ? "All caught up" : "Nothing here yet")),
             el("p", null, state.emails.length ? "It will open here." : (waiting ? "New customer emails will show up here." : "Answered emails will show up here.")));
  readerEl.append(box);
}

async function openEmail(id) {
  state.selectedId = id;
  document.body.classList.add("is-reading");
  renderList();
  let email;
  try {
    email = await api(`/api/emails/${id}`);
  } catch (err) {
    readerEl.textContent = "";
    const box = el("div", "empty");
    box.append(el("p", "empty-title", "Couldn't open this email"), el("p", null, err.message));
    readerEl.append(box);
    return;
  }
  if (state.selectedId !== id) return;  // the user already clicked something else
  state.selected = email;
  const known = state.drafts[id];
  if (email.draft && (!known || known.status === "idle")) {
    state.drafts[id] = { status: "ready", text: email.draft.draft, basedOn: email.draft.based_on,
                         actions: email.draft.actions || [], error: "" };
  }
  const item = state.emails.find((e) => e.id === id);
  if (item && !item.is_read) { item.is_read = true; renderList(); }
  renderReader();
}

function renderReader(keepScroll = false) {
  const e = state.selected;
  const scroll = readerEl.scrollTop;
  readerEl.textContent = "";
  if (!e) { renderEmpty(); return; }

  const wrap = el("article", "message");
  const back = el("button", "back", "← Inbox");
  back.type = "button";
  back.addEventListener("click", () => document.body.classList.remove("is-reading"));

  const from = el("div", "from");
  const who = el("div", "from-text");
  who.append(el("div", "from-name", e.sender_name), el("div", "from-email", e.sender_email));
  from.append(el("div", "avatar", initials(e.sender_name)), who, el("div", "from-time", longTime(e.received_at)));

  wrap.append(el("h1", "subject", e.subject));
  if (e.repeat_issue) {
    const badge = el("p", "repeat-issue");
    badge.append(el("span", "repeat-icon", "↻"), el("span", null, e.repeat_issue));
    wrap.append(badge);
  }
  wrap.append(from, el("div", "body", e.body));
  wrap.append(e.status === "done" ? sentSection(e) : replySection(e));

  const layout = el("div", "reading");
  layout.append(back, wrap, customerCard(e));
  readerEl.append(layout);
  readerEl.scrollTop = keepScroll ? scroll : 0;
}

function customerCard(e) {
  const c = e.customer || { known: false, orders: [] };
  const card = el("aside", "customer");
  card.setAttribute("aria-label", "Customer");
  card.append(el("p", "card-label", "Customer"));
  const head = el("div", "customer-head");
  const who = el("div");
  who.append(el("div", "customer-name", c.known ? c.name : e.sender_name),
             el("div", "customer-meta", c.known ? `Customer since ${c.customer_since}` : "No Cartly account for this email"));
  head.append(el("div", "avatar small", initials(c.known ? c.name : e.sender_name)), who);
  card.append(head);

  if (c.known) {
    card.append(el("p", "card-label", c.orders.length === 1 ? "Order" : "Orders"));
    if (!c.orders.length) card.append(el("p", "customer-meta", "No orders yet"));
    const list = el("ul", "orders");
    for (const o of c.orders) {
      const li = el("li", "order");
      const status = el("span", `status status-${o.status_key}`, o.status);
      li.append(el("div", "order-number", `Order ${o.number}`), el("div", "order-items", o.items));
      const line = el("div", "order-status");
      line.append(status, el("span", "order-date", o.status_key === "cancelled" ? "" : o.date));
      li.append(line);
      const facts = [];
      if (o.shipping) facts.push(o.shipping);
      for (const p of o.payments || []) facts.push(`${p.amount} ${p.status.toLowerCase()}`);
      if (facts.length) li.append(el("div", "order-facts", facts.join(" · ")));
      if (o.charged_twice) li.append(el("div", "order-alert", o.charged_twice));
      if (o.address) li.append(el("div", "order-facts", `Delivering to ${o.address}`));
      for (const n of o.notes || []) li.append(el("div", "order-note", n));
      list.append(li);
    }
    card.append(list);
    if (c.memory) card.append(...memorySections(e, c.memory));
  }
  return card;
}

function memorySections(e, mem) {
  const known = el("div", "memory-block");
  known.append(el("p", "card-label", "What we know"));
  if (!mem.notes.length) {
    known.append(el("p", "customer-meta", "Nothing yet"));
  } else {
    const list = el("ul", "notes");
    for (const n of mem.notes) {
      const li = el("li", n.kind === "fact" ? "note" : "note is-claim");
      const text = el("div", "note-body");
      text.append(el("div", "note-text", n.text), el("div", "note-source", n.source));
      const x = el("button", "note-delete", "×");
      x.type = "button";
      x.title = "Remove this note";
      x.setAttribute("aria-label", "Remove this note");
      x.addEventListener("click", () => deleteNote(e.id, n.id, x));
      li.append(text, x);
      list.append(li);
    }
    known.append(list);
  }
  const past = el("div", "memory-block");
  past.append(el("p", "card-label", "Previous conversations"));
  if (!mem.conversations.length) {
    past.append(el("p", "customer-meta", "None yet"));
  } else {
    const list = el("ul", "convos");
    for (const c of mem.conversations) {
      const li = el("li", "convo");
      const open = state.openConversations.has(c.id);
      const head = el("button", "convo-head");
      head.type = "button";
      head.setAttribute("aria-expanded", String(open));
      const top = el("div", "convo-top");
      top.append(el("span", "convo-subject", c.subject), el("span", "convo-date", c.date));
      head.append(top, el("div", "convo-outcome", c.outcome));
      head.addEventListener("click", () => {
        if (state.openConversations.has(c.id)) state.openConversations.delete(c.id);
        else state.openConversations.add(c.id);
        renderReader(true);
      });
      li.append(head);
      if (open) {
        const more = el("div", "convo-more");
        more.append(el("div", "convo-label", "They wrote"), el("div", "convo-text", c.wrote),
                    el("div", "convo-label", "We replied"), el("div", "convo-text", c.replied));
        li.append(more);
      }
      list.append(li);
    }
    past.append(list);
  }
  return [known, past];
}

async function deleteNote(emailId, noteId, button) {
  button.disabled = true;
  try {
    const data = await api(`/api/emails/${emailId}/notes/${noteId}`, { method: "DELETE" });
    if (state.selected && state.selected.id === emailId && state.selected.customer) {
      state.selected.customer.memory = data.memory;
    }
    toast("Note removed");
  } catch (err) {
    toast(err.message);
  }
  if (state.selectedId === emailId) renderReader(true);
}

function basedOnText(sources) {
  return sources && sources.length ? `Based on ${joinWords(sources)}.` : "Based on the email only.";
}

function sentSection(e) {
  const section = el("section", "reply");
  section.append(el("p", "reply-label", "Your reply"));
  const card = el("div", "sent-card");
  card.append(el("div", "sent-meta", `Sent ${longTime(e.replied_at)}`), el("div", "sent-body", e.reply_body));
  section.append(card);
  if (e.actions_taken && e.actions_taken.length) {
    section.append(el("p", "reply-label taken-label", "Actions taken"));
    const list = el("ul", "suggestions");
    for (const a of e.actions_taken) list.append(el("li", "suggestion is-done", `✓ ${a}`));
    section.append(list);
  }
  return section;
}

function replySection(e) {
  const section = el("section", "reply");
  const d = state.drafts[e.id] || { status: "idle", text: "", error: "" };
  section.append(el("p", "reply-label", "Reply"));

  if (d.status === "idle" || (d.status === "loading" && !d.text)) {
    if (d.status === "loading") {
      const busy = el("div", "drafting");
      busy.append(el("span", "spinner"), `Drafting a reply to ${firstName(e.sender_name)}…`);
      section.append(busy);
    } else {
      const actions = el("div", "actions start");
      const draftBtn = el("button", "btn btn-primary", "Draft reply");
      draftBtn.type = "button";
      draftBtn.addEventListener("click", () => makeDraft(e.id));
      actions.append(draftBtn);
      section.append(actions);
    }
  } else {
    const box = el("textarea", "draft-box");
    box.value = d.text;
    box.setAttribute("aria-label", "Reply draft");
    box.addEventListener("input", () => { d.text = box.value; });
    const actions = el("div", "actions");
    const regen = el("button", "btn btn-ghost", d.status === "loading" ? "Regenerating…" : "Regenerate");
    regen.type = "button";
    const send = el("button", "btn btn-primary", "Send");
    send.type = "button";
    if (d.status === "loading") { regen.disabled = true; send.disabled = true; box.disabled = true; }
    regen.addEventListener("click", () => makeDraft(e.id));
    send.addEventListener("click", () => sendReply(e.id, send, regen));
    actions.append(regen, send);
    if (d.busy || d.confirmSend) { regen.disabled = true; send.disabled = true; }
    if (d.busy) box.disabled = true;
    const footer = el("div", "draft-footer");
    footer.append(el("p", "based-on", d.status === "loading" ? "" : basedOnText(d.basedOn)), actions);
    section.append(box);
    if (d.status !== "loading" && d.actions && d.actions.length) section.append(suggestionCards(e.id, d));
    if (d.confirmSend) section.append(sendAnywayBar(e.id, d));
    section.append(footer);
  }
  if (d.error) section.append(el("div", "notice", d.error));
  return section;
}

function suggestionCards(id, d) {
  const wrap = el("div", "suggestions-wrap");
  wrap.append(el("p", "reply-label", "Suggested actions"));
  const list = el("ul", "suggestions");
  for (const a of d.actions) {
    const li = el("li", "suggestion");
    if (a.status === "approved") {
      li.classList.add("is-done");
      li.textContent = `✓ ${a.done}`;
    } else if (a.status === "unavailable") {
      li.classList.add("is-unavailable");
      li.append(el("span", "suggestion-text", a.text), el("span", "suggestion-note", "This can't be done anymore."));
    } else {
      li.append(el("span", "suggestion-text", a.text));
      const buttons = el("div", "suggestion-actions");
      const mine = d.busy === a.id;
      const dismiss = el("button", "btn btn-ghost btn-small", mine && d.busyDecision === "dismiss" ? "Dismissing…" : "Dismiss");
      const approve = el("button", "btn btn-primary btn-small", mine && d.busyDecision === "approve" ? "Approving…" : "Approve");
      dismiss.type = "button"; approve.type = "button";
      if (d.busy) { dismiss.disabled = true; approve.disabled = true; }
      dismiss.addEventListener("click", () => decideAction(id, a.id, "dismiss"));
      approve.addEventListener("click", () => decideAction(id, a.id, "approve"));
      buttons.append(dismiss, approve);
      li.append(buttons);
    }
    list.append(li);
  }
  wrap.append(list);
  return wrap;
}

function undecided(d) {
  return (d.actions || []).filter((a) => a.status === "pending").length;
}

function sendAnywayBar(id, d) {
  const n = undecided(d);
  const bar = el("div", "confirm-bar");
  bar.setAttribute("role", "alert");
  bar.append(el("span", "confirm-text", n === 1
    ? "1 suggested action hasn't been decided. Send anyway?"
    : `${n} suggested actions haven't been decided. Send anyway?`));
  const buttons = el("div", "suggestion-actions");
  const back = el("button", "btn btn-ghost btn-small", "Go back");
  const go = el("button", "btn btn-primary btn-small", "Send anyway");
  back.type = "button"; go.type = "button";
  back.addEventListener("click", () => { d.confirmSend = false; renderReader(); });
  go.addEventListener("click", () => { d.confirmSend = false; sendReply(id, go, back, true); });
  buttons.append(back, go);
  bar.append(buttons);
  return bar;
}

// ---------------------------------------------------------------- actions

async function decideAction(id, actionId, decision) {
  const d = state.drafts[id];
  if (!d || d.busy) return;
  d.busy = actionId; d.busyDecision = decision; d.error = "";
  if (state.selectedId === id) renderReader();
  try {
    const data = await api(`/api/emails/${id}/actions/${actionId}`, {
      method: "POST", body: JSON.stringify({ decision, draft: d.text }),
    });
    d.text = data.draft;
    d.basedOn = data.based_on || [];
    d.actions = data.actions || [];
    if (state.selected && state.selected.id === id && data.customer) state.selected.customer = data.customer;
    if (decision === "approve") {
      const done = d.actions.find((a) => a.id === actionId);
      if (done && done.status === "approved") toast("Done. The reply now says so.");
    }
  } catch (err) {
    d.error = err.message;
  }
  d.busy = null; d.busyDecision = null;
  if (state.selectedId === id) renderReader();
}

async function makeDraft(id) {
  const d = state.drafts[id] || (state.drafts[id] = { status: "idle", text: "", error: "" });
  if (d.status === "loading") return;
  d.status = "loading";
  d.error = "";
  if (state.selectedId === id) renderReader();
  try {
    const data = await api(`/api/emails/${id}/draft`, { method: "POST" });
    d.text = data.draft;
    d.basedOn = data.based_on || [];
    d.actions = data.actions || [];
    d.status = "ready";
  } catch (err) {
    d.error = err.message;
    d.status = d.text ? "ready" : "idle";  // keep an earlier draft if there was one
  }
  if (state.selectedId === id) renderReader();
}

async function sendReply(id, sendBtn, regenBtn, anyway = false) {
  const d = state.drafts[id];
  const text = (d && d.text || "").trim();
  if (!text) { d.error = "Write a reply before sending."; renderReader(); return; }
  if (!anyway && undecided(d) > 0) { d.confirmSend = true; d.error = ""; renderReader(); return; }
  sendBtn.disabled = true; regenBtn.disabled = true;
  sendBtn.textContent = "Sending…";
  try {
    const data = await api(`/api/emails/${id}/send`, { method: "POST", body: JSON.stringify({ body: text }) });
    delete state.drafts[id];
    toast(`Reply sent to ${firstName(data.email.sender_name)}`);
    const index = state.emails.findIndex((e) => e.id === id);
    await loadList();
    const next = state.emails[Math.min(index, state.emails.length - 1)];
    if (next) {
      openEmail(next.id);
    } else {
      state.selectedId = null; state.selected = null;
      document.body.classList.remove("is-reading");
      renderList(); renderEmpty();
    }
  } catch (err) {
    d.error = err.message;
    renderReader();
  }
}

async function switchFolder(folder) {
  if (folder === state.folder) return;
  state.folder = folder;
  state.selectedId = null;
  state.selected = null;
  document.body.classList.remove("is-reading");
  for (const t of document.querySelectorAll(".tab")) {
    const active = t.dataset.folder === folder;
    t.classList.toggle("is-active", active);
    t.setAttribute("aria-selected", String(active));
  }
  try {
    await loadList();
  } catch (err) {
    showListError(err);
  }
  renderEmpty();
}

function showListError(err) {
  listEl.textContent = "";
  listEl.append(el("li", "list-empty", err.message));
}

// ---------------------------------------------------------------- start

for (const t of document.querySelectorAll(".tab")) {
  t.addEventListener("click", () => switchFolder(t.dataset.folder));
}

async function checkForNewEmails() {
  if (document.hidden || !state.summary) return;
  let summary;
  try { summary = await api("/api/summary"); } catch { return; }
  if (summary.waiting === state.summary.waiting && summary.done === state.summary.done
      && summary.sorted === state.summary.sorted) return;
  const before = state.summary.waiting;
  try { await loadList(); } catch { return; }
  if (summary.waiting > before && state.folder === "waiting") toast("New email");
}

(async function start() {
  try {
    await loadList();
  } catch (err) {
    showListError(err);
  }
  renderEmpty();
  setInterval(checkForNewEmails, 5000);
})();
