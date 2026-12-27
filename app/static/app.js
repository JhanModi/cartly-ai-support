"use strict";

// Cartly Support inbox. Plain DOM, no framework. All text goes in via textContent.

const state = {
  folder: "waiting",
  emails: [],
  selectedId: null,
  selected: null,
  drafts: {},   // email id -> { text, basedOn, actions, warnings, status: "idle" | "loading" | "ready", busy, error }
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
                         actions: email.draft.actions || [], warnings: email.draft.warnings || [], error: "" };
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
    if (d.status !== "loading" && d.warnings && d.warnings.length) section.append(draftWarnings(d.warnings));
    if (d.status !== "loading" && d.actions && d.actions.length) section.append(suggestionCards(e.id, d));
    if (d.confirmSend) section.append(sendAnywayBar(e.id, d));
    section.append(footer);
  }
  if (d.error) section.append(el("div", "notice", d.error));
  return section;
}

function draftWarnings(warnings) {
  const box = el("div", "draft-warnings");
  box.setAttribute("role", "status");
  const list = el("ul");
  for (const w of warnings) list.append(el("li", null, w));
  box.append(el("p", null, "Check this reply before sending"), list);
  return box;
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
    d.warnings = data.warnings || [];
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
    d.warnings = data.warnings || [];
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

// ---------------------------------------------------------------- overview (Phase 6)

const ov = { data: null, period: "week", editing: false, receiving: null, busy: false, error: null };
const overviewEl = $("overview");
const SVG_NS = "http://www.w3.org/2000/svg";
const TEAMS = ["Billing", "Shipping", "Returns", "General"];

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
}

function money(v) {
  if (!v) return "$0";
  if (v < 0.01) return "less than $0.01";
  if (v >= 100) return `$${Math.round(v).toLocaleString()}`;
  return `$${v.toFixed(2)}`;
}

