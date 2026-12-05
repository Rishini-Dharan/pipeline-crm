"use strict";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const G = window.gsap && !REDUCED ? window.gsap : null;

const STAGES = ["lead", "qualified", "proposal", "negotiation", "won", "lost"];
const EVENT_TYPES = ["deal.created", "deal.stage_changed", "contact.created", "booking.created", "booking.cancelled", "*"];
const CATEGORIES = ["sales_inquiry", "support", "billing", "spam", "other"];

function detectApiBase() {
  const stored = localStorage.getItem("pipeline_api");
  if (stored) return stored.replace(/\/$/, "");
  const { protocol, hostname, port, origin } = location;
  if (protocol.startsWith("http") && (port === "8000" || hostname.includes("onrender.com"))) return origin;
  return "http://127.0.0.1:8000";
}
let API = detectApiBase();

const state = {
  user: null, tenantId: localStorage.getItem("pipeline_tenant") || "",
  tenantName: localStorage.getItem("pipeline_tenant_name") || "",
  contacts: [], deals: [], followups: [], bookings: [],
  endpoints: [], deliveries: [], scores: [], inbox: [], memberships: [],
};

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const money = (cents) => "$" + (Number(cents || 0) / 100).toLocaleString(undefined, { maximumFractionDigits: 0 });
const fmtDT = (iso, tz) => {
  if (!iso) return "—";
  try { return new Date(iso).toLocaleString(undefined, tz ? { timeZone: tz } : undefined); }
  catch { return String(iso).replace("T", " ").slice(0, 16); }
};
const contactName = (id) => (state.contacts.find((c) => c.id === id) || {}).name || "—";
const userLabel = (id) => {
  const m = state.memberships.find((x) => x.user_id === id);
  return (m && m.user && (m.user.name || m.user.email)) || (state.user && state.user.id === id ? state.user.name : id.slice(0, 8));
};
function toneFor(status) {
  return {
    sent: "ok", delivered: "ok", booked: "ok", hot: "hot",
    pending: "info", queued: "info", sending: "warn", needs_review: "warn", warm: "warn",
    dead_letter: "bad", cancelled: "bad", cold: "info", reviewed: "ok", auto_sorted: "ok",
  }[status] || "info";
}
const chip = (label, status) => `<span class="chip ${toneFor(status)}">${esc(label)}</span>`;

/* ---------- toasts ---------- */
function toast(title, msg = "", type = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.innerHTML = `<b>${esc(title)}</b>` + (msg ? `<span>${esc(msg)}</span>` : "");
  $("#toasts").appendChild(el);
  if (G) G.fromTo(el, { x: 80, opacity: 0 }, { x: 0, opacity: 1, duration: 0.45, ease: "power3.out" });
  setTimeout(() => {
    if (G) G.to(el, { x: 80, opacity: 0, duration: 0.35, onComplete: () => el.remove() });
    else el.remove();
  }, 4200);
}

