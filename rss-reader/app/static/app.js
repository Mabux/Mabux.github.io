// NAS Reader – frontend
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* ignore */ } },
};

const state = {
  feeds: [], categories: [], starred: 0, today: 0,
  sel: { type: "today", id: null },
  view: store.get("view", "unread"),
  layout: store.get("layout", "magazine"),
  order: store.get("order", "newest"),
  q: "",
  entries: [], next: null, loading: false, loadedAt: 0, token: 0,
  current: -1, selected: -1,
  collapsed: new Set(store.get("collapsed", [])),
  markOnScroll: store.get("markOnScroll", false),
  hideEmpty: store.get("hideEmpty", false),
};

const LAYOUTS = ["magazine", "cards", "list"];
const LAYOUT_NAMES = { magazine: "Magazin", cards: "Karten", list: "Liste" };

// ------------------------------------------------------------------ helpers
async function api(path, opts = {}) {
  const init = { ...opts, headers: { ...(opts.headers || {}) } };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers["Content-Type"] = "application/json";
    delete init.json;
  }
  const res = await fetch(path, init);
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try { const j = await res.json(); if (j.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch { /* ignore */ }
    throw new Error(msg);
  }
  return res.status === 204 ? null : res.json();
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

let toastTimer;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3200);
}

const startOfToday = () => { const d = new Date(); d.setHours(0, 0, 0, 0); return Math.floor(d / 1000); };