function cents(v) {
  return `$${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function duration(minutes) {
  if (minutes === null || minutes === undefined) return "–";
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

function plural(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

function niceMax(v) {
  if (v <= 0) return 1;
  const step = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * step >= v) return m * step;
  return 10 * step;
}

// A column with a 4px rounded top and a square base.
function columnPath(x, y, w, h) {
  if (h <= 0) return "";
  const r = Math.min(4, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

// ---- tooltip shared by the charts
const tip = el("div", "chart-tip");
tip.hidden = true;
document.body.append(tip);
function showTip(evt, lines) {
  tip.textContent = "";
  lines.forEach((t, i) => tip.append(el("div", i ? "chart-tip-row" : "chart-tip-title", t)));
  tip.hidden = false;
  const pad = 14;
  const r = tip.getBoundingClientRect();
  let x = evt.clientX + pad;
  if (x + r.width > window.innerWidth - 8) x = evt.clientX - r.width - pad;
  tip.style.left = `${x}px`;
  tip.style.top = `${Math.max(8, evt.clientY - r.height - pad)}px`;
}
function hideTip() { tip.hidden = true; }

/**
 * Daily column chart. opts: bar (key), line (key or null), height, format(v) for the axis,
 * tip(day) -> lines, label (screen-reader summary).
 */
function dayChart(days, opts) {
  const W = opts.width || 640, H = opts.height, L = 40, R = 8, T = 10, B = 26;
  const plotW = W - L - R, plotH = H - T - B;
  const vals = days.flatMap((d) => [d[opts.bar], opts.line ? d[opts.line] : 0]);
  const max = niceMax(Math.max(...vals));
  const y = (v) => T + plotH - (v / max) * plotH;
  const band = plotW / days.length;
  const colW = Math.min(24, band * 0.56);
  const s = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart", role: "img", "aria-label": opts.label });

  for (const t of [0, max / 2, max]) {
    s.append(svgEl("line", { x1: L, x2: W - R, y1: y(t), y2: y(t), class: "chart-grid" }));
    const lab = svgEl("text", { x: L - 8, y: y(t) + 4, class: "chart-axis", "text-anchor": "end" });
    lab.textContent = opts.format(t);
    s.append(lab);
  }
  days.forEach((d, i) => {
    const cx = L + band * i + band / 2;
    const v = d[opts.bar];
    const path = columnPath(cx - colW / 2, y(v), colW, (v / max) * plotH);
    if (path) s.append(svgEl("path", { d: path, class: `chart-col${d.sample ? " is-sample" : ""}` }));
    const every = band < 40 ? 3 : 2;
    if ((days.length - 1 - i) % every === 0) {
      const lab = svgEl("text", { x: cx, y: H - 8, class: "chart-axis", "text-anchor": "middle" });
      lab.textContent = i === days.length - 1 ? "Today" : d.label;
      s.append(lab);
    }
  });
  if (opts.line) {
    const pts = days.map((d, i) => [L + band * i + band / 2, y(d[opts.line])]);
    s.append(svgEl("polyline", { points: pts.map((p) => p.join(",")).join(" "), class: "chart-line" }));
    pts.forEach(([px, py], i) => s.append(svgEl("circle", {
      cx: px, cy: py, r: 4, class: `chart-dot${days[i].sample ? " is-sample" : ""}` })));
  }
  days.forEach((d, i) => {
    const hit = svgEl("rect", { x: L + band * i, y: T, width: band, height: plotH, class: "chart-hit" });
    hit.addEventListener("mousemove", (e) => showTip(e, opts.tip(d)));
    hit.addEventListener("mouseleave", hideTip);
    s.append(hit);
  });
  return s;
}

// The drawing's width follows the space it gets, so text stays readable on small screens.
function chartWidth(wide) {
  const room = overviewEl.clientWidth - 80;
  return Math.round(Math.max(340, Math.min(wide, room || wide)));
}

let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => { if (currentView() === "overview" && ov.data && !ov.editing) renderOverview(); }, 150);
});

function dayName(d, i, n) {
  return i === n - 1 ? `Today, ${d.label}` : `${d.weekday} ${d.label}`;
}

// ---- view switching

function currentView() {
  return location.hash === "#overview" ? "overview" : "inbox";
}

function showView() {
  const view = currentView();
  document.body.classList.toggle("is-overview", view === "overview");
  for (const a of document.querySelectorAll(".view-link")) {
    const active = a.dataset.view === view;
    a.classList.toggle("is-active", active);
    if (active) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  overviewEl.hidden = view !== "overview";
  $("inbox-view").hidden = view === "overview";
  hideTip();
  if (view === "overview") loadOverview();
}

async function loadOverview() {
  try {
    ov.data = await api("/api/overview");
    ov.error = null;
  } catch (err) {
    ov.error = err.message;
  }
  renderOverview();
}

// ---- rendering

function card(title, extraClass) {
  const c = el("section", `ov-card${extraClass ? ` ${extraClass}` : ""}`);
  if (title) c.append(el("h2", "ov-card-title", title));
  return c;
}

function renderOverview() {
  overviewEl.textContent = "";
  const wrap = el("div", "ov");
  overviewEl.append(wrap);
  if (ov.error && !ov.data) {
    wrap.append(el("p", "notice", ov.error));
    return;
  }
  if (!ov.data) return;
  const data = ov.data;
  const p = data[ov.period];

  // heading + period switch
  const head = el("div", "ov-head");
  const titles = el("div");
  titles.append(el("h1", "ov-title", "Overview"));
  titles.append(el("p", "ov-sub", ov.period === "week" ? `This week, ${p.since} to today` : "Today so far"));
  const seg = el("div", "segmented");
  seg.setAttribute("role", "group");
  seg.setAttribute("aria-label", "Period");
  for (const [key, label] of [["today", "Today"], ["week", "This week"]]) {
    const b = el("button", `seg${ov.period === key ? " is-active" : ""}`, label);
    b.type = "button";
    b.setAttribute("aria-pressed", String(ov.period === key));
    b.addEventListener("click", () => { ov.period = key; renderOverview(); });
    seg.append(b);
  }
  head.append(titles, seg);
  wrap.append(head);

  // headline numbers
  const tiles = el("div", "tiles");
  const tile = (label, value, note, cls) => {
    const t = el("div", `tile${cls ? ` ${cls}` : ""}`);
    t.append(el("div", "tile-label", label), el("div", "tile-value", value));
    if (note) t.append(el("div", "tile-note", note));
    tiles.append(t);
  };
  tile("Received", String(p.received));
  tile("Answered", String(p.answered));
  tile("Average time to reply", duration(p.avg_reply_minutes));
  tile("Waiting now", String(data.waiting));
  tile("Urgent waiting now", String(data.urgent_waiting), null, data.urgent_waiting ? "is-urgent" : "");
  wrap.append(tiles);
  if (ov.period === "week" && p.includes_sample && data.sample_before) {
    wrap.append(el("p", "ov-note", `Includes sample history before ${data.sample_before}.`));
  }

  const grid = el("div", "ov-grid");
  wrap.append(grid);
  grid.append(volumeCard(data), valueCard(data, p), draftsCard(p), actionsCard(p), teamsCard(p));
  wrap.append(returnsCard(data.returns));
}

function legendItem(cls, text) {
  const i = el("span", "legend-item");
  i.append(el("span", `swatch ${cls}`), document.createTextNode(text));
  return i;
}

function volumeCard(data) {
  const c = card("Emails per day", "span-2");
  const days = data.chart;
  const legend = el("div", "legend");
  legend.append(legendItem("swatch-col", "Received"), legendItem("swatch-line", "Answered"));
  if (data.sample_before) legend.append(legendItem("swatch-sample", "Sample day"));
  c.append(legend);
  const recv = days.reduce((a, d) => a + d.received, 0);
  const ans = days.reduce((a, d) => a + d.answered, 0);
  c.append(dayChart(days, {
    bar: "received", line: "answered", width: chartWidth(1000), height: 250, format: (v) => String(Math.round(v)),
    label: `Emails per day over the last ${days.length} days: ${recv} received and ${ans} answered.`,
    tip: (d) => {
      const i = days.indexOf(d);
      return [dayName(d, i, days.length) + (d.sample ? " (sample)" : ""),
        `${d.received} received`, `${d.answered} answered`];
    },
  }));
  if (data.sample_before) {
    c.append(el("p", "ov-note", `Includes sample history before ${data.sample_before}. Lighter bars are sample days.`));
  }
  return c;
}

function valueCard(data, p) {
  const c = card("Value", "span-2");
  const v = p.value;
  const figures = el("div", "value-figures");
  const fig = (label, amount, note) => {
    const f = el("div", "value-figure");
    f.append(el("div", "tile-label", label), el("div", "value-amount", amount), el("div", "tile-note", note));
    figures.append(f);
  };
  fig("Staff time saved", money(v.staff_saved), `${plural(v.replies_used, "reply", "replies")} used`);
  fig("AI cost", money(v.ai_cost), "All AI work, at list prices");
  c.append(figures);

  const minis = el("div", "value-minis");
  const days = data.chart;
  for (const [key, title] of [["staff_saved", "Staff time saved per day"], ["ai_cost", "AI cost per day"]]) {
    const m = el("div", "value-mini");
    m.append(el("div", "mini-title", title));
    m.append(dayChart(days, {
      bar: key, line: null, width: chartWidth(460), height: 170, format: (x) => (key === "ai_cost" ? `$${x.toFixed(2)}` : `$${Math.round(x)}`),
      label: `${title} over the last ${days.length} days.`,
      tip: (d) => [dayName(d, days.indexOf(d), days.length) + (d.sample ? " (sample)" : ""), money(d[key])],
    }));
    minis.append(m);
  }
  c.append(minis);

  const s = data.settings;
  const assumptions = el("div", "assumptions");
  if (!ov.editing) {
    const text = el("p", "assumptions-text",
      `Assumes ${s.minutes_per_reply} minutes saved for each reply used (sent unchanged or lightly edited) and ` +
      `staff time at $${s.hourly_cost}/hour. AI cost is what the AI work would cost at the providers' public prices.`);
    const change = el("button", "link-button", "Change");
    change.type = "button";
    change.addEventListener("click", () => { ov.editing = true; renderOverview(); });
    text.append(" ", change);
    assumptions.append(text);
  } else {
    assumptions.append(settingsForm(s));
  }
  c.append(assumptions);
  return c;
}

