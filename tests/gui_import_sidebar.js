// Sidebar importing items and re-attachable progress UI (base.js, sidebar.js, home.js): no browser needed.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function makeClassList(initial = "") {
  const set = new Set(String(initial).split(/\s+/).filter(Boolean));
  return {
    add: (...cls) => cls.forEach((c) => set.add(c)),
    remove: (...cls) => cls.forEach((c) => set.delete(c)),
    contains: (c) => set.has(c),
    toggle: (c, force) => {
      const on = force === undefined ? !set.has(c) : Boolean(force);
      if (on) set.add(c); else set.delete(c);
      return on;
    },
    toString: () => [...set].join(" "),
  };
}

function makeEl(id = "") {
  const el = {
    id, hidden: false, disabled: false, checked: false, value: "", textContent: "", _innerHTML: "",
    scrollTop: 0, scrollHeight: 42, style: {}, dataset: {}, classList: makeClassList(),
    firstElementChild: { style: {} },
    children: [],
    setAttribute() {},
    addEventListener() {},
    append(...nodes) { this.children.push(...nodes); },
    prepend(node) { this.children.unshift(node); },
    remove() {},
    scrollTo() {},
    focus() {},
    closest: () => ({ open: false }),
    querySelector: () => makeEl(),
    querySelectorAll: () => [],
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return this._innerHTML; },
    set(v) {
      this._innerHTML = String(v);
      this._links = parseNavLinks(this._innerHTML);
      this._widths = parseWidthBars(this._innerHTML);
    },
  });
  el.querySelectorAll = (sel) => {
    if (sel === "[data-w]") return el._widths || [];
    if (sel === ".nav-proj") return el._links || [];
    return [];
  };
  return el;
}

function parseNavLinks(html) {
  const out = [];
  for (const m of html.matchAll(/<a\s+([^>]+)>/g)) {
    const attrs = m[1];
    const cls = (attrs.match(/class="([^"]*)"/) || [])[1] || "";
    const href = (attrs.match(/href="([^"]*)"/) || [])[1] || "";
    const slug = (attrs.match(/data-slug="([^"]*)"/) || [])[1];
    const importId = (attrs.match(/data-import-id="([^"]*)"/) || [])[1];
    const dataset = {};
    if (slug !== undefined) dataset.slug = slug;
    if (importId !== undefined) dataset.importId = importId;
    out.push({ href, dataset, classList: makeClassList(cls) });
  }
  return out;
}

function parseWidthBars(html) {
  const out = [];
  for (const m of html.matchAll(/data-w="([^"]*)"/g)) {
    out.push({ dataset: { w: m[1] }, style: {} });
  }
  return out;
}