function relTime(ts) {
  const diff = Date.now() / 1000 - ts;
  if (diff < 60) return "jetzt";
  if (diff < 3600) return `${Math.floor(diff / 60)} Min.`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} Std.`;
  if (diff < 7 * 86400) return `${Math.floor(diff / 86400)} T.`;
  return new Date(ts * 1000).toLocaleDateString("de-DE", { day: "numeric", month: "short" });
}

function dayLabel(ts) {
  const d = new Date(ts * 1000); d.setHours(0, 0, 0, 0);
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const days = Math.round((today - d) / 86400000);
  if (days === 0) return "Heute";
  if (days === 1) return "Gestern";
  return d.toLocaleDateString("de-DE", { weekday: "long", day: "numeric", month: "long", year: d.getFullYear() === today.getFullYear() ? undefined : "numeric" });
}

function hue(str) { let h = 0; for (const c of str) h = (h * 31 + c.charCodeAt(0)) % 360; return h; }

function favicon(feed, size = 16) {
  if (!feed) return `<span class="favicon" style="width:${size}px;height:${size}px;background:#999"></span>`;
  if (feed.has_icon) return `<img class="favicon" src="/api/feeds/${feed.id}/icon" alt="" width="${size}" height="${size}" loading="lazy" data-letter="${esc(letterOf(feed))}" data-hue="${hue(feed.title || "")}">`;
  return `<span class="favicon" style="background:hsl(${hue(feed.title || "")},45%,48%);width:${size}px;height:${size}px">${esc(letterOf(feed))}</span>`;
}
const letterOf = feed => (feed.title || "?").trim()[0]?.toUpperCase() || "?";

// broken favicons fall back to a coloured letter
document.addEventListener("error", e => {
  const img = e.target;
  if (!(img instanceof HTMLImageElement) || !img.classList.contains("favicon")) return;
  const span = document.createElement("span");
  span.className = "favicon";
  span.textContent = img.dataset.letter || "?";
  span.style.cssText = `background:hsl(${img.dataset.hue || 0},45%,48%);width:${img.width}px;height:${img.height}px`;
  img.replaceWith(span);
}, true);

const feedById = id => state.feeds.find(f => f.id === id);
const icons = {
  chev: '<svg class="chev" viewBox="0 0 24 24"><path d="m6 9 6 6 6-6"/></svg>',
  edit: '<svg viewBox="0 0 24 24"><path d="M12 20h9M16.5 3.5a2.1 2.1 0 1 1 3 3L7 19l-4 1 1-4z"/></svg>',
  star: '<svg viewBox="0 0 24 24"><path d="M6 3h12v18l-6-4-6 4z"/></svg>',
  check: '<svg viewBox="0 0 24 24"><path d="M20 6 9 17l-5-5"/></svg>',
  dot: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/></svg>',
  ext: '<svg viewBox="0 0 24 24"><path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>',
};

// ------------------------------------------------------------------ sidebar
async function loadFeeds() {
  const [data, cats] = await Promise.all([api(`/api/feeds?since=${startOfToday()}`), api("/api/categories")]);
  state.feeds = data.feeds; state.starred = data.starred; state.today = data.today; state.categories = cats;
  renderTree();
  renderHeader();
}

function renderTree() {
  const tree = $("#feedTree");
  const byCat = new Map();
  for (const f of state.feeds) {
    const k = f.category_id ?? 0;
    if (!byCat.has(k)) byCat.set(k, []);
    byCat.get(k).push(f);
  }
  const groups = state.categories.map(c => ({ id: c.id, name: c.name, feeds: byCat.get(c.id) || [] }));
  if (byCat.has(0)) groups.push({ id: 0, name: "Ohne Kategorie", feeds: byCat.get(0) });

  const isSel = (t, id) => state.sel.type === t && state.sel.id === id;
  const visible = f => !state.hideEmpty || f.unread > 0 || isSel("feed", f.id);
  const feedItem = f => `
    <a class="nav-item${isSel("feed", f.id) ? " active" : ""}${f.error_count >= 3 ? " error" : ""}" href="#feed/${f.id}" title="${esc(f.title)}${f.last_error ? "\n⚠ " + esc(f.last_error) : ""}">
      ${favicon(f)}<span class="label">${esc(f.title)}</span><span class="count">${f.unread || ""}</span>
    </a>`;

  tree.innerHTML = groups.length ? groups.map(g => {
    const unread = g.feeds.reduce((s, f) => s + f.unread, 0);
    const feeds = g.feeds.filter(visible);
    if (state.hideEmpty && !feeds.length && !isSel("cat", g.id)) return "";
    return `
      <div class="cat${state.collapsed.has(g.id) ? " collapsed" : ""}" data-cat="${g.id}">
        <div class="cat-head${isSel("cat", g.id) ? " active" : ""}" data-cat-link="${g.id}">
          <span data-toggle="${g.id}" role="button" aria-label="Ein-/ausklappen">${icons.chev}</span>
          <span class="label">${esc(g.name)}</span>
          <span class="count">${unread || ""}</span>
          ${g.id ? `<button class="icon-btn cat-edit" data-edit-cat="${g.id}" title="Kategorie bearbeiten">${icons.edit}</button>` : ""}
        </div>
        <div class="cat-feeds">${feeds.map(feedItem).join("")}</div>
      </div>`;
  }).join("") : `<div class="empty-tree">Noch keine Feeds. Füge oben deinen ersten Feed hinzu.</div>`;

  const total = state.feeds.reduce((s, f) => s + f.unread, 0);
  $('[data-count="all"]').textContent = total || "";
  $('[data-count="today"]').textContent = state.today || "";
  $('[data-count="starred"]').textContent = state.starred || "";
  $$(".nav > .nav-item").forEach(a => a.classList.toggle("active", a.dataset.sel === state.sel.type));
  $("#categoryList").innerHTML = state.categories.map(c => `<option value="${esc(c.name)}">`).join("");
  document.title = total ? `(${total}) NAS Reader` : "NAS Reader";
}

$("#feedTree").addEventListener("click", e => {
  const toggle = e.target.closest("[data-toggle]");
  const edit = e.target.closest("[data-edit-cat]");
  if (edit) { e.stopPropagation(); openCategoryDialog(+edit.dataset.editCat); return; }
  if (toggle) {
    e.stopPropagation();
    const id = +toggle.dataset.toggle;
    state.collapsed.has(id) ? state.collapsed.delete(id) : state.collapsed.add(id);
    store.set("collapsed", [...state.collapsed]);
    renderTree();
    return;
  }
  const cat = e.target.closest("[data-cat-link]");
  if (cat) location.hash = `#cat/${cat.dataset.catLink}`;
});