/* ---------- API client ---------- */
async function rawApi(path, { method = "GET", body = null } = {}) {
  const headers = { "Content-Type": "application/json" };
  const token = localStorage.getItem("pipeline_token");
  if (token) headers.Authorization = `Bearer ${token}`;
  if (state.tenantId) headers["X-Tenant-ID"] = state.tenantId;
  const res = await fetch(`${API}${path}`, {
    method, headers, body: body === null ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  return { status: res.status, data };
}
async function api(path, opts = {}) {
  let { status, data } = await rawApi(path, opts);
  if (status === 401 && localStorage.getItem("pipeline_refresh") && !path.startsWith("/auth/")) {
    const r = await rawApi("/auth/refresh", { method: "POST", body: { refresh_token: localStorage.getItem("pipeline_refresh") } });
    // rawApi attaches X-Tenant-ID too; harmless for /auth.
    if (r.status === 200 && r.data.access_token) {
      localStorage.setItem("pipeline_token", r.data.access_token);
      localStorage.setItem("pipeline_refresh", r.data.refresh_token);
      ({ status, data } = await rawApi(path, opts));
    }
  }
  if (status >= 400) {
    const detail = typeof data?.detail === "string" ? data.detail : JSON.stringify(data?.detail || data);
    throw new Error(detail || `Request failed (${status})`);
  }
  return data;
}

/* ---------- animation helpers ---------- */
function animateIn(container) {
  if (!G || !container) return;
  const kids = container.querySelectorAll(":scope > *, :scope .panel, :scope .kpi");
  if (kids.length) G.fromTo(kids, { y: 18, opacity: 0 }, { y: 0, opacity: 1, duration: 0.55, stagger: 0.06, ease: "power3.out", clearProps: "transform" });
}
function animateCounters(scope = document) {
  $$("[data-count]", scope).forEach((el) => {
    const target = Number(el.dataset.count || 0);
    const format = (v) => (el.dataset.money ? money(Math.round(v)) : Math.round(v).toLocaleString());
    if (!G || Number.isNaN(target)) { el.textContent = format(target); return; }
    const obj = { v: 0 };
    G.to(obj, { v: target, duration: 1.1, ease: "power2.out", onUpdate: () => (el.textContent = format(obj.v)) });
  });
}
function animateBars(scope = document) {
  $$(".bar-fill", scope).forEach((el) => {
    const w = el.dataset.w || "0%";
    if (!G) { el.style.width = w; return; }
    G.fromTo(el, { width: "0%" }, { width: w, duration: 1, ease: "power3.out", delay: 0.15 });
  });
}

/* ---------- auth ---------- */
function saveSession(data) {
  localStorage.setItem("pipeline_token", data.access_token);
  localStorage.setItem("pipeline_refresh", data.refresh_token);
  if (data.tenant) {
    state.tenantId = data.tenant.id;
    state.tenantName = data.tenant.name || "";
    localStorage.setItem("pipeline_tenant", data.tenant.id);
    localStorage.setItem("pipeline_tenant_name", state.tenantName);
  }
}
async function enterApp(user, tenantName) {
  state.user = user;
  $("#userName").textContent = user?.name || "—";
  $("#userEmail").textContent = user?.email || "";
  $("#userAvatar").textContent = (user?.name || "?").trim().charAt(0).toUpperCase();
  $("#tenantChip").textContent = `${tenantName || state.tenantName || "tenant"} · ${state.tenantId.slice(0, 8)}`;
  $("#authScreen").classList.add("hidden");
  const shell = $("#appShell");
  shell.classList.remove("hidden");
  if (G) G.fromTo(shell, { opacity: 0, scale: 0.985 }, { opacity: 1, scale: 1, duration: 0.6, ease: "power3.out" });
  try {
    const me = await api("/auth/me");
    state.memberships = me.memberships || [];
    state.user = me.user;
    $("#userName").textContent = me.user.name;
    $("#userEmail").textContent = me.user.email;
    $("#userAvatar").textContent = me.user.name.charAt(0).toUpperCase();
    fillHostSelects();
  } catch { /* memberships optional for display */ }
  await refreshAll();
  switchView("overview", false);
  pingHealth();
}
function fillHostSelects() {
  const opts = state.memberships.map((m) =>
    `<option value="${esc(m.user_id)}">${esc(userLabel(m.user_id))}</option>`).join("");
  const fallback = state.user ? `<option value="${esc(state.user.id)}">${esc(state.user.name)}</option>` : "";
  $("#bookingHost").innerHTML = opts || fallback;
  $("#availHost").innerHTML = opts || fallback;
}
function logout() {
  ["pipeline_token", "pipeline_refresh", "pipeline_tenant", "pipeline_tenant_name"].forEach((k) => localStorage.removeItem(k));
  state.tenantId = "";
  $("#appShell").classList.add("hidden");
  $("#authScreen").classList.remove("hidden");
  if (G) G.fromTo("#authScreen", { opacity: 0, y: 16 }, { opacity: 1, y: 0, duration: 0.5, ease: "power3.out" });
}

/* ---------- loaders ---------- */
async function loadAll() {
  const jobs = [
    ["contacts", "/contacts?limit=100", () => renderContacts($("#contactSearch")?.value || "")],
    ["deals", "/deals?limit=100", renderPipeline],
    ["followups", "/follow-ups?limit=100", renderFollowups],
    ["bookings", "/bookings?limit=100", renderBookings],
    ["endpoints", "/webhooks/endpoints?limit=100", renderEndpoints],
    ["deliveries", "/webhooks/deliveries?limit=100", renderDeliveries],
    ["scores", "/lead-scores?limit=100", () => { renderOverview(); renderContacts($("#contactSearch")?.value || ""); }],
    ["inbox", "/inbox/messages?limit=100", renderInbox],
  ];
  await Promise.allSettled(jobs.map(async ([key, path, render]) => {
    try {
      const page = await api(path);
      state[key] = page.items || [];
      render();
    } catch (e) { console.warn(`load ${key} failed`, e); }
  }));
  renderOverview();
  $("#dealContact").innerHTML = `<option value="">No contact</option>` +
    state.contacts.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
}
async function refreshAll() { await loadAll(); }

/* ---------- overview ---------- */
function renderOverview() {
  const open = state.deals.filter((d) => !["won", "lost"].includes(d.stage));
  const pipelineValue = open.reduce((s, d) => s + (d.value_cents || 0), 0);
  const needsReview = state.inbox.filter((m) => m.needs_review).length;
  const dead = state.deliveries.filter((d) => d.status === "dead_letter").length;
  $("#inboxBadge").textContent = needsReview;
  $("#inboxBadge").classList.toggle("hidden", needsReview === 0);
  $("#kpiGrid").innerHTML = [
    ["Contacts", state.contacts.length, "in this tenant", "rgba(56,225,255,.25)", ""],
    ["Open deals", open.length, `${state.deals.length} total`, "rgba(184,241,105,.22)", ""],
    ["Pipeline value", pipelineValue, "excluding won/lost", "rgba(255,122,89,.22)", ' data-money="1"'],
    ["Bookings", state.bookings.filter((b) => b.status === "booked").length, "upcoming & past booked", "rgba(157,123,255,.22)", ""],
  ].map(([label, val, sub, glow, extra]) =>
    `<div class="kpi glass" style="--glow:${glow}"><small>${label}</small><b data-count="${val}"${extra}>0</b><div class="sub">${sub}</div></div>`).join("");
  animateCounters($("#kpiGrid"));

  const counts = STAGES.map((s) => state.deals.filter((d) => d.stage === s).length);
  const max = Math.max(...counts, 1);
  $("#stageChart").innerHTML = STAGES.map((s, i) =>
    `<div class="bar-row"><span>${s}</span><div class="bar-track"><div class="bar-fill" data-w="${Math.round((counts[i] / max) * 100)}%"></div></div><span class="mono">${counts[i]} deals</span></div>`).join("");
  animateBars($("#stageChart"));

  const latestByContact = new Map();
  for (const s of state.scores) if (!latestByContact.has(s.contact_id)) latestByContact.set(s.contact_id, s);
  const topScores = [...latestByContact.values()].sort((a, b) => b.score - a.score).slice(0, 3);
  $("#insightsPanel").innerHTML =
    (topScores.length ? topScores.map((s) =>
      `<div class="item"><div class="item-main"><b>${esc(contactName(s.contact_id))}</b>${chip(`${s.score} · ${s.band}`, s.band)}${s.needs_review ? chip("needs review", "needs_review") : ""}</div></div>`).join("") : `<p class="muted">No scores yet — score a contact to light this up.</p>`) +
    `<div class="item"><div class="item-main"><span>Inbox awaiting human review</span>${chip(`${needsReview}`, needsReview ? "needs_review" : "ok")}</div></div>
     <div class="item"><div class="item-main"><span>Dead-letter webhook deliveries</span>${chip(`${dead}`, dead ? "dead_letter" : "ok")}</div></div>`;

  const recent = [...state.deals].slice(-6).reverse();
  $("#recentDeals").innerHTML = recent.length
    ? recent.map((d) => `<div class="item"><div class="item-main"><b>${esc(d.title)}</b><span>${chip(d.stage, d.stage)}</span></div><small>${esc(contactName(d.contact_id))} · ${money(d.value_cents)} · v${d.version}</small></div>`).join("")
    : `<p class="empty">No deals yet — add your first in the Pipeline tab.</p>`;
}

/* ---------- pipeline (kanban) ---------- */
function renderPipeline() {
  $("#kanban").innerHTML = STAGES.map((stage) => {
    const deals = state.deals.filter((d) => d.stage === stage);
    const idx = STAGES.indexOf(stage);
    const cards = deals.map((d) => `
      <article class="deal-card">
        <b>${esc(d.title)}</b>
        <div class="val">${money(d.value_cents)}</div>
        <small class="muted">${esc(contactName(d.contact_id))} · v${d.version}</small>
        <div class="move">
          <button class="icon-btn" data-action="deal-prev" data-id="${d.id}" data-version="${d.version}" ${idx === 0 ? "disabled" : ""}>← ${idx > 0 ? STAGES[idx - 1] : ""}</button>
          <button class="icon-btn" data-action="deal-next" data-id="${d.id}" data-version="${d.version}" ${idx === STAGES.length - 1 ? "disabled" : ""}>${idx < STAGES.length - 1 ? STAGES[idx + 1] : ""} →</button>
        </div>
      </article>`).join("");
    return `<div class="kcol glass"><h4>${stage} <span class="count">${deals.length}</span></h4>${cards || `<p class="empty">No deals</p>`}</div>`;
  }).join("");
}
async function moveDeal(id, version, dir) {
  const deal = state.deals.find((d) => d.id === id);
  if (!deal) return;
  const idx = STAGES.indexOf(deal.stage) + dir;
  if (idx < 0 || idx >= STAGES.length) return;
  try {
    await api(`/deals/${id}`, { method: "PATCH", body: { stage: STAGES[idx], version: Number(version) } });
    toast("Deal moved", `“${deal.title}” → ${STAGES[idx]}`);
    await loadAll();
  } catch (e) { toast("Move failed", e.message, "err"); }
}

/* ---------- contacts ---------- */
function latestScoreFor(contactId) {
  return state.scores.find((s) => s.contact_id === contactId); // scores list is newest-first
}
function renderContacts(filter = "") {
  const q = filter.trim().toLowerCase();
  const rows = state.contacts.filter((c) =>
    !q || [c.name, c.email, c.company].join(" ").toLowerCase().includes(q));
  $("#contactsList").innerHTML = rows.length ? rows.map((c) => {
    const s = latestScoreFor(c.id);
    return `<div class="item">
      <div class="item-main"><b>${esc(c.name)}</b>
        <span>${s ? chip(`${s.score} · ${s.band}`, s.band) : ""} ${s && s.needs_review ? chip("review", "needs_review") : ""}</span></div>
      <small>${esc(c.email || "")} ${c.company ? "· " + esc(c.company) : ""} ${c.phone ? "· " + esc(c.phone) : ""}</small>
      ${s && s.reasons?.length ? `<div class="reasons">${s.reasons.map((r) => `<span class="chip">${esc(r)}</span>`).join("")}</div>` : ""}
      <div class="item-actions"><button class="icon-btn" data-action="score-contact" data-id="${c.id}">Score lead</button></div>
    </div>`;
  }).join("") : `<p class="empty">No contacts yet — add your first above.</p>`;
}
async function scoreContact(id) {
  try {
    const s = await api("/lead-scores", { method: "POST", body: { contact_id: id } });
    toast(`Score ${s.score} · ${s.band}`, s.reasons.join(" · "), s.band === "hot" ? "ok" : "warn");
    await loadAll();
  } catch (e) { toast("Scoring failed", e.message, "err"); }
}

/* ---------- bookings ---------- */
function renderBookings() {
  const rows = [...state.bookings].sort((a, b) => new Date(a.start_at) - new Date(b.start_at));
  $("#bookingsList").innerHTML = rows.length ? rows.map((b) => `
    <div class="item"><div class="item-main"><b>${esc(b.title)}</b>
      <span>${chip(b.status, b.status)} ${b.reminder_job_id ? chip("reminder set", "info") : ""}</span></div>
      <small>${esc(fmtDT(b.start_at, b.timezone))} → ${esc(fmtDT(b.end_at, b.timezone))} · host ${esc(userLabel(b.host_user_id))} · ${esc(b.timezone)}</small>
      <div class="item-actions">${b.status === "booked" ? `<button class="icon-btn" data-action="cancel-booking" data-id="${b.id}">Cancel booking</button>` : ""}</div>
    </div>`).join("") : `<p class="empty">No bookings yet — book the first call above.</p>`;
}
function toLocalInput(iso) {
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
async function checkAvailability() {
  const host = $("#availHost").value;
  const date = $("#availDate").value;
  const tz = $("#bookingTz").value;
  if (!host || !date) { toast("Pick a host and date", "", "warn"); return; }
  try {
    const r = await api(`/bookings/availability?host_user_id=${encodeURIComponent(host)}&date=${encodeURIComponent(date)}&timezone=${encodeURIComponent(tz)}`);
    $("#availSlots").innerHTML = r.slots.length
      ? r.slots.map((s) => `<button type="button" class="slot" data-action="slot" data-start="${esc(s.start_at)}" data-end="${esc(s.end_at)}">${esc(fmtDT(s.start_at, tz).split(",").pop().trim().slice(0, 5))}</button>`).join("")
      : `<p class="empty">No free slots that day.</p>`;
    if (G) G.fromTo("#availSlots .slot", { y: 10, opacity: 0 }, { y: 0, opacity: 1, stagger: 0.03, duration: 0.35, ease: "power2.out" });
  } catch (e) { toast("Availability failed", e.message, "err"); }
}

/* ---------- inbox ---------- */
function renderInbox() {
  const rows = state.inbox;
  $("#inboxList").innerHTML = rows.length ? rows.map((m) => `
    <div class="item"><div class="item-main"><b>${esc(m.subject || "(no subject)")}</b>
      <span>${chip(m.final_category || m.category, m.status === "reviewed" ? "reviewed" : m.needs_review ? "needs_review" : "ok")}</span></div>
      <small>from ${esc(m.from_address || "—")} · confidence ${Math.round(m.confidence * 100)}%</small>
      <div class="conf-bar" style="margin-top:.4rem"><i data-w="${Math.round(m.confidence * 100)}%"></i></div>
      <div class="reasons">${(m.reasons || []).map((r) => `<span class="chip">${esc(r)}</span>`).join("")}</div>
      <p class="muted" style="margin-top:.4rem">${esc(m.body)}</p>
      ${m.status !== "reviewed" ? `<div class="item-actions" style="margin-top:.5rem">
        <select class="review-cat" style="width:auto"><option value="">Confirm as ${esc(m.category)}</option>${CATEGORIES.map((c) => `<option>${c}</option>`).join("")}</select>
        <button class="icon-btn" data-action="review-inbox" data-id="${m.id}">Review</button></div>` : `<small>Reviewed by ${esc(userLabel(m.reviewed_by))}</small>`}
    </div>`).join("") : `<p class="empty">Inbox is empty — simulate a message above.</p>`;
  animateBars($("#inboxList"));
}

/* ---------- follow-ups ---------- */
function renderFollowups() {
  $("#followupsList").innerHTML = state.followups.length ? state.followups.map((j) => `
    <div class="item"><div class="item-main"><b>${esc(j.template_key)}</b><span>${chip(j.status, j.status)}</span></div>
      <small>to ${esc(j.recipient)} · attempts ${j.attempts}/${j.max_attempts} · next ${esc(fmtDT(j.next_attempt_at))}${j.last_error ? " · " + esc(j.last_error) : ""}</small>
      ${j.status === "needs_review" ? `<div class="item-actions"><button class="icon-btn" data-action="resolve-job" data-id="${j.id}" data-outcome="sent">Mark sent</button><button class="icon-btn" data-action="resolve-job" data-id="${j.id}" data-outcome="unsent">Mark unsent & resend</button></div>` : ""}
    </div>`).join("") : `<p class="empty">No follow-up jobs yet — score a hot lead or triage a sales message.</p>`;
}

/* ---------- webhooks ---------- */
function renderEndpoints() {
  $("#endpointsList").innerHTML = state.endpoints.length ? state.endpoints.map((e) => `
    <div class="item"><div class="item-main"><b class="mono" style="font-size:.85rem">${esc(e.url)}</b>
      <span>${e.is_active ? chip("active", "ok") : chip("inactive", "bad")}</span></div>
      <small>secret ${esc(e.secret_hint || "••••")} · events: ${esc((e.events || []).join(", "))}</small>
      <div class="item-actions">
        <button class="icon-btn" data-action="toggle-endpoint" data-id="${e.id}">${e.is_active ? "Deactivate" : "Activate"}</button>
        <button class="icon-btn" data-action="delete-endpoint" data-id="${e.id}">Delete</button>
      </div></div>`).join("") : `<p class="empty">No webhook endpoints — create one above.</p>`;
}
function renderDeliveries() {
  $("#deliveriesList").innerHTML = state.deliveries.length ? state.deliveries.map((d) => {
    const ep = state.endpoints.find((e) => e.id === d.endpoint_id);
    return `<div class="item"><div class="item-main"><b>${esc(d.event_type)}</b><span>${chip(d.status, d.status)}</span></div>
      <small>to ${esc(ep ? ep.url : d.endpoint_id)} · attempts ${d.attempts}/${d.max_attempts} · HTTP ${d.response_code ?? "—"}${d.last_error ? " · " + esc(d.last_error) : ""}</small>
      ${["dead_letter", "needs_review"].includes(d.status) ? `<div class="item-actions"><button class="icon-btn" data-action="replay-delivery" data-id="${d.id}">Replay delivery</button></div>` : ""}
    </div>`;
  }).join("") : `<p class="empty">No deliveries yet — create a deal with an endpoint subscribed.</p>`;
}

/* ---------- actions ---------- */
async function act(fn, okMsg) {
  try { await fn(); if (okMsg) toast(okMsg); }
  catch (e) { toast("Something failed", e.message, "err"); }
}
document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-action]");
  if (el) {
    const { action, id, version, outcome } = el.dataset;
    if (action === "deal-prev") moveDeal(id, version, -1);
    if (action === "deal-next") moveDeal(id, version, +1);
    if (action === "score-contact") scoreContact(id);
    if (action === "cancel-booking") act(async () => { await api(`/bookings/${id}/cancel`, { method: "POST", body: {} }); toast("Booking cancelled"); await loadAll(); });
    if (action === "resolve-job") act(async () => { await api(`/follow-ups/${id}/resolve`, { method: "POST", body: { outcome } }); toast("Job resolved", outcome); await loadAll(); });
    if (action === "replay-delivery") act(async () => { await api(`/webhooks/deliveries/${id}/replay`, { method: "POST", body: {} }); toast("Delivery re-queued"); await loadAll(); });
    if (action === "toggle-endpoint") act(async () => {
      const ep = state.endpoints.find((x) => x.id === id);
      await api(`/webhooks/endpoints/${id}`, { method: "PATCH", body: { is_active: !ep.is_active } });
      toast(ep.is_active ? "Endpoint deactivated" : "Endpoint activated"); await loadAll();
    });
    if (action === "delete-endpoint") act(async () => { await api(`/webhooks/endpoints/${id}`, { method: "DELETE" }); toast("Endpoint deleted"); await loadAll(); });
    if (action === "review-inbox") act(async () => {
      const sel = el.closest(".item").querySelector(".review-cat");
      await api(`/inbox/messages/${id}/review`, { method: "POST", body: { category_override: sel?.value || null } });
      toast("Message reviewed"); await loadAll();
    });
    if (action === "slot") {
      $("#bookingHost").value = $("#availHost").value;
      document.querySelector('#bookingForm [name="start_at"]').value = toLocalInput(el.dataset.start);
      document.querySelector('#bookingForm [name="end_at"]').value = toLocalInput(el.dataset.end);
      toast("Slot picked", "Review the booking form and submit.");
      $("#bookingForm").scrollIntoView({ behavior: REDUCED ? "auto" : "smooth", block: "center" });
    }
    if (action === "copy-secret") {
      navigator.clipboard?.writeText(el.dataset.secret).then(() => toast("Secret copied")).catch(() => {});
    }
  }
  const tab = e.target.closest("[data-tab]");
  if (tab) switchAuthTab(tab.dataset.tab);
  const nav = e.target.closest("[data-view]");
  if (nav) switchView(nav.dataset.view, true);
});