function settingsForm(s) {
  const form = el("form", "settings-form");
  const field = (id, label, value, max, step) => {
    const f = el("label", "field");
    f.htmlFor = id;
    f.append(el("span", "field-label", label));
    const input = el("input", "field-input");
    Object.assign(input, { id, type: "number", min: "0", max: String(max), step, value: String(value), required: true });
    f.append(input);
    form.append(f);
    return input;
  };
  const minutes = field("set-minutes", "Minutes saved per reply used", s.minutes_per_reply, 60, "0.5");
  const hourly = field("set-hourly", "Staff cost per hour ($)", s.hourly_cost, 500, "0.5");
  const msg = el("p", "field-error");
  msg.hidden = true;
  const buttons = el("div", "actions start");
  const save = el("button", "btn btn-primary btn-small", "Save");
  save.type = "submit";
  const cancel = el("button", "btn btn-ghost btn-small", "Cancel");
  cancel.type = "button";
  cancel.addEventListener("click", () => { ov.editing = false; renderOverview(); });
  buttons.append(save, cancel);
  form.append(buttons, msg);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    save.disabled = true;
    try {
      ov.data = await api("/api/overview/settings", {
        method: "PUT",
        body: JSON.stringify({ minutes_per_reply: Number(minutes.value), hourly_cost: Number(hourly.value) }),
      });
      ov.editing = false;
      renderOverview();
      toast("Assumptions saved");
    } catch (err) {
      msg.textContent = err.message;
      msg.hidden = false;
      save.disabled = false;
    }
  });
  return form;
}