// ------------------------------------------------------------------ header
function selection() {
  const { type, id } = state.sel;
  if (type === "feed") {
    const f = feedById(id);
    return { title: f?.title || "Feed", params: { feed_id: id }, feed: f };
  }
  if (type === "cat") {
    const c = state.categories.find(c => c.id === id);
    return { title: c?.name || "Ohne Kategorie", params: { category_id: id } };
  }
  if (type === "starred") return { title: "Später lesen", params: {}, forceView: "starred" };
  if (type === "all") return { title: "Alle Artikel", params: {} };
  return { title: "Heute", params: { since: startOfToday() } };
}

function renderHeader() {
  const s = selection();
  $("#viewTitle").textContent = s.title;
  const f = s.feed;
  let sub = "";
  if (f) {
    sub = f.site_url ? `<a href="${esc(f.site_url)}" target="_blank" rel="noopener noreferrer">${esc(new URL(f.site_url, location.href).hostname)}</a>` : "";
    if (f.last_fetched) sub += `${sub ? " · " : ""}aktualisiert vor ${relTime(f.last_fetched)}`;
  } else if (state.sel.type === "today") {
    sub = new Date().toLocaleDateString("de-DE", { weekday: "long", day: "numeric", month: "long" });
  }
  $("#viewSubtitle").innerHTML = sub;
  $("#feedSettingsBtn").hidden = !f;
  const err = $("#feedError");
  err.hidden = !(f && f.last_error);
  if (f && f.last_error) err.textContent = `Beim letzten Abruf trat ein Fehler auf: ${f.last_error}`;
  $$(".segmented button").forEach(b => b.classList.toggle("on", b.dataset.view === state.view));
  $(".segmented").hidden = !!s.forceView;
  $("#layoutBtn").title = `Ansicht: ${LAYOUT_NAMES[state.layout]} (wechseln)`;
  $("#orderBtn").title = state.order === "newest" ? "Sortierung: neueste zuerst" : "Sortierung: älteste zuerst";
  $("#orderBtn").classList.toggle("on", state.order === "oldest");
}

// ------------------------------------------------------------------ entries
async function loadEntries(reset = true) {
  if (state.loading && !reset) return;
  const token = reset ? ++state.token : state.token;
  if (reset) {
    state.entries = []; state.next = null; state.selected = -1; state.loadedAt = Math.floor(Date.now() / 1000);
    $("#entries").scrollTop = 0;
  }
  state.loading = true;
  renderStatus();
  const s = selection();
  const params = new URLSearchParams({ ...s.params, view: s.forceView || state.view, order: state.order, limit: 40 });
  if (state.q) params.set("q", state.q);
  if (!reset && state.next) params.set("cursor", state.next);
  try {
    const data = await api(`/api/entries?${params}`);
    if (token !== state.token) return;
    state.entries.push(...data.entries);
    state.next = data.next;
  } catch (e) {
    toast(`Fehler: ${e.message}`);
  } finally {
    if (token === state.token) { state.loading = false; renderEntries(); }
  }
}

function renderStatus() {
  const st = $(".list-status");
  if (st) st.textContent = state.loading ? "Lädt …" : "";
}