/* tilt + magnetic (delegated, cheap) */
document.addEventListener("mousemove", (e) => {
  if (REDUCED) return;
  const tilt = e.target.closest(".tilt");
  if (tilt) {
    const r = tilt.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width - 0.5;
    const y = (e.clientY - r.top) / r.height - 0.5;
    tilt.style.transform = `perspective(900px) rotateX(${(-y * 3).toFixed(2)}deg) rotateY(${(x * 3).toFixed(2)}deg)`;
  }
  const mag = e.target.closest(".magnetic");
  if (mag) {
    const r = mag.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width - 0.5;
    const y = (e.clientY - r.top) / r.height - 0.5;
    mag.style.transform = `translate(${x * 8}px, ${y * 5}px)`;
  }
});
document.addEventListener("mouseout", (e) => {
  const tilt = e.target.closest?.(".tilt");
  if (tilt && !tilt.contains(e.relatedTarget)) tilt.style.transform = "";
  const mag = e.target.closest?.(".magnetic");
  if (mag && !mag.contains(e.relatedTarget)) mag.style.transform = "";
});

/* ---------- views ---------- */
const VIEW_TITLES = { overview: "Overview", pipeline: "Pipeline", contacts: "Contacts", bookings: "Bookings", inbox: "Inbox", jobs: "Follow-ups", webhooks: "Webhooks" };
function switchView(name, refresh) {
  $$(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === name));
  $$(".view").forEach((v) => v.classList.add("hidden"));
  const section = $(`#view-${name}`);
  section.classList.remove("hidden");
  $("#viewTitle").textContent = VIEW_TITLES[name] || name;
  if (G) G.fromTo(section.querySelectorAll(":scope > *"), { y: 16, opacity: 0 }, { y: 0, opacity: 1, duration: 0.5, stagger: 0.07, ease: "power3.out", clearProps: "transform" });
  if (refresh) loadAll();
}
function switchAuthTab(tab) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === tab));
  $("#loginForm").classList.toggle("hidden", tab !== "login");
  $("#registerForm").classList.toggle("hidden", tab !== "register");
  if (G) G.fromTo(tab === "login" ? "#loginForm" : "#registerForm", { opacity: 0, x: 14 }, { opacity: 1, x: 0, duration: 0.35, ease: "power2.out" });
}

