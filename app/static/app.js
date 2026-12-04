"use strict";

// Cartly Support inbox. Plain DOM, no framework. All text goes in via textContent.

const state = {
  folder: "waiting",
  emails: [],
  selectedId: null,
  selected: null,
  drafts: {},   // email id -> { text, basedOn, actions, status: "idle" | "loading" | "ready", busy, error }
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

function renderList() {
  listEl.textContent = "";
  if (!state.emails.length) {
    const msg = state.folder === "waiting" ? "Nothing waiting. Nice work!" : "No answered emails yet.";
    listEl.append(el("li", "list-empty", msg));
    return;
  }
  for (const e of state.emails) {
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
    btn.append(top, el("div", "item-subject", e.subject), el("div", "item-preview", e.preview));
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

function renderReader() {
  const e = state.selected;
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

  wrap.append(el("h1", "subject", e.subject), from, el("div", "body", e.body));
  wrap.append(e.status === "done" ? sentSection(e) : replySection(e));

  const layout = el("div", "reading");
  layout.append(back, wrap, customerCard(e));
  readerEl.append(layout);
  readerEl.scrollTop = 0;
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
      if (o.address) li.append(el("div", "order-facts", `Delivering to ${o.address}`));
      for (const n of o.notes || []) li.append(el("div", "order-note", n));
      list.append(li);
    }
    card.append(list);
  }
  return card;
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
    if (d.busy) { regen.disabled = true; send.disabled = true; box.disabled = true; }
    const footer = el("div", "draft-footer");
    footer.append(el("p", "based-on", d.status === "loading" ? "" : basedOnText(d.basedOn)), actions);
    section.append(box, footer);
    if (d.status !== "loading" && d.actions && d.actions.length) section.append(suggestionCards(e.id, d));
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

async function sendReply(id, sendBtn, regenBtn) {
  const d = state.drafts[id];
  const text = (d && d.text || "").trim();
  if (!text) { d.error = "Write a reply before sending."; renderReader(); return; }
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

(async function start() {
  try {
    await loadList();
  } catch (err) {
    showListError(err);
  }
  renderEmpty();
})();