function entryHTML(e, i) {
  const f = feedById(e.feed_id);
  const img = e.image ? `style="background-image:url('${esc(e.image).replace(/'/g, "%27")}')"` : "";
  return `
  <div class="entry${e.read ? " read" : ""}${i === state.selected ? " selected" : ""}" data-i="${i}">
    ${favicon(f)}
    <div class="e-feed">${esc(e.feed_title)}</div>
    <div class="e-line"><span class="e-title">${esc(e.title)}</span><span class="e-snippet">${esc(e.summary)}</span></div>
    <div class="e-time">${relTime(e.published)}</div>
    <div class="e-thumb${e.image ? "" : " none"}" ${img}></div>
    <div class="e-body">
      <div class="e-title">${esc(e.title)}</div>
      <div class="e-meta">${favicon(f, 14)}<span class="feed-name">${esc(e.feed_title)}</span><span>·</span><span>${relTime(e.published)}</span>${e.starred ? `<span class="e-star">${icons.star}</span>` : ""}</div>
      <div class="e-snippet">${esc(e.summary)}</div>
    </div>
    <div class="e-actions">
      <button class="icon-btn${e.starred ? " on" : ""}" data-act="star" title="Später lesen">${icons.star}</button>
      <button class="icon-btn" data-act="read" title="${e.read ? "Als ungelesen markieren" : "Als gelesen markieren"}">${e.read ? icons.dot : icons.check}</button>
      ${e.url ? `<a class="icon-btn" href="${esc(e.url)}" target="_blank" rel="noopener noreferrer" data-act="open" title="Original öffnen">${icons.ext}</a>` : ""}
    </div>
  </div>`;
}

function renderEntries() {
  const box = $("#entries");
  box.className = `entries layout-${state.layout}`;
  if (!state.entries.length && !state.loading) {
    const noFeeds = !state.feeds.length;
    box.innerHTML = `<div class="empty">
      <svg viewBox="0 0 24 24"><path d="M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>
      <h2>${noFeeds ? "Willkommen!" : state.q ? "Keine Treffer" : "Alles gelesen"}</h2>
      <p>${noFeeds ? "Füge deinen ersten Feed hinzu oder importiere eine OPML-Datei aus Feedly." : state.q ? "Für diese Suche gibt es keine Artikel." : "Hier gibt es gerade nichts Neues. Zeit für einen Kaffee ☕"}</p>
      ${noFeeds ? '<button class="btn primary" type="button" onclick="document.getElementById(\'addFeedBtn\').click()">Feed hinzufügen</button>' : ""}
    </div>`;
    return;
  }
  let html = "", lastDay = null, open = false;
  state.entries.forEach((e, i) => {
    const day = dayLabel(e.published);
    if (day !== lastDay) {
      if (open) html += "</div>";
      html += `<div class="day">${esc(day)}</div><div class="day-group">`;
      open = true; lastDay = day;
    }
    html += entryHTML(e, i);
  });
  if (open) html += "</div>";
  html += `<div class="list-status">${state.loading ? "Lädt …" : state.next ? "" : state.entries.length ? "Ende der Liste" : ""}</div><div id="sentinel"></div>`;
  box.innerHTML = `<div class="entries-inner">${html}</div>`;
  observeSentinel();
  observeReadOnScroll();
}

function updateEntryRow(i) {
  const el = $(`.entry[data-i="${i}"]`);
  if (el) el.outerHTML = entryHTML(state.entries[i], i);
  observeReadOnScroll();
}

let sentinelObs;
function observeSentinel() {
  sentinelObs?.disconnect();
  const s = $("#sentinel");
  if (!s || !state.next) return;
  sentinelObs = new IntersectionObserver(es => { if (es[0].isIntersecting && !state.loading && state.next) loadEntries(false); },
    { root: $("#entries"), rootMargin: "600px" });
  sentinelObs.observe(s);
}

let scrollObs;
function observeReadOnScroll() {
  scrollObs?.disconnect();
  if (!state.markOnScroll) return;
  scrollObs = new IntersectionObserver(es => {
    for (const en of es) {
      // the entry has scrolled out over the top edge
      if (!en.isIntersecting && en.boundingClientRect.bottom < en.rootBounds.top) {
        const i = +en.target.dataset.i;
        const e = state.entries[i];
        if (e && !e.read) { setRead(i, true, false); en.target.classList.add("read"); scrollObs.unobserve(en.target); }
      }
    }
  }, { root: $("#entries") });
  $$(".entry:not(.read)").forEach(el => scrollObs.observe(el));
}