/* ---------- forms ---------- */
function formData(form) { return Object.fromEntries(new FormData(form).entries()); }
$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = formData(e.target);
  try {
    const data = await api("/auth/login", { method: "POST", body: f });
    saveSession(data);
    toast("Welcome back", data.user.name);
    await enterApp(data.user, data.tenant?.name);
  } catch (err) { toast("Sign-in failed", err.message, "err"); }
});
$("#registerForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = formData(e.target);
  try {
    const data = await api("/auth/register", { method: "POST", body: f });
    saveSession(data);
    toast("Agency created", `Welcome, ${data.user.name}`);
    await enterApp(data.user, data.tenant?.name);
  } catch (err) { toast("Registration failed", err.message, "err"); }
});
$("#demoFill").addEventListener("click", () => {
  switchAuthTab("register");
  const f = $("#registerForm");
  f.name.value = "Demo User"; f.email.value = `demo${Math.floor(Math.random() * 9000 + 1000)}@example.com`;
  f.password.value = "supersecret1"; f.tenant_name.value = "Demo Agency";
});
$("#contactForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = formData(e.target);
  await act(async () => { await api("/contacts", { method: "POST", body: f }); e.target.reset(); toast("Contact added", f.name); await loadAll(); });
});
$("#contactSearch").addEventListener("input", (e) => renderContacts(e.target.value));
$("#dealForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = formData(e.target);
  const body = {
    title: f.title, stage: f.stage || "lead",
    contact_id: f.contact_id || null,
    value_cents: Math.round(Number(f.value_dollars || 0) * 100),
  };
  await act(async () => { await api("/deals", { method: "POST", body }); e.target.reset(); toast("Deal added", f.title); await loadAll(); });
});
$("#bookingForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = formData(e.target);
  const body = {
    title: f.title, host_user_id: f.host_user_id, timezone: f.timezone,
    start_at: new Date(f.start_at).toISOString(), end_at: new Date(f.end_at).toISOString(),
    remind_before_minutes: Number(f.remind_before_minutes || 30),
  };
  await act(async () => { await api("/bookings", { method: "POST", body }); toast("Booking created", f.title); await loadAll(); });
});
$("#availBtn").addEventListener("click", checkAvailability);
$("#inboxForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = formData(e.target);
  await act(async () => {
    const msg = await api("/inbox/messages", { method: "POST", body: { subject: f.subject || null, body: f.body, from_address: f.from_address || null } });
    toast(`Classified: ${msg.category}`, `confidence ${Math.round(msg.confidence * 100)}%${msg.needs_review ? " — needs human review" : ""}`, msg.needs_review ? "warn" : "ok");
    e.target.reset(); await loadAll();
  });
});
$("#runDueBtn").addEventListener("click", async () => {
  await act(async () => {
    const stats = await api("/follow-ups/run-due", { method: "POST", body: {} });
    toast("Jobs processed", `sent ${stats.sent} · retried ${stats.retried} · dead ${stats.dead_letter} · review ${stats.needs_review}`);
    await loadAll();
  });
});
$("#endpointForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = formData(e.target);
  const events = $$('input[name="ev"]:checked', e.target).map((i) => i.value);
  if (!events.length) { toast("Pick at least one event", "", "warn"); return; }
  await act(async () => {
    const created = await api("/webhooks/endpoints", { method: "POST", body: { url: f.url, events } });
    const banner = document.createElement("div");
    banner.className = "item";
    banner.innerHTML = `<div class="item-main"><b>Signing secret (shown once — copy it now)</b>
      <button class="icon-btn" data-action="copy-secret" data-secret="${esc(created.secret)}">Copy</button></div>
      <small class="mono">${esc(created.secret)}</small>`;
    $("#endpointForm").after(banner);
    if (G) G.fromTo(banner, { y: 10, opacity: 0 }, { y: 0, opacity: 1, duration: 0.4, ease: "power2.out" });
    e.target.reset(); buildEventChecks();
    await loadAll();
  });
});
function buildEventChecks() {
  $("#eventChecks").innerHTML = EVENT_TYPES.map((ev) =>
    `<label><input type="checkbox" name="ev" value="${esc(ev)}" ${ev === "deal.created" ? "checked" : ""}> ${esc(ev)}</label>`).join("");
}
$("#logoutBtn").addEventListener("click", logout);

