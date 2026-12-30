"use strict";  // each script is strict on its own (see base.js)
/* ------------------------------------------------------------------ sidebar */
/* The page's CSP allows no inline style attributes: widths are set through the DOM instead. */
function setWidths(root) { root.querySelectorAll("[data-w]").forEach((el) => { el.style.width = el.dataset.w + "%"; }); }

function markNav() {
  const h = location.hash || "#/";
  const imp = h.match(/^#\/import\/([\w-]+)/);
  const route = h.startsWith("#/p/") ? "project" : imp ? "import" : (h.replace("#/", "") || "home");
  document.querySelectorAll(".nav [data-route]").forEach((a) => a.classList.toggle("on", a.dataset.route === route));
  document.querySelectorAll(".nav-proj").forEach((a) => a.classList.toggle("on",
    a.dataset.importId
      ? ((route === "import" && a.dataset.importId === imp[1])
        || (route === "home" && Boolean(S.focusedImport) && a.dataset.importId === S.focusedImport))
      : (a.dataset.slug === S.slug && route === "project")));
}
/* One ask at a time: when the list took longer than 5 s (11 s with two projects whose game file was gone), the
   timer's asks piled up and kept the app's workers busy. One asked for meanwhile (a project renamed) goes after it. */
let navLoading = false, navAgain = false, navSig = "";
async function loadNav(timer = false) {
  if (document.hidden && (S.projects.length || (S.importing && S.importing.length))) return;  // the window is minimised: nobody sees the list
  if (navLoading) { navAgain = navAgain || !timer; return; }
  navLoading = true;
  try {
    /* With hundreds of games the list is long: `since` gets just "the same" when nothing changed (routes/state.py),
       and nothing is redrawn. A rename or a new project asks without it (timer=false). */
    const got = await api(timer && navSig ? `/api/projects?since=${navSig}` : "/api/projects?since=");
    if (Array.isArray(got)) { S.projects = got; navSig = ""; }  // (an older server: the list itself)
    else if (got.same) return;
    else {
      S.projects = got.projects;
      if (Array.isArray(got.importing)) S.importing = got.importing;
      navSig = got.sig;
    }
  } catch (e) {
    if (!S.projects?.length && !S.importing?.length) $("navProjects").innerHTML = `<p class="nav-empty">Couldn't load your projects: ${esc(e.message)}</p>`;
    return;
  } finally {
    navLoading = false;
    if (navAgain) { navAgain = false; loadNav(); }
  }
  renderNav();
}
/* Each project's colour, the same in the sidebar and in every notification, so a glance says which game it was. The
   server gives it (routes/state.py): the user's pick, else by when the project was made (app.css orders the first six
   so that neighbours differ most). Returns the end of a .pc-* class. */
const PROJECT_COLOURS = 6;  // the automatic ones, and a team's computers: .pc-0 ... .pc-5
const PICKABLE_COLOURS = 12;  // app.css: .pc-0 ... .pc-11
let colourList = null, colours = new Map();
const ownColours = new Set();
/* A colour of the user's own has no class in app.css, and the page's CSP allows no inline styles: it gets a rule. */
function colourClass(colour) {
  if (typeof colour !== "string") return colour;
  const name = `x${colour.slice(1)}`;
  if (!ownColours.has(name)) {
    ownColours.add(name);
    const sheet = document.styleSheets[0];
    sheet.insertRule(`.pc-${name} { --pc: ${colour}; }`, sheet.cssRules.length);
  }
  return name;
}
function colourOf(slug) {
  if (colourList !== S.projects) {  // (a look-up per row: finding each one in the list was n² for hundreds of games)
    colourList = S.projects;
    colours = new Map(S.projects.map((p) => [p.slug, p.colour ?? 0]));
  }
  return colourClass(colours.get(slug) ?? 0);
}
/* Past NAV_FILTER_FROM projects the sidebar gets a filter box: hundreds of games don't fit a glance. */
const NAV_FILTER_FROM = 12;
let navFilter = "", navDrawn = "";

const IMPORT_VERB = { import: "analysing…", fork: "cloning…", restore: "restoring…", join: "joining…" };
function renderImportingRow(p) {
  const failed = p.state === "error";
  const plat = p.platform_short || "";
  const verb = IMPORT_VERB[p.kind] || "analysing…";
  const step = failed ? "import failed" : (p.step && p.step !== "starting" ? p.step : verb);
  const dot = failed
    ? `<span class="dot err" title="${esc(p.error || "Import failed")}"></span>`
    : `<span class="dot work" title="${esc(step)}"></span>`;
  const tip = failed
    ? `${p.title} — ${p.error || "Import failed"}`
    : `${p.title}${plat ? ` (${plat})` : ""} — ${step}`;
  let bar = "";
  if (!failed) {
    const prog = p.progress;
    if (prog && prog.total > 0 && prog.completed != null) {
      const pct = Math.max(0, Math.min(100, (100 * prog.completed) / prog.total));
      bar = `<span class="np-bar"><i data-w="${pct.toFixed(2)}"></i></span>`;
    } else {
      bar = `<span class="np-bar indeterminate"><i></i></span>`;
    }
  }
  return `<a class="nav-proj importing${failed ? " broken" : ""}" href="#/import/${esc(p.id)}" data-import-id="${esc(p.id)}" title="${esc(tip)}">
    <span class="np-top"><span class="swatch muted-sw" aria-hidden="true"></span><span class="np-name">${esc(p.title)}</span>${dot}</span>
    <span class="np-meta">${plat ? `<span>${esc(plat)}</span>` : ""}<span class="np-step">${esc(step)}</span></span>
    ${bar}</a>`;
}

function renderNav() {
  const box = $("navProjects");
  const filter = $("navFilter");
  const importing = Array.isArray(S.importing) ? S.importing : [];
  if (filter) filter.hidden = S.projects.length < NAV_FILTER_FROM;
  const match = (text) => !navFilter || text.toLowerCase().includes(navFilter);
  const wantedImp = S.projects.length < NAV_FILTER_FROM || !navFilter ? importing
    : importing.filter((p) => match(`${p.title} ${p.platform_short || ""} ${p.step || ""}`));
  const wanted = S.projects.length < NAV_FILTER_FROM || !navFilter ? S.projects
    : S.projects.filter((p) => match(`${p.title} ${p.platform_short || ""} ${p.platform_name || ""}`));
  let html;
  if (!S.projects.length && !importing.length) html = `<p class="nav-empty">None yet: drop in a game.</p>`;
  else if (!wanted.length && !wantedImp.length) html = `<p class="nav-empty">No project matches.</p>`;
  else html = wantedImp.map(renderImportingRow).join("") + wanted.map((p) => {
    const pct = codePct(p);
    const short = p.platform_short || p.platform_name || "?";
    const state = p.working ? `<span class="dot on" title="${p.working} agent${p.working === 1 ? "" : "s"} working"></span>`
      : p.autopilot === "running" ? `<span class="dot work" title="${p.autopilot_phase === "queued" ? "autopilot waiting for its turn" : "autopilot running"}"></span>` : "";
    if (p.missing) return `<a class="nav-proj broken" href="#/p/${esc(p.slug)}" data-slug="${esc(p.slug)}" title="${esc(p.missing)}">
      <span class="np-top"><span class="np-name">${esc(p.title)}</span></span>
      <span class="np-meta"><span>folder is missing: remove it from the home page</span></span></a>`;
    if (p.broken) return `<a class="nav-proj broken" href="#/p/${esc(p.slug)}" data-slug="${esc(p.slug)}" title="${esc(p.broken)}">
      <span class="np-top"><span class="np-name">${esc(p.title)}</span></span>
      <span class="np-meta"><span>can't be opened: hover for why</span></span></a>`;
    return `<a class="nav-proj" href="#/p/${esc(p.slug)}" data-slug="${esc(p.slug)}" title="${esc(p.progress_error || p.title)}">
      <span class="np-top"><span class="swatch pc-${colourOf(p.slug)}" title="Colour and order" aria-hidden="true"></span><span class="np-name">${esc(p.title)}</span>${state}${p.room ? `<span class="np-room" title="${p.room === "host" ? "you share this project" : "in a team room"}">●●</span>` : ""}</span>
      <span class="np-meta"><span>${p.progress_error ? "progress needs attention" : esc(short)}</span><span class="grow"></span><span>${p.kind === "fork" && !p.ready ? "set up" : pctNum(pct) + "%"}</span></span>
      <span class="np-bar"><i data-w="${pct.toFixed(2)}"></i></span></a>`;
  }).join("");
  if (html !== navDrawn && !dragSlug) {  // (the same list isn't rebuilt: hundreds of rows, every few seconds)
    box.innerHTML = navDrawn = html;
    setWidths(box);
  }
  markNav();
}

/* The projects' order and colours: drag a project to move it; right-click it (or click its square) for the rest. */
async function saveProjects(body) {
  try {
    await api("/api/settings", { method: "POST", body });
    await loadNav();
    if (!$("home").hidden) showHome();  // (its cards show the same order and colours)
  } catch (e) { toast(esc(e.message), "err"); }
}
/* `slug` goes just before or after `target` in the whole list (the sidebar may show a filtered part of it). */
function moveProject(slug, target, after) {
  if (slug === target) return;
  const moved = S.projects.find((p) => p.slug === slug);
  const rest = S.projects.filter((p) => p !== moved);
  const at = rest.findIndex((p) => p.slug === target);
  if (!moved || at < 0) return;
  rest.splice(at + (after ? 1 : 0), 0, moved);
  S.projects = rest;
  navSig = "";
  renderNav();
  saveProjects({ project_order: rest.map((p) => p.slug) });
}
let dragSlug = null;  // the project being dragged (renderNav leaves the list alone meanwhile)
let press = null, dragged = false;
const DRAG_PX = 6;  // further than a click's wobble
const clearDropMarks = () => document.querySelectorAll(".drop-before, .drop-after")
  .forEach((a) => a.classList.remove("drop-before", "drop-after"));
const lowerHalf = (e, a) => { const r = a.getBoundingClientRect(); return e.clientY > r.top + r.height / 2; };
const under = (e) => document.elementFromPoint(e.clientX, e.clientY)?.closest("#navProjects .nav-proj");
/* Pointer events, not the browser's own drag and drop: in the app's window that could start and never say it ended,
   and the list then stayed as it was whatever moved. */
function endDrag() {
  press = dragSlug = null;
  clearDropMarks();
}
$("navProjects").addEventListener("dragstart", (e) => e.preventDefault());  // (a link drags itself otherwise)
$("navProjects").addEventListener("pointerdown", (e) => {
  endDrag();
  dragged = false;
  const a = e.target.closest(".nav-proj");
  if (a && e.button === 0 && e.pointerType !== "touch") press = { slug: a.dataset.slug, x: e.clientX, y: e.clientY };
});
document.addEventListener("pointermove", (e) => {
  if (!press) return;
  if (!(e.buttons & 1)) { endDrag(); renderNav(); return; }  // (let go where no pointerup reached the page)
  if (!dragSlug) {
    if (Math.hypot(e.clientX - press.x, e.clientY - press.y) < DRAG_PX) return;
    dragSlug = press.slug;
    dragged = true;
    closeProjectMenu();
  }
  e.preventDefault();  // (no text selected on the way)
  clearDropMarks();
  const a = under(e);
  if (a && a.dataset.slug !== dragSlug) a.classList.add(lowerHalf(e, a) ? "drop-after" : "drop-before");
});
document.addEventListener("pointerup", (e) => {
  const slug = dragSlug, a = slug && under(e);
  endDrag();
  if (a) moveProject(slug, a.dataset.slug, lowerHalf(e, a));
  else if (slug) renderNav();
});
document.addEventListener("pointercancel", () => { endDrag(); renderNav(); });
$("navProjects").addEventListener("click", (e) => {  // a drag's end isn't a click on the project
  if (dragged) { e.preventDefault(); e.stopPropagation(); }
  dragged = false;
}, true);

let projectMenu = null;
function closeProjectMenu() { projectMenu?.remove(); projectMenu = null; }
function openProjectMenu(a, x, y) {
  closeProjectMenu();
  const slug = a.dataset.slug;
  const project = S.projects.find((p) => p.slug === slug);
  if (!project) return;
  const shown = [...$("navProjects").querySelectorAll(".nav-proj")].map((el) => el.dataset.slug);
  const at = shown.indexOf(slug);
  const squares = Array.from({ length: PICKABLE_COLOURS }, (_, i) =>
    `<button type="button" class="pm-colour pc-${i}${project.colour === i ? " on" : ""}" data-colour="${i}" aria-label="Colour ${i + 1}"></button>`).join("");
  const menu = projectMenu = document.createElement("div");
  menu.className = "proj-menu";
  menu.setAttribute("role", "dialog");
  menu.setAttribute("aria-label", `Colour and order of ${project.title}`);
  menu.innerHTML = `<p class="nav-label">Colour</p><div class="pm-colours">${squares}</div>
    <label class="pm-own">Your own<input type="color" value="${typeof project.colour === "string" ? esc(project.colour) : "#3b82f6"}"></label>
    <button type="button" data-auto>Automatic colour</button>
    <button type="button" data-move="top"${at > 0 ? "" : " disabled"}>Move to top</button>
    <button type="button" data-move="up"${at > 0 ? "" : " disabled"}>Move up</button>
    <button type="button" data-move="down"${at < shown.length - 1 ? "" : " disabled"}>Move down</button>`;
  document.body.append(menu);
  menu.style.left = `${Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8))}px`;
  const colour = (value) => { closeProjectMenu(); saveProjects({ project_colour: { slug, colour: value } }); };
  menu.querySelector("input").onchange = (e) => colour(e.target.value.toLowerCase());
  menu.onclick = (e) => {
    e.stopPropagation();
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.colour) colour(Number(b.dataset.colour));
    else if (b.dataset.auto !== undefined) colour(null);
    else {
      closeProjectMenu();
      const move = b.dataset.move;
      moveProject(slug, move === "top" ? S.projects[0].slug : shown[at + (move === "up" ? -1 : 1)], move === "down");
    }
  };
  menu.querySelector("button").focus();
}
$("navProjects").addEventListener("contextmenu", (e) => {
  const a = e.target.closest(".nav-proj");
  if (!a) return;
  e.preventDefault();
  const r = a.getBoundingClientRect();
  openProjectMenu(a, e.clientX || r.left + 16, e.clientY || r.bottom);  // (the keyboard's menu key has no pointer)
});
$("navProjects").addEventListener("click", (e) => {
  const square = e.target.closest(".swatch");
  if (!square) return;
  e.preventDefault();
  e.stopPropagation();
  openProjectMenu(square.closest(".nav-proj"), e.clientX, e.clientY);
});
document.addEventListener("click", (e) => { if (projectMenu && !projectMenu.contains(e.target)) closeProjectMenu(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeProjectMenu(); });
if ($("navFilter")) $("navFilter").oninput = (e) => { navFilter = e.target.value.trim().toLowerCase(); renderNav(); };
setInterval(() => loadNav(true), 5000);
function openNav() { document.body.classList.add("nav-open"); $("navShade").hidden = false; }
function closeNav() { document.body.classList.remove("nav-open"); $("navShade").hidden = true; }
$("navOpen").onclick = openNav;
$("navClose").onclick = closeNav;
$("navShade").onclick = closeNav;
// New project: every way to start, in one menu (it used to be split between the sidebar and the home screen)
const newMenu = $("newMenu"), navNew = $("navNew");
const closeNew = () => { newMenu.hidden = true; navNew.setAttribute("aria-expanded", "false"); };
navNew.onclick = (e) => {
  e.stopPropagation();
  const open = newMenu.hidden;
  newMenu.hidden = !open;
  navNew.setAttribute("aria-expanded", String(open));
  if (open) newMenu.querySelector("button").focus();
};
newMenu.onclick = (e) => {
  const b = e.target.closest("[data-new]");
  if (!b) return;
  closeNew();
  closeNav();
  const what = b.dataset.new;
  if (what === "file") { if (location.hash && location.hash !== "#/") location.hash = "#/"; $("file").click(); }
  else if (what === "fork") location.hash = "#/catalog";
  else if (what === "restore") openRestore();
  else if (what === "join") openJoin();
  else if (what === "demo") { if (location.hash && location.hash !== "#/") location.hash = "#/"; $("demoBtn").click(); }
};
newMenu.addEventListener("keydown", (e) => {
  const items = [...newMenu.querySelectorAll("button")];
  if (e.key === "Escape") { closeNew(); navNew.focus(); }
  else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const i = items.indexOf(document.activeElement);
    items[(i + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length].focus();
  }
});
document.addEventListener("click", (e) => { if (!newMenu.hidden && !e.target.closest(".nav-new-wrap")) closeNew(); });

/* ------------------------------------------------------------------ report a problem
   Always one click away, on every page: a new GitHub issue in the user's own browser (the window sends links there),
   already holding the version and this computer, and a report on the clipboard to paste in. The end of the log
   stays out of the address: too long, and it can hold the user's paths. */
const ISSUES_URL = "https://github.com/decompteam/decompdecomp/issues/new";
function reportLink() {
  const st = S.st || {};
  const body = ["**What happened?**", "", "", "**What did you expect?**", "", "", "**What were you doing?** (which game's platform, which screen)", "", "",
    "---", versionLine(st),
    "Paste the copied report here (decompdecomp put it on your clipboard when you clicked Report a problem)."].join("\n");
  $("reportLink").href = `${ISSUES_URL}?body=${encodeURIComponent(body)}`;
}
$("reportLink").addEventListener("click", () => {
  const log = fetch("/api/log").then((r) => r.text()).catch(() => "(the log couldn't be read)");
  copyText(log.then((text) => bugReport([`Page: ${location.hash || "#/"}`], text))).then((ok) => toast(ok
    ? "A new issue opens in your browser. A report is on your clipboard: paste it into the issue."
    : "A new issue opens in your browser. The report couldn't be copied: the log is at Settings → This computer."));
});

/* ------------------------------------------------------------------ the notification centre
   One feed for the whole app (/api/events): every project's news, each in its project's colour with its name, the
   agent and what happened. A burst (an agent's or the autopilot's run of matches) is one line that counts up ("+12
   more matches"). The feed starts where it is when the window opens: what happened before is history in the panel,
   never news. Two games with agents at work used to stall the window, then flood it with toasts of the past. */
const NOTIFY_POLL_MS = 2000;
const BURST_SECONDS = 30;  // the same kind of news from one project this close together is one line
const HISTORY_KEEP = 300;  // events the panel keeps
const NOTE_TOAST_MS = 6000, NOTE_TOASTS_SHOWN = 3;
const N = { last: null, polling: false, history: new Map(), live: [], unread: 0, loaded: false };

/* The autopilot's summary ("20 of 95 functions matched from machine drafts") ends the burst of its own matches: one
   line, not a line of matches and another saying the same thing. */
const endsAutopilotRun = (g, ev) => ev.kind === "autopilot" && g.kind === "match" && !g.summary
  && g.events.every((e) => e.agent === AUTO) && ev.created_at - g.t <= BURST_SECONDS;
/* Events into lines: news of one kind from one project, close in time, is one line. Oldest first. */
function burstLines(events) {
  const lines = [];
  for (const ev of events) {
    const run = lines.findLast((x) => x.slug === ev.slug && x.kind === "match");
    if (run && endsAutopilotRun(run, ev)) { run.summary = ev; run.t = ev.created_at; continue; }
    const g = lines.findLast((x) => x.slug === ev.slug && x.kind === ev.kind);
    if (g && !g.summary && ev.created_at - g.t <= BURST_SECONDS) { g.events.push(ev); g.t = ev.created_at; continue; }
    lines.push({ slug: ev.slug, project: ev.project, kind: ev.kind, t: ev.created_at, events: [ev] });
  }
  return lines;
}
const MORE = { match: ["more match", "more matches"], link: ["more file linked", "more files linked"], reopen: ["more function reopened", "more functions reopened"] };
/* A line in words: the newest event of the burst, "+N more" for the rest (everything from the server is escaped). */
function noteHtml(g) {
  const ev = g.events[g.events.length - 1], who = esc(ev.agent || "an agent"), d = ev.detail || "";
  const fn = (name) => `<button type="button" class="fn" data-slug="${esc(g.slug)}" data-fn="${esc(name)}">${esc(name)}</button>`;
  const what = {
    match: () => `${who} matched ${fn(d)}`,
    link: () => `${esc(d)} is linked: the game builds from its C`,
    autopilot: () => `Autopilot: ${esc(d)}`,
    compiler: () => `Compiler: ${esc(d)}`,
    reopen: () => esc(d),
    hint: () => esc(d),
    not_c: () => esc(d),
    knowledge: () => `Agents agree on something every agent should know (${esc(d)})`,
    collab: () => esc(sentence(d)),
    import: () => `Game analysed: ${esc(d)}`,
    analysis: () => `Game analysed again: ${esc(d)}`,
    files: () => `${who} gave code without a source file one: ${esc(d)}`,
    paused: () => `${who} paused: ${esc(d)}`,
    stopped: () => `${who} stopped: ${esc(d)}`,
  }[g.kind] || (() => `${who} ${esc(g.kind)} ${esc(d)}`);
  if (g.summary) return `Autopilot: ${esc(g.summary.detail)}`;
  const n = g.events.length - 1, more = MORE[g.kind] || ["more", "more"];
  return `${what()}${n ? ` <span class="n-more">+${n.toLocaleString()} ${n === 1 ? more[0] : more[1]}</span>` : ""}`;
}
function noteLine(g, tag = "li") {
  const all = g.kind === "match" && g.events.length > 1
    ? `<details class="n-all"><summary>Which ones</summary><span>${g.events.map((e) => `<button type="button" class="fn" data-slug="${esc(g.slug)}" data-fn="${esc(e.detail)}">${esc(e.detail)}</button>`).join(" ")}</span></details>` : "";
  return `<${tag} class="note-line${g.kind === "paused" ? " bad" : ""}"><span class="swatch pc-${colourOf(g.slug)}" aria-hidden="true"></span>
    <span class="n-body"><span class="n-head"><a href="#/p/${esc(g.slug)}">${esc(g.project)}</a><time>${clock(g.t).slice(0, 5)}</time></span>
    <span class="n-text">${noteHtml(g)}</span>${tag === "li" ? all : ""}</span></${tag}>`;
}

/* Live news as toasts: a burst's toast counts up in place instead of a new toast per event. */
function showNews(events) {
  for (const g of burstLines(events)) {
    const key = g.slug + "\u0000" + g.kind;
    let t = N.live.find((x) => x.key === key && !x.g.summary && g.events[0].created_at - x.g.t <= BURST_SECONDS && x.el.isConnected);
    const run = g.kind === "autopilot" && N.live.find((x) => x.el.isConnected && x.g.slug === g.slug && endsAutopilotRun(x.g, g.events[0]));
    if (run) { run.g.summary = g.events[0]; run.g.t = g.t; t = run; }  // (its matches came in an earlier poll)
    else if (t) { t.g.events.push(...g.events); t.g.t = g.t; }
    else {
      N.unread++;
      t = { key, g, el: document.createElement("div") };
      t.el.className = "toast note";
      N.live.push(t);
      $("toasts").prepend(t.el);  // newest first, as toast() does
      const shown = N.live.filter((x) => x.el.isConnected);
      for (const old of shown.slice(0, Math.max(0, shown.length - NOTE_TOASTS_SHOWN))) old.el.remove();
    }
    t.el.innerHTML = noteLine(t.g, "div");
    clearTimeout(t.timer);
    const done = t;
    t.timer = setTimeout(() => { done.el.remove(); N.live = N.live.filter((x) => x !== done); }, NOTE_TOAST_MS);
  }
  markUnread();
}
function markUnread() {
  document.querySelectorAll(".notif-count").forEach((c) => { c.hidden = !N.unread; c.textContent = N.unread > 99 ? "99+" : N.unread; });
  document.querySelectorAll("[data-notif]").forEach((b) => b.setAttribute("aria-label", N.unread ? `Notifications, ${N.unread} new` : "Notifications"));
}

async function pollEvents() {
  if (N.polling) return;
  N.polling = true;
  try {
    const r = await api(`/api/events${N.last == null ? "" : `?after=${N.last}`}`);
    const first = N.last == null;
    N.last = r.last;
    if (first || !r.events.length) return;
    for (const ev of r.events) N.history.set(ev.id, ev);
    trimHistory();
    showNews(r.events);
    if (!$("notifPanel").hidden) renderNotes();
  } catch { /* the app is restarting: the next poll carries on where this one stopped */ } finally { N.polling = false; }
}
function trimHistory() {
  const ids = [...N.history.keys()].sort((a, b) => a - b);
  for (const id of ids.slice(0, Math.max(0, ids.length - HISTORY_KEEP))) N.history.delete(id);
}
function renderNotes() {
  const lines = burstLines([...N.history.values()].sort((a, b) => a.id - b.id)).reverse();
  $("notifClear").hidden = !lines.length;
  setHtml($("notifList"), lines.length ? lines.map((g) => noteLine(g)).join("")
    : `<li class="note-empty muted small">Nothing yet. Matches, paused agents and compiler news from all your projects show up here.</li>`);
}
async function openNotes() {
  $("notifPanel").hidden = false;
  document.querySelectorAll("[data-notif]").forEach((b) => b.setAttribute("aria-expanded", "true"));
  N.unread = 0; markUnread();
  for (const t of N.live) t.el.remove();  // (their news is in the panel now)
  N.live = [];
  if (!N.loaded) {  // the history once; live news joins it as it comes
    try { for (const ev of (await api("/api/events?recent=1")).events) N.history.set(ev.id, ev); N.loaded = true; } catch { /* shown empty */ }
    trimHistory();
  }
  renderNotes();
  $("notifClose").focus();
}
function closeNotes(back = true) {
  if ($("notifPanel").hidden) return;
  $("notifPanel").hidden = true;
  document.querySelectorAll("[data-notif]").forEach((b) => b.setAttribute("aria-expanded", "false"));
  if (back) (S.notesFrom || document.querySelector("[data-notif]")).focus();
}
document.querySelectorAll("[data-notif]").forEach((b) => {
  b.onclick = (e) => { e.stopPropagation(); S.notesFrom = b; if ($("notifPanel").hidden) openNotes(); else closeNotes(); };
});
$("notifClose").onclick = () => closeNotes();
/* Clear all: the history up to the newest event goes, and stays gone after a restart (the server keeps where) */
$("notifClear").onclick = async () => {
  const upTo = Math.max(N.last || 0, ...N.history.keys());
  N.history.clear();
  for (const t of N.live) t.el.remove();
  N.live = [];
  renderNotes();
  $("notifClose").focus();
  try { S.st.settings = await api("/api/settings", { method: "POST", body: { notes_cleared_to: upTo } }); } catch { /* back after a restart */ }
};
document.addEventListener("click", (e) => {
  if (!$("notifPanel").hidden && !e.target.closest("#notifPanel, [data-notif]")) closeNotes(false);
});
/* A function named in a notification: its project opens, then the function. */
const OPEN_WAIT_TRIES = 50, OPEN_WAIT_MS = 100;
async function openNoted(slug, name) {
  closeNotes(false);
  if (S.slug !== slug || $("project").hidden) location.hash = `#/p/${slug}`;
  for (let i = 0; i < OPEN_WAIT_TRIES && !(S.slug === slug && S.ov && S.ov.slug === slug); i++) await sleep(OPEN_WAIT_MS);
  if (S.slug === slug) openFn(name);
}
for (const box of [$("notifList"), $("toasts")]) {
  box.addEventListener("click", (e) => {
    const b = e.target.closest("button.fn[data-slug]");
    if (b) { e.preventDefault(); openNoted(b.dataset.slug, b.dataset.fn); return; }
    if (e.target.closest("a[href^='#/p/']")) closeNotes(false);
  });
}
setInterval(pollEvents, NOTIFY_POLL_MS);