function adjustCounts(e, delta) {
  const f = feedById(e.feed_id);
  if (f) f.unread = Math.max(0, f.unread + delta);
  if (e.published >= startOfToday()) state.today = Math.max(0, state.today + delta);
  renderTree();
}

async function setRead(i, read, rerender = true) {
  const e = state.entries[i];
  if (!e || !!e.read === read) return;
  e.read = read ? 1 : 0;
  adjustCounts(e, read ? -1 : 1);
  if (rerender) updateEntryRow(i);
  if (i === state.current) syncReaderButtons();
  try { await api(`/api/entries/${e.id}`, { method: "PATCH", json: { read } }); }
  catch (err) { toast(`Fehler: ${err.message}`); }
}

async function toggleStar(i) {
  const e = state.entries[i];
  if (!e) return;
  e.starred = e.starred ? 0 : 1;
  state.starred += e.starred ? 1 : -1;
  renderTree();
  updateEntryRow(i);
  if (i === state.current) syncReaderButtons();
  toast(e.starred ? "Zu „Später lesen“ hinzugefügt" : "Aus „Später lesen“ entfernt");
  try { await api(`/api/entries/${e.id}`, { method: "PATCH", json: { starred: !!e.starred } }); }
  catch (err) { toast(`Fehler: ${err.message}`); }
}

$("#entries").addEventListener("click", e => {
  const row = e.target.closest(".entry");
  if (!row) return;
  const i = +row.dataset.i;
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (act === "open") { setRead(i, true); return; }
  if (act === "star") { e.preventDefault(); toggleStar(i); return; }
  if (act === "read") { e.preventDefault(); setRead(i, !state.entries[i].read); return; }
  openEntry(i);
});

// ------------------------------------------------------------------ reader
async function openEntry(i) {
  const e = state.entries[i];
  if (!e) return;
  state.current = i;
  select(i);
  const reader = $("#reader");
  reader.classList.add("open");
  reader.setAttribute("aria-hidden", "false");
  const f = feedById(e.feed_id);
  $("#readerMeta").innerHTML = `${favicon(f, 18)}<a href="#feed/${e.feed_id}">${esc(e.feed_title)}</a>`;
  $("#readerTitle").innerHTML = e.url ? `<a href="${esc(e.url)}" target="_blank" rel="noopener noreferrer">${esc(e.title)}</a>` : esc(e.title);
  const date = new Date(e.published * 1000).toLocaleString("de-DE", { dateStyle: "full", timeStyle: "short" });
  $("#readerByline").textContent = [e.author, date].filter(Boolean).join(" · ");
  $("#readerBody").innerHTML = '<p class="hint">Lädt …</p>';
  for (const id of ["#readerOpen", "#readerOpen2"]) {
    const a = $(id);
    if (e.url) { a.href = e.url; a.hidden = false; } else a.hidden = true;
  }
  $("#readerScroll").scrollTop = 0;
  if (!e.read) setRead(i, true);
  syncReaderButtons();
  reader.focus({ preventScroll: true });
  try {
    const full = await api(`/api/entries/${e.id}`);
    if (state.current !== i) return;
    let body = full.content || `<p>${esc(full.summary)}</p>`;
    if (full.image && !body.includes(full.image.split("?")[0])) {
      body = `<img class="reader-hero" src="${esc(full.image)}" alt="" referrerpolicy="no-referrer">` + body;
    }
    $("#readerBody").innerHTML = body;
    $$("#readerBody a").forEach(a => { a.target = "_blank"; a.rel = "noopener noreferrer"; });
    $$("#readerBody img").forEach(img => { img.referrerPolicy = "no-referrer"; img.onerror = () => img.remove(); });
  } catch (err) {
    $("#readerBody").innerHTML = `<p class="form-error">Artikel konnte nicht geladen werden: ${esc(err.message)}</p>`;
  }
}