function draftsCard(p) {
  const c = card("AI drafts");
  const d = p.drafts;
  if (!d.sent_with_draft) {
    c.append(el("p", "ov-empty", ov.period === "today" ? "No replies sent from a draft yet today." : "No replies sent from a draft yet."));
  } else {
    const levels = [["unchanged", "Sent unchanged"], ["light", "Lightly edited"], ["heavy", "Heavily edited"]];
    const bar = el("div", "stack");
    bar.setAttribute("role", "img");
    bar.setAttribute("aria-label", levels.map(([k, l]) => `${l} ${d.percent[k]}%`).join(", "));
    for (const [k, label] of levels) {
      if (!d.counts[k]) continue;
      const seg = el("div", `stack-seg seg-${k}`);
      seg.style.flexGrow = String(d.counts[k]);
      seg.addEventListener("mousemove", (e) => showTip(e, [label, `${d.percent[k]}% (${plural(d.counts[k], "reply", "replies")})`]));
      seg.addEventListener("mouseleave", hideTip);
      bar.append(seg);
    }
    c.append(bar);
    const legend = el("ul", "stack-legend");
    for (const [k, label] of levels) {
      const li = el("li");
      li.append(el("span", `swatch seg-${k}`), el("span", "stack-label", label), el("strong", null, `${d.percent[k]}%`));
      legend.append(li);
    }
    c.append(legend);
    c.append(el("p", "ov-fact", d.regenerated
      ? `1 in ${d.regenerated_one_in} drafts regenerated before sending`
      : "No drafts regenerated"));
  }
  if (d.no_draft) c.append(el("p", "ov-fact", `${plural(d.no_draft, "reply", "replies")} written without a draft`));
  return c;
}

function actionsCard(p) {
  const c = card("Actions approved");
  const a = p.actions;
  const rows = [
    ["Refunds", a.refunds ? `${a.refunds} · ${cents(a.refund_total)}` : "0"],
    ["Express upgrades", String(a.express)],
    ["Replacements", String(a.replacements)],
    ["Return labels", String(a.return_labels)],
  ];
  const dl = el("dl", "facts");
  for (const [k, v] of rows) {
    const row = el("div", "fact");
    row.append(el("dt", null, k), el("dd", null, v));
    dl.append(row);
  }
  c.append(dl);
  return c;
}