function createHarness() {
  const elements = new Map();
  const get = (id) => { if (!elements.has(id)) elements.set(id, makeEl(id)); return elements.get(id); };
  const toasts = [], calls = [];
  const intervals = new Map();
  const pollWaiters = [];
  let nextTimer = 1;

  const doc = {
    hidden: false,
    documentElement: { dataset: {}, classList: makeClassList() },
    body: { classList: makeClassList() },
    getElementById: get,
    createElement: () => makeEl(),
    addEventListener() {},
    querySelector: () => makeEl(),
    querySelectorAll(sel) {
      if (sel === ".nav-proj") return get("navProjects")._links || [];
      return [];
    },
  };

  let navResponse = { sig: "s0", projects: [], importing: [] };
  let stateResponse = { version: "1.0.0", settings: {}, agents: [], toolchains: [], consoles: [], importing: [] };
  const jobResponses = new Map();

  const ctx = {
    console, Promise, Map, Set, JSON, Math, Date, Object, Array, String, Number, Symbol, Error, RegExp,
    Uint8Array, ArrayBuffer, Blob, URLSearchParams, encodeURIComponent,
    setTimeout: (fn, ms) => {
      const id = nextTimer++;
      if (ms === 500) pollWaiters.push(fn);
      return id;
    },
    clearTimeout() {},
    setInterval(fn) { const id = nextTimer++; intervals.set(id, fn); return id; },
    clearInterval(id) { intervals.delete(id); },
    requestAnimationFrame(fn) { fn(); return 0; },
    matchMedia: () => ({ addEventListener() {} }),
    getComputedStyle: () => ({}),
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    location: { hash: "#/", search: "", href: "" },
    navigator: { platform: "test" },
    scrollTo() {},
    addEventListener() {},
    document: doc,
    // Helpers normally defined in later scripts (project.js, pages.js, steering.js).
    markPlatforms() {},
    closeAll() {},
    hideLaunch() {},
    openProject(slug) { ctx.state().slug = slug; ctx.show("project"); },
    setTab() {},
    stopPolling() {},
    teamTimer: null,
    showCatalog() { ctx.show("catalog"); },
    showAgentsPage() { ctx.show("agentsPage"); },
    showToolsPage() { ctx.show("toolsPage"); },
    showSettingsPage() { ctx.show("settingsPage"); },
    consoleOf: (p) => ({ n64: { short: "N64" }, win32: { short: "PC" }, ps2: { short: "PS2" } }[p] || null),
    fetch: async (url, opts = {}) => {
      const body = opts.body && typeof opts.body === "string" ? JSON.parse(opts.body) : opts.body;
      calls.push({ url, method: opts.method || "GET", body });
      if (url.startsWith("/api/state")) return { ok: true, json: async () => stateResponse };
      if (url.startsWith("/api/projects")) {
        if (url.includes("since=") && !url.endsWith("since=") && navResponse.sig && url.endsWith("since=" + navResponse.sig)) {
          return { ok: true, json: async () => ({ sig: navResponse.sig, same: true }) };
        }
        return { ok: true, json: async () => navResponse };
      }
      if (url.startsWith("/api/import")) return { ok: true, json: async () => ({ job: "imp-new" }) };
      if (url.startsWith("/api/job/cancel")) return { ok: true, json: async () => ({ cancelled: true }) };
      if (url.startsWith("/api/job/dismiss")) {
        navResponse = {
          ...navResponse,
          sig: "after-dismiss",
          importing: (navResponse.importing || []).filter((p) => p.id !== body.id),
        };
        return { ok: true, json: async () => ({ dismissed: true }) };
      }
      if (url.startsWith("/api/job?id=")) {
        const id = decodeURIComponent(url.split("id=")[1]);
        const handler = jobResponses.get(id);
        if (!handler) return { ok: false, status: 404, json: async () => ({ error: "no such job" }) };
        return { ok: true, json: async () => (typeof handler === "function" ? handler() : handler) };
      }
      return { ok: true, json: async () => ({}) };
    },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  const jsDir = path.join(__dirname, "..", "src", "decompnet", "app", "static", "js");
  for (const name of ["base", "sidebar", "home"]) {
    vm.runInContext(fs.readFileSync(path.join(jsDir, `${name}.js`), "utf8"), ctx, { filename: `${name}.js` });
  }
  const S = vm.runInContext("S", ctx);
  ctx.state = () => S;
  ctx.toast = (html, kind = "") => toasts.push({ html, kind });

  return {
    ctx, S, get, toasts, calls,
    setNav: (v) => { navResponse = v; },
    setState: (v) => { stateResponse = v; },
    setJob: (id, v) => { jobResponses.set(id, v); },
    nextPoll: () => { while (pollWaiters.length) pollWaiters.shift()(); },
    settle: async () => { for (let i = 0; i < 40; i++) await new Promise((r) => setImmediate(r)); },
  };
}

async function testSidebarRenderingAndActiveState() {
  const h = createHarness();
  const { ctx, get } = h;

  // 1. With 0 existing projects and 1 running import: shows the greyed-out item, never "None yet".
  h.setNav({
    sig: "s1",
    projects: [],
    importing: [{
      id: "job1", kind: "import", title: "Sample PC Game", platform_short: "PC",
      state: "running", step: "running Ghidra", error: null, started: Date.now() / 1000 - 15, progress: null,
    }],
  });
  await ctx.loadNav();
  const navHtml1 = get("navProjects").innerHTML;
  assert.doesNotMatch(navHtml1, /None yet/, "sidebar should not show empty placeholder while importing");
  assert.match(navHtml1, /class="nav-proj importing"/);
  assert.match(navHtml1, /href="#\/import\/job1"/);
  assert.match(navHtml1, /data-import-id="job1"/);
  assert.match(navHtml1, /Sample PC Game/);
  assert.match(navHtml1, />PC</);
  assert.match(navHtml1, /running Ghidra/);
  assert.match(navHtml1, /np-bar indeterminate/);
  assert.doesNotMatch(navHtml1, /\bstyle=/i, "CSP forbids inline style attributes");

  // 2. Importing items render at the top before existing projects, and measured progress uses data-w.
  h.setNav({
    sig: "s2",
    projects: [{
      slug: "existing", title: "Existing Game", platform_short: "N64",
      bytes: 100, matched_bytes: 50, functions: 10, matched: 5, working: 0,
    }],
    importing: [{
      id: "job2", kind: "import", title: "Measured Import", platform_short: "PS2",
      state: "running", step: "splitting", error: null, started: Date.now() / 1000 - 5,
      progress: { completed: 3, total: 10 },
    }],
  });
  await ctx.loadNav();
  const navHtml2 = get("navProjects").innerHTML;
  assert.ok(navHtml2.indexOf("Measured Import") < navHtml2.indexOf("Existing Game"),
    "importing rows should appear above ready projects");
  assert.match(navHtml2, /data-w="30\.00"/);
  assert.equal(get("navProjects")._widths[0].style.width, "30.00%");
  assert.doesNotMatch(navHtml2, /\bstyle=/i, "CSP forbids inline style attributes");

  // 3. markNav() highlights #/import/<id> as .on and clears it on #/p/existing.
  ctx.location.hash = "#/import/job2";
  ctx.markNav();
  const [impLink, readyLink] = get("navProjects")._links;
  assert.equal(impLink.classList.contains("on"), true);
  assert.equal(readyLink.classList.contains("on"), false);

  h.S.slug = "existing";
  ctx.location.hash = "#/p/existing";
  ctx.markNav();
  assert.equal(impLink.classList.contains("on"), false);
  assert.equal(readyLink.classList.contains("on"), true);
}

async function testReloadReattachAndCancel() {
  const h = createHarness();
  const { ctx, get, calls, toasts } = h;
  const startedAt = Date.now() / 1000 - 75;

  // Simulate a fresh page load while an import is already running on the server (no active watcher yet).
  h.setNav({
    sig: "r1",
    projects: [{ slug: "other", title: "Other Game", platform_short: "N64", bytes: 10, matched_bytes: 5, functions: 2, matched: 1 }],
    importing: [{
      id: "reloaded1", kind: "import", title: "Reloaded Game", platform_short: "PS2",
      state: "running", step: "splitting ELF", error: null, started: startedAt, progress: null,
    }],
  });
  let state = "running";
  h.setJob("reloaded1", () => ({
    id: "reloaded1", kind: "import", state, t: startedAt,
    meta: { title: "Reloaded Game", platform_short: "PS2" },
    log: ["reading disc", "splitting ELF"], error: state === "cancelled" ? "Cancelled." : null, result: null,
  }));

  await ctx.loadNav();
  ctx.location.hash = "#/p/other";
  ctx.route();
  await h.settle();
  assert.equal(get("home").hidden, true);
  assert.equal(get("project").hidden, false);

  // User clicks the greyed-out sidebar item -> #/import/reloaded1 re-attaches live progress!
  ctx.location.hash = "#/import/reloaded1";
  ctx.route();
  await h.settle();

  assert.equal(get("home").hidden, false);
  assert.equal(get("dropBusy").hidden, false);
  assert.equal(get("dropIdle").hidden, true);
  assert.equal(get("busyTitle").textContent, "Analysing Reloaded Game…");
  assert.equal(get("busyStep").textContent, "splitting ELF");
  assert.equal(get("jobLog").textContent, "reading disc\nsplitting ELF");
  assert.match(get("busyTime").textContent, /1:1[456]/, "elapsed time should come from job.t");
  assert.equal(get("impWork").hidden, false);
  assert.equal(get("busyCancel").hidden, false);
  assert.equal(get("busyCancel").disabled, false);

  // Clicking Cancel posts /api/job/cancel and disables the button until the job stops.
  await get("busyCancel").onclick({ stopPropagation() {} });
  assert.equal(get("busyCancel").disabled, true);
  assert.equal(get("busyCancel").textContent, "Cancelling…");
  const cancelCall = calls.find((c) => c.url === "/api/job/cancel");
  assert.ok(cancelCall && cancelCall.body.id === "reloaded1");

  state = "cancelled";
  h.setNav({ sig: "r2", projects: [{ slug: "other", title: "Other Game", platform_short: "N64", bytes: 10, matched_bytes: 5, functions: 2, matched: 1 }], importing: [] });
  h.nextPoll();
  await h.settle();

  assert.equal(get("dropBusy").hidden, true);
  assert.equal(get("dropIdle").hidden, false);
  assert.equal(ctx.location.hash, "#/");
  assert.ok(toasts.some((t) => /cancelled/i.test(t.html)));
}

async function testBackgroundVsWatchedCompletionAndImportAnother() {
  // 1. Background completion while user navigated to another project does NOT hijack location.hash.
  {
    const h = createHarness();
    const { ctx, get, calls, toasts } = h;
    let pollCount = 0;
    h.setJob("imp-new", () => {
      pollCount++;
      if (pollCount === 1) {
        return { id: "imp-new", kind: "import", state: "running", t: Date.now() / 1000, log: ["extracting"], meta: { title: "Background Game" }, result: null, error: null };
      }
      return { id: "imp-new", kind: "import", state: "done", t: Date.now() / 1000, log: ["extracting", "done"], meta: { title: "Background Game" }, result: { slug: "bg-game" }, error: null };
    });

    const run = ctx.runImport("confirmed=1", undefined, "Analysing Background Game…", "bg.bin",
      { title: "Background Game", platform_short: "PC" });
    await h.settle();
    const importCall = calls.find((c) => c.url.startsWith("/api/import?"));
    assert.ok(importCall, "runImport posts /api/import");
    assert.match(importCall.url, /title=Background%20Game/);
    assert.match(importCall.url, /platform_short=PC/);
    assert.ok(calls.some((c) => c.url.startsWith("/api/projects?since=")), "loadNav refreshes sidebar immediately");

    // User navigates to another project while import runs.
    ctx.location.hash = "#/p/other";
    ctx.route();
    await h.settle();

    h.nextPoll();
    await run;
    await h.settle();

    assert.equal(ctx.location.hash, "#/p/other", "completing in the background must not hijack current page");
    assert.ok(toasts.some((t) => t.kind === "match" && t.html.includes("#/p/bg-game") && t.html.includes("Background Game")),
      "completing in the background shows a toast with link to the ready project");
  }

  // 2. Watching #/import/<id> when it finishes automatically opens #/p/<slug>.
  {
    const h = createHarness();
    const { ctx } = h;
    let state = "running";
    h.setJob("watch1", () => ({
      id: "watch1", kind: "import", state, t: Date.now() / 1000 - 10,
      meta: { title: "Watched Game" }, log: ["working"], error: null,
      result: state === "done" ? { slug: "watched-game" } : null,
    }));
    ctx.location.hash = "#/import/watch1";
    ctx.route();
    await h.settle();
    state = "done";
    h.nextPoll();
    await h.settle();
    assert.equal(ctx.location.hash, "#/p/watched-game", "completing while watching opens the new project");
  }

  // 3. Clicking "Import another file" resets drop zone to idle without cancelling the running job.
  {
    const h = createHarness();
    const { ctx, get, calls, toasts } = h;
    let state = "running";
    h.setJob("multi1", () => ({
      id: "multi1", kind: "import", state, t: Date.now() / 1000 - 8,
      meta: { title: "First Game" }, log: ["splitting"], error: null,
      result: state === "done" ? { slug: "first-game" } : null,
    }));
    ctx.location.hash = "#/import/multi1";
    ctx.route();
    await h.settle();
    assert.equal(get("dropBusy").hidden, false);

    get("busyOther").onclick({ stopPropagation() {} });
    assert.equal(get("dropIdle").hidden, false);
    assert.equal(get("dropBusy").hidden, true);
    assert.equal(ctx.location.hash, "#/");
    assert.equal(calls.some((c) => c.url === "/api/job/cancel"), false, "Import another file must not cancel");

    state = "done";
    h.nextPoll();
    await h.settle();
    assert.equal(ctx.location.hash, "#/", "detached background import must not hijack home drop zone");
    assert.ok(toasts.some((t) => t.kind === "match" && t.html.includes("#/p/first-game")));
  }
}

async function testFailedImportAndDismiss() {
  const h = createHarness();
  const { ctx, get, calls } = h;

  h.setNav({
    sig: "f1",
    projects: [],
    importing: [{
      id: "fail1", kind: "import", title: "Broken Game", platform_short: "N64",
      state: "error", step: "Bad ROM checksum", error: "Bad ROM checksum", started: Date.now() / 1000 - 20, progress: null,
    }],
  });
  h.setJob("fail1", {
    id: "fail1", kind: "import", state: "error", t: Date.now() / 1000 - 20,
    meta: { title: "Broken Game", platform_short: "N64" },
    log: ["reading header", "checksum mismatch"], error: "Bad ROM checksum", trace: null, result: null,
  });

  await ctx.loadNav();
  const brokenHtml = get("navProjects").innerHTML;
  assert.match(brokenHtml, /class="nav-proj importing broken"/);
  assert.match(brokenHtml, /class="dot err"/);
  assert.match(brokenHtml, /import failed/);
  assert.doesNotMatch(brokenHtml, /np-bar indeterminate/);

  // Clicking the failed sidebar item opens #dropError with full error and logs.
  ctx.location.hash = "#/import/fail1";
  ctx.route();
  await h.settle();
  assert.equal(get("home").hidden, false);
  assert.equal(get("dropError").hidden, false);
  assert.equal(get("dropBusy").hidden, true);
  assert.equal(get("errName").textContent, "Broken Game");
  assert.equal(get("errMsg").textContent, "Bad ROM checksum");
  assert.equal(get("errLog").textContent, "reading header\nchecksum mismatch");

  // Clicking "Try another file" dismisses the failed job and clears it from the sidebar.
  await get("errBack").onclick({ stopPropagation() {} });
  await h.settle();
  const dismissCall = calls.find((c) => c.url === "/api/job/dismiss");
  assert.ok(dismissCall && dismissCall.body.id === "fail1", "#errBack must POST /api/job/dismiss");
  assert.equal(get("dropError").hidden, true);
  assert.equal(get("dropIdle").hidden, false);
  assert.equal(ctx.location.hash, "#/");
  assert.match(get("navProjects").innerHTML, /None yet/, "dismissed failure clears from sidebar");
}

async function main() {
  await testSidebarRenderingAndActiveState();
  await testReloadReattachAndCancel();
  await testBackgroundVsWatchedCompletionAndImportAnother();
  await testFailedImportAndDismiss();
  console.log("gui_import_sidebar: ok");
}

main().catch((e) => { console.error(e); process.exit(1); });