function closeReader() {
  const reader = $("#reader");
  if (!reader.classList.contains("open")) return false;
  reader.classList.remove("open");
  reader.setAttribute("aria-hidden", "true");
  state.current = -1;
  $("#entries").focus?.();
  return true;
}

function syncReaderButtons() {
  const e = state.entries[state.current];
  if (!e) return;
  $("#readerStar").classList.toggle("on", !!e.starred);
  $("#readerUnread").classList.toggle("on", !e.read);
  $("#readerUnread").title = e.read ? "Als ungelesen markieren (m)" : "Als gelesen markieren (m)";
}

function select(i) {
  if (i < 0 || i >= state.entries.length) return;
  $(".entry.selected")?.classList.remove("selected");
  state.selected = i;
  const el = $(`.entry[data-i="${i}"]`);
  el?.classList.add("selected");
  el?.scrollIntoView({ block: "nearest" });
  if (i >= state.entries.length - 5 && state.next && !state.loading) loadEntries(false);
}

async function step(dir, open) {
  const base = state.current >= 0 ? state.current : state.selected;
  let i = base + dir;
  if (i >= state.entries.length && state.next) { await loadEntries(false); }
  if (i < 0 || i >= state.entries.length) return;
  open || state.current >= 0 ? openEntry(i) : select(i);
}

$("#readerClose").onclick = closeReader;
$("#readerPrev").onclick = () => step(-1, true);
$("#readerNext").onclick = () => step(1, true);
$("#readerStar").onclick = () => toggleStar(state.current);
$("#readerUnread").onclick = () => { const e = state.entries[state.current]; if (e) setRead(state.current, !e.read); };
$("#readerMeta").addEventListener("click", e => { if (e.target.closest("a")) closeReader(); });

// ------------------------------------------------------------------ actions
async function refresh() {
  const btn = $("#refreshBtn");
  if (btn.classList.contains("spin")) return;
  btn.classList.add("spin");
  try {
    const feedId = state.sel.type === "feed" ? state.sel.id : null;
    const r = await api(`/api/refresh${feedId ? `?feed_id=${feedId}` : ""}`, { method: "POST" });
    toast(r.new ? `${r.new} neue Artikel` : "Keine neuen Artikel");
    await loadFeeds();
    await loadEntries(true);
  } catch (e) {
    toast(`Aktualisierung fehlgeschlagen: ${e.message}`);
  } finally {
    btn.classList.remove("spin");
  }
}

async function markAllRead() {
  const s = selection();
  if (!confirm(`Alle Artikel in „${s.title}“ als gelesen markieren?`)) return;
  const body = { ...s.params, view: s.forceView || "all", max_published: state.loadedAt };
  try {
    const r = await api("/api/entries/mark-read", { method: "POST", json: body });
    toast(`${r.marked} Artikel als gelesen markiert`);
    state.entries.forEach(e => { e.read = 1; });
    await loadFeeds();
    if (state.view === "unread" && !s.forceView) loadEntries(true); else renderEntries();
  } catch (e) { toast(`Fehler: ${e.message}`); }
}

$("#refreshBtn").onclick = refresh;
$("#markAllBtn").onclick = markAllRead;
$("#layoutBtn").onclick = () => {
  state.layout = LAYOUTS[(LAYOUTS.indexOf(state.layout) + 1) % LAYOUTS.length];
  store.set("layout", state.layout);
  renderHeader(); renderEntries();
  toast(`Ansicht: ${LAYOUT_NAMES[state.layout]}`);
};
$("#orderBtn").onclick = () => {
  state.order = state.order === "newest" ? "oldest" : "newest";
  store.set("order", state.order);
  renderHeader(); loadEntries(true);
};
$$(".segmented button").forEach(b => b.onclick = () => {
  state.view = b.dataset.view; store.set("view", state.view);
  renderHeader(); loadEntries(true);
});
let searchTimer;
$("#searchInput").addEventListener("input", e => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => { state.q = e.target.value.trim(); loadEntries(true); }, 300);
});