function teamsCard(p) {
  const c = card("Emails by team");
  const max = Math.max(1, ...TEAMS.map((t) => p.teams[t]));
  const list = el("ul", "bars");
  for (const t of TEAMS) {
    const li = el("li", "bar-row");
    const track = el("div", "bar-track");
    const fill = el("div", "bar-fill");
    fill.style.width = `${(100 * p.teams[t]) / max}%`;
    track.append(fill);
    li.append(el("span", "bar-label", t), track, el("span", "bar-value", String(p.teams[t])));
    list.append(li);
  }
  c.append(list);
  const sorted = TEAMS.reduce((a, t) => a + p.teams[t], 0);
  if (sorted < p.received) c.append(el("p", "ov-fact", `${plural(p.received - sorted, "email", "emails")} not sorted yet`));
  return c;
}

// ---- returns arriving

function returnsCard(items) {
  const c = card("Returns arriving", "returns-card");
  c.append(el("p", "ov-sub", "Items we sent a return label for. Mark them received when they arrive to refund the customer."));
  if (!items.length) {
    c.append(el("p", "ov-empty", "No returns on the way."));
    return c;
  }
  const list = el("ul", "returns");
  for (const r of items) list.append(returnRow(r));
  c.append(list);
  return c;
}

function returnRow(r) {
  const li = el("li", `return return-${r.state}`);
  const info = el("div", "return-info");
  info.append(el("div", "return-item", r.item));
  const meta = [r.customer, `order ${r.order}`, `label sent ${r.label_sent}`];
  if (r.received) meta.push(`received ${r.received} (${r.condition})`);
  info.append(el("div", "return-meta", meta.join(" · ")));
  li.append(info);

  const side = el("div", "return-side");
  if (r.state === "on_the_way") {
    if (ov.receiving === r.id) {
      side.append(el("span", "return-ask", "Condition:"));
      for (const [cond, label] of [["unopened", "Unopened"], ["opened", "Opened"]]) {
        const b = el("button", "btn btn-ghost btn-small", label);
        b.type = "button";
        b.disabled = ov.busy;
        b.addEventListener("click", () => markReceived(r.id, cond));
        side.append(b);
      }
      const cancel = el("button", "link-button", "Cancel");
      cancel.type = "button";
      cancel.addEventListener("click", () => { ov.receiving = null; renderOverview(); });
      side.append(cancel);
    } else {
      side.append(el("span", "status", "On its way"));
      const b = el("button", "btn btn-ghost btn-small", "Mark received");
      b.type = "button";
      b.addEventListener("click", () => { ov.receiving = r.id; renderOverview(); });
      side.append(b);
    }
  } else if (r.state === "decide" && r.card) {
    const s = el("div", "suggestion return-suggestion");
    s.append(el("span", "suggestion-text", r.card.text));
    const acts = el("div", "suggestion-actions");
    const dismiss = el("button", "btn btn-ghost btn-small", "Dismiss");
    const approve = el("button", "btn btn-primary btn-small", "Approve");
    for (const b of [dismiss, approve]) { b.type = "button"; b.disabled = ov.busy; }
    dismiss.addEventListener("click", () => decideReturn(r.id, "dismiss"));
    approve.addEventListener("click", () => decideReturn(r.id, "approve"));
    acts.append(dismiss, approve);
    s.append(acts);
    li.append(s);
  } else {
    side.append(el("span", r.state === "refunded" ? "return-done" : "return-muted", r.done || ""));
  }
  if (side.childNodes.length) li.insertBefore(side, li.children[1] || null);
  return li;
}

async function returnsCall(path, body, okText) {
  ov.busy = true;
  renderOverview();
  try {
    const res = await api(path, { method: "POST", body: JSON.stringify(body) });
    ov.data.returns = res.returns;
    if (okText) toast(okText);
  } catch (err) {
    toast(err.message);
  }
  ov.busy = false;
  ov.receiving = null;
  await loadOverview();
}

function markReceived(id, condition) {
  return returnsCall(`/api/returns/${id}/received`, { condition }, null);
}

function decideReturn(id, decision) {
  return returnsCall(`/api/returns/${id}/decision`, { decision }, decision === "approve" ? "Refund made" : "Dismissed");
}

window.addEventListener("hashchange", showView);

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
  showView();
  setInterval(checkForNewEmails, 5000);
})();