/* API base settings */
function saveApiBase(value) {
  const v = value.trim().replace(/\/$/, "");
  if (v) localStorage.setItem("pipeline_api", v); else localStorage.removeItem("pipeline_api");
  API = detectApiBase();
  toast("API address saved", API);
}
$("#apiBaseSave").addEventListener("click", () => saveApiBase($("#apiBaseInput").value));
$("#apiBaseSave2").addEventListener("click", () => saveApiBase($("#apiBaseInput2").value));

/* clock + health */
setInterval(() => { $("#clock").textContent = new Date().toLocaleTimeString(); }, 1000);
async function pingHealth() {
  try {
    const r = await fetch(`${API}/health`);
    $("#healthDot").classList.toggle("down", !r.ok);
  } catch { $("#healthDot").classList.add("down"); }
}
setInterval(pingHealth, 30000);

/* ---------- init ---------- */
$("#dealStage").innerHTML = STAGES.map((s) => `<option>${s}</option>`).join("");
buildEventChecks();
$("#availDate").value = new Date().toLocaleDateString("en-CA"); // YYYY-MM-DD local
$("#apiBaseInput").value = localStorage.getItem("pipeline_api") || "";
$("#apiBaseInput2").value = localStorage.getItem("pipeline_api") || "";

(async function init() {
  if (G) {
    await G.timeline()
      .fromTo(".loader-logo span", { y: 34, opacity: 0 }, { y: 0, opacity: 1, stagger: 0.055, duration: 0.55, ease: "power3.out" })
      .to(".loader-bar i", { width: "100%", duration: 0.7, ease: "power2.inOut" }, "-=0.25")
      .to("#loader", { opacity: 0, duration: 0.4, onComplete: () => $("#loader").remove() });
  } else {
    $("#loader").remove();
  }
  animateCounters($("#authScreen"));
  if (G) G.fromTo("#authScreen .auth-brand > *, #authScreen .auth-card", { y: 24, opacity: 0 }, { y: 0, opacity: 1, stagger: 0.09, duration: 0.7, ease: "power3.out", clearProps: "transform" });

  const token = localStorage.getItem("pipeline_token");
  if (token && state.tenantId) {
    try {
      const me = await api("/auth/me");
      await enterApp(me.user, state.tenantName);
      return;
    } catch { logout(); }
  }
})();