// sidebar on mobile
$("#menuBtn").onclick = () => $("#app").classList.add("side-open");
$("#scrim").onclick = () => $("#app").classList.remove("side-open");

// theme
$("#themeBtn").onclick = () => {
  const dark = document.documentElement.dataset.theme
    ? document.documentElement.dataset.theme === "dark"
    : matchMedia("(prefers-color-scheme: dark)").matches;
  const next = dark ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("theme", next); } catch { /* ignore */ }
};

// ------------------------------------------------------------------ dialogs
$$("[data-close]").forEach(b => b.onclick = () => b.closest("dialog").close());

$("#addFeedBtn").onclick = () => {
  const d = $("#addDialog"), form = $("#addForm");
  form.reset();
  $(".form-error", form).hidden = true;
  if (state.sel.type === "cat" && state.sel.id) form.category.value = state.categories.find(c => c.id === state.sel.id)?.name || "";
  $("#app").classList.remove("side-open");
  d.showModal();
};

$("#addForm").addEventListener("submit", async e => {
  e.preventDefault();
  const form = e.target, err = $(".form-error", form), btn = $('button[type="submit"]', form);
  err.hidden = true; btn.disabled = true; btn.textContent = "Suche Feed …";
  try {
    const r = await api("/api/feeds", { method: "POST", json: { url: form.url.value, category: form.category.value || null } });
    $("#addDialog").close();
    await loadFeeds();
    location.hash = `#feed/${r.id}`;
    toast("Feed abonniert");
  } catch (ex) {
    err.textContent = ex.message; err.hidden = false;
  } finally {
    btn.disabled = false; btn.textContent = "Abonnieren";
  }
});

$("#feedSettingsBtn").onclick = () => {
  const f = feedById(state.sel.id);
  if (!f) return;
  const form = $("#feedForm");
  form.title.value = f.title;
  form.category.value = state.categories.find(c => c.id === f.category_id)?.name || "";
  $("#feedUrl").textContent = f.url;
  $("#feedDialog").showModal();
};

$("#feedForm").addEventListener("submit", async e => {
  e.preventDefault();
  const form = e.target;
  try {
    await api(`/api/feeds/${state.sel.id}`, { method: "PATCH", json: { title: form.title.value, category: form.category.value } });
    $("#feedDialog").close();
    await loadFeeds();
    toast("Gespeichert");
  } catch (ex) { toast(`Fehler: ${ex.message}`); }
});

$("#unsubscribeBtn").onclick = async () => {
  const f = feedById(state.sel.id);
  if (!f || !confirm(`„${f.title}“ wirklich abbestellen? Gespeicherte Artikel dieses Feeds werden gelöscht.`)) return;
  await api(`/api/feeds/${f.id}`, { method: "DELETE" });
  $("#feedDialog").close();
  location.hash = "#all";
  await loadFeeds();
  toast("Abo beendet");
};

let editingCat = null;
function openCategoryDialog(id) {
  const c = state.categories.find(c => c.id === id);
  if (!c) return;
  editingCat = id;
  $("#categoryForm").name.value = c.name;
  $("#categoryDialog").showModal();
}
$("#categoryForm").addEventListener("submit", async e => {
  e.preventDefault();
  try {
    await api(`/api/categories/${editingCat}`, { method: "PATCH", json: { name: e.target.name.value } });
    $("#categoryDialog").close();
    await loadFeeds();
  } catch (ex) { toast(`Fehler: ${ex.message}`); }
});
$("#deleteCategoryBtn").onclick = async () => {
  const c = state.categories.find(c => c.id === editingCat);
  if (!c || !confirm(`Kategorie „${c.name}“ löschen? Die Feeds bleiben erhalten.`)) return;
  await api(`/api/categories/${c.id}`, { method: "DELETE" });
  $("#categoryDialog").close();
  if (state.sel.type === "cat" && state.sel.id === c.id) location.hash = "#all";
  await loadFeeds();
};

$("#settingsBtn").onclick = () => {
  $("#optMarkOnScroll").checked = state.markOnScroll;
  $("#optHideEmpty").checked = state.hideEmpty;
  $("#settingsDialog").showModal();
};
$("#optMarkOnScroll").onchange = e => { state.markOnScroll = e.target.checked; store.set("markOnScroll", state.markOnScroll); observeReadOnScroll(); };
$("#optHideEmpty").onchange = e => { state.hideEmpty = e.target.checked; store.set("hideEmpty", state.hideEmpty); renderTree(); };
$("#opmlInput").onchange = async e => {
  const file = e.target.files[0];
  if (!file) return;
  const fd = new FormData(); fd.append("file", file);
  try {
    const r = await api("/api/opml", { method: "POST", body: fd });
    toast(`${r.added} Feeds importiert${r.skipped ? `, ${r.skipped} bereits vorhanden` : ""}. Artikel werden im Hintergrund geladen …`);
    $("#settingsDialog").close();
    await loadFeeds();
    setTimeout(async () => { await loadFeeds(); loadEntries(true); }, 8000);
  } catch (ex) { toast(`Import fehlgeschlagen: ${ex.message}`); }
  e.target.value = "";
};
$("#helpBtn").onclick = () => $("#helpDialog").showModal();

// ------------------------------------------------------------------ routing
function route() {
  const h = location.hash.slice(1) || "today";
  const [type, id] = h.split("/");
  if (type === "feed" && id) state.sel = { type: "feed", id: +id };
  else if (type === "cat" && id !== undefined) state.sel = { type: "cat", id: +id };
  else if (["today", "all", "starred"].includes(type)) state.sel = { type, id: null };
  else state.sel = { type: "today", id: null };
  closeReader();
  $("#app").classList.remove("side-open");
  renderTree(); renderHeader(); loadEntries(true);
}
window.addEventListener("hashchange", route);

// ------------------------------------------------------------------ keyboard
let gPending = false;
document.addEventListener("keydown", e => {
  if (e.target.matches("input, textarea") || e.metaKey || e.ctrlKey || e.altKey) {
    if (e.key === "Escape" && e.target.id === "searchInput") e.target.blur();
    return;
  }
  if ($("dialog[open]")) return;
  const k = e.key;
  if (gPending) {
    gPending = false;
    const map = { t: "#today", a: "#all", s: "#starred" };
    if (map[k]) { location.hash = map[k]; e.preventDefault(); }
    return;
  }
  const cur = state.current >= 0 ? state.current : state.selected;
  switch (k) {
    case "j": step(1, true); break;
    case "k": step(-1, true); break;
    case "n": if (state.current < 0) select(state.selected + 1); else step(1, true); break;
    case "p": if (state.current < 0) select(Math.max(0, state.selected - 1)); else step(-1, true); break;
    case "o": case "Enter": if (state.selected >= 0) openEntry(state.selected); break;
    case "Escape": closeReader(); break;
    case "s": if (cur >= 0) toggleStar(cur); break;
    case "m": if (cur >= 0) setRead(cur, !state.entries[cur].read); break;
    case "v": { const en = state.entries[cur]; if (en?.url) { window.open(en.url, "_blank", "noopener"); setRead(cur, true); } break; }
    case "r": refresh(); break;
    case "A": markAllRead(); break;
    case "/": $("#searchInput").focus(); break;
    case "g": gPending = true; setTimeout(() => { gPending = false; }, 1000); break;
    case "?": $("#helpDialog").showModal(); break;
    default: return;
  }
  e.preventDefault();
});

// ------------------------------------------------------------------ boot
(async function boot() {
  try { await loadFeeds(); } catch (e) { toast(`Verbindung zum Server fehlgeschlagen: ${e.message}`); }
  route();
  // keep counts fresh while the tab is open
  setInterval(() => { if (!document.hidden) loadFeeds().catch(() => {}); }, 5 * 60 * 1000);
})();
