// Live site-config GUI behavior: badges, status notes, distinct announcement tones, and community project forking.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const staticDir = path.join(__dirname, "../src/decompnet/app/static");
const read = (file) =>
  fs.readFileSync(path.join(staticDir, "js", file + ".js"), "utf8").replace(/\r\n/g, "\n");

function makeEl(dataset = {}) {
  const classes = new Set();
  const el = {
    hidden: false,
    disabled: false,
    checked: false,
    open: false,
    value: "",
    href: "",
    placeholder: "",
    textContent: "",
    _innerHTML: "",
    title: "",
    className: "",
    dataset,
    style: {},
    onclick: null,
    oninput: null,
    onchange: null,
    _mark: null,
    _cards: [],
    focused: false,
    focus() { this.focused = true; },
    before() {},
    append() {},
    remove() {},
    setAttribute() {},
    addEventListener() {},
    classList: {
      toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
      has(name) { return classes.has(name); },
    },
    querySelector(sel) {
      if (sel === ".rec-mark") return this._mark;
      if (sel === "#forkGo") return get("forkGo");
      if (sel === "#rsGo") return get("rsGo");
      if (sel === "#rsCancel") return get("rsCancel");
      return null;
    },
    querySelectorAll(sel) {
      if (sel === "[data-cidx]") return this._cards;
      return [];
    },
    insertAdjacentHTML(_pos, html) {
      if (html.includes("rec-mark")) this._mark = { remove: () => { this._mark = null; } };
      this._innerHTML += html;
    },
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return this._innerHTML; },
    set(v) {
      this._innerHTML = String(v);
      this._cards = [];
      for (const m of this._innerHTML.matchAll(/data-cidx="(\d+)"/g)) {
        this._cards.push(makeEl({ cidx: m[1] }));
      }
    },
  });
  return el;
}

const elements = new Map();
const get = (id) => { if (!elements.has(id)) elements.set(id, makeEl()); return elements.get(id); };
const storage = new Map();
const platSpans = [
  makeEl({ p: "n64" }),
  makeEl({ p: "ps" }),
  makeEl({ p: "ps4" }),
];
const apiCalls = [];
const workCalls = [];
const jobErrors = [];
const toasts = [];
let showcaseConfigured = false;
let showcaseAuto = false;
let showcaseModels = false;

const ctx = {
  $: get,
  S: { st: { consoles: [] }, roomSig: "", slug: "sample-rom" },
  document: {
    querySelectorAll: (sel) => (sel === "#platRow [data-p]" ? platSpans : []),
    createElement: () => makeEl(),
  },
  location: { hash: "" },
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
  },
  setHtml: (el, html) => { el.innerHTML = html; },
  codePct: () => 0,
  pctNum: (n) => `${n}%`,
  cFunctions: (ov) => ov.functions || 0,
  linkedText: () => "",
  plural: (n, w) => `${n} ${w}s`,
  workingAgents: () => ({ n: 0, running: [] }),
  renderRoomCover() {},
  retintFeed() {},
  show() {},
  dialog(_title, html, kind = "") {
    ctx.S.dialogKind = kind;
    const body = get("dialogBody");
    body.innerHTML = html;
    return body;
  },
  closeDialog() { ctx.S.dialogKind = ""; },
  toast(msg, kind = "") { toasts.push({ msg, kind }); },
  beginWork(log, label, controls = []) {
    workCalls.push({ label, started: true, finished: false });
    const rec = workCalls[workCalls.length - 1];
    const prev = controls.map((c) => c.disabled);
    controls.forEach((c) => { c.disabled = true; });
    return () => {
      rec.finished = true;
      controls.forEach((c, i) => { c.disabled = prev[i]; });
    };
  },
  showJobError(_log, msg) { jobErrors.push(msg); },
  async followJob() { return { slug: "sample-decomp" }; },
  async loadState() {},
  loadNav() {},
  async api(url, opts = {}) {
    apiCalls.push({ url, opts });
    if (url === "/api/community-projects") {
      return {
        error: null,
        projects: [
          {
            slug: "sample-decomp",
            title: "Sample Decomp",
            kind: "project",
            platform: "gc",
            platform_name: "GameCube",
            repo_url: "https://github.com/example/sample-decomp",
            description: "A project whose site tag could be stale",
            match_percent: 12.5,
            matched_functions: 25,
            total_functions: 200,
            compiler: "GC/1.2.5",
            rebuild_verified: false,
            stars: 15,
          },
          {
            slug: "sample-save",
            title: "Sample ROM Save",
            kind: "rom_save",
            platform: "n64",
            platform_name: "Nintendo 64",
            repo_url: "https://github.com/example/sample-rom-save",
            description: "Verified ROM save progress",
            match_percent: 78.4,
            matched_functions: 392,
            total_functions: 500,
            compiler: "gcc-2.7.2-kmc",
            rebuild_verified: true,
            stars: 90,
          },
        ],
      };
    }
    if (url === "/api/fork/policy") return { error: null, lines: [], files: [], lean: "silent" };
    if (url === "/api/fork") return { job: "job-1" };
    if (url.startsWith("/api/showcase/info")) {
      return {
        enabled: true,
        site_origin: "https://decompdecomp.xyz",
        title: "Sample ROM",
        platform: "n64",
        kind: "rom_save",
        compiler: "gcc-2.7.2-kmc",
        repo_url: "https://github.com/example/sample-rom",
        stats: { matched_functions: 10, total_functions: 20, match_percent: 50.0 },
        submit_url: "https://decompdecomp.xyz/projects?title=Sample+ROM#submit",
        showcase_slug: showcaseConfigured ? "sample-rom" : "",
        showcase_configured: showcaseConfigured,
        token_hint: showcaseConfigured ? "sc_live_…" : "",
        auto_publish: showcaseAuto,
        include_models: showcaseModels,
        last_published_at: "",
        project_url: "",
      };
    }
    if (url === "/api/showcase/config") {
      if (opts.body.clear_token) {
        showcaseConfigured = false;
        showcaseAuto = false;
      } else {
        if (opts.body.token) showcaseConfigured = true;
        if (opts.body.auto_publish != null) showcaseAuto = !!opts.body.auto_publish;
        if (opts.body.include_models != null) showcaseModels = !!opts.body.include_models;
      }
      return {
        enabled: true,
        submit_url: "https://decompdecomp.xyz/projects?title=Sample+ROM#submit",
        showcase_slug: opts.body.showcase_slug || (showcaseConfigured ? "sample-rom" : ""),
        showcase_configured: showcaseConfigured,
        token_hint: showcaseConfigured ? "sc_live_…" : "",
        auto_publish: showcaseAuto,
        include_models: showcaseModels,
        last_published_at: "",
        project_url: "",
      };
    }
    if (url === "/api/showcase/publish") {
      return {
        ok: true,
        slug: opts.body.showcase_slug || "sample-rom",
        match_percent: 50.0,
        last_published_at: "2026-12-29T14:00:00Z",
        url: "https://decompdecomp.xyz/projects/sample-rom",
        badge_url: "https://decompdecomp.xyz/badge/sample-rom.svg",
        card_url: "https://decompdecomp.xyz/card/sample-rom.svg",
      };
    }
    return {};
  },
};
vm.createContext(ctx);
const base = read("base");
vm.runInContext(base.slice(base.indexOf("const esc ="), base.indexOf("\n", base.indexOf("const esc ="))), ctx);
const home = read("home");
vm.runInContext(home.slice(home.indexOf("const SITE_NOTICE_KEY"), home.indexOf("function renderBridgesNotice")), ctx);
vm.runInContext(home.slice(home.indexOf("let restoreJob =")), ctx);
const project = read("project");
vm.runInContext(project.slice(project.indexOf("function consoleOf(p)"), project.indexOf("// a guest's pill")), ctx);
vm.runInContext(project.slice(project.indexOf("function showCatalog()"), project.indexOf("function uploadFile(")), ctx);
const steering = read("steering");
vm.runInContext(steering.slice(steering.indexOf("/* ------------------------------------------------------------------ showcase (decompdecomp.xyz) */")), ctx);

// 1. Platform badge states (recommended, supported, new) + status_note tooltips + dynamic legend.
ctx.S.st.consoles = [
  { id: "n64", aliases: [], status: "recommended", status_label: "Recommended", status_note: "" },
  { id: "ps", aliases: ["psx"], status: "supported", status_label: "Supported", status_note: "PSY-Q verified" },
  { id: "ps4", aliases: [], status: "new", status_label: "New", status_note: "Linux x86-64 only" },
];
ctx.markPlatforms();
assert.equal(platSpans[0].classList.has("rec"), true);
assert.ok(platSpans[0]._mark, "recommended gets star mark");
assert.equal(platSpans[1].classList.has("rec"), true);
assert.equal(platSpans[1]._mark, null, "supported has no star mark");
assert.match(platSpans[1].title, /PSY-Q verified/);
assert.equal(platSpans[2].classList.has("new"), true);
assert.match(platSpans[2].title, /Linux x86-64 only/);
assert.equal(get("platLegend").hidden, false);
assert.doesNotMatch(get("platLegend").innerHTML, /the rest are beta/);

// Header shows 'new' chip with live note, no 'beta' chip for supported.
const baseOv = { kind: "fork", origin: "scratch", layout: "decomp", title: "Demo", ready: true, compiler_label: "Clang", matched: 0, functions: 10, attempts: 0, room: null };
ctx.S.ov = { ...baseOv, platform: "ps4", platform_name: "PlayStation 4" };
ctx.renderHeader(ctx.S.ov);
assert.match(get("phChips").innerHTML, /chip-s new.*title="Linux x86-64 only".*>new</);

ctx.S.ov = { ...baseOv, platform: "ps", platform_name: "PlayStation" };
ctx.renderHeader(ctx.S.ov);
assert.doesNotMatch(get("phChips").innerHTML, /chip-s beta|chip-s new/);

// When all consoles are supported (no recommended, no beta), legend stays hidden.
ctx.S.st.consoles = [
  { id: "n64", aliases: [], status: "supported", status_label: "Supported", status_note: "" },
  { id: "ps", aliases: ["psx"], status: "supported", status_label: "Supported", status_note: "" },
  { id: "ps4", aliases: [], status: "supported", status_label: "Supported", status_note: "" },
];
ctx.markPlatforms();
assert.equal(platSpans[0]._mark, null, "star mark removed when no longer recommended");
assert.equal(get("platLegend").hidden, true);

// 2. Announcement banner renders distinct classes for warning/info/highlight, escapes HTML, blocks non-https links, and remembers dismissal.
ctx.S.st.site_announcement = {
  id: 42,
  message: "New <release> ready",
  link_label: "Details",
  link_url: "https://decompdecomp.xyz/updates/v1",
  tone: "warning",
};
ctx.renderSiteNotice();
assert.equal(get("siteNotice").hidden, false);
assert.equal(get("siteNotice").className, "notice bad");
assert.match(get("siteNotice").innerHTML, /New &lt;release&gt; ready/);
assert.match(get("siteNotice").innerHTML, /https:\/\/decompdecomp\.xyz\/updates\/v1/);

// Dismiss hides it and persists in localStorage.
get("siteNoticeOk").onclick();
assert.equal(get("siteNotice").hidden, true);
ctx.renderSiteNotice();
assert.equal(get("siteNotice").hidden, true, "stays dismissed on reload");

// Info tone gets its own distinct class (different from highlight).
ctx.S.st.site_announcement = {
  id: 43,
  message: "Informational notice",
  link_label: null,
  link_url: null,
  tone: "info",
};
ctx.renderSiteNotice();
assert.equal(get("siteNotice").hidden, false);
assert.equal(get("siteNotice").className, "notice info");

// Highlight tone gets its own distinct class and drops javascript: links.
ctx.S.st.site_announcement = {
  id: 44,
  message: "Highlighted notice",
  link_label: "Bad",
  link_url: "javascript:alert(1)",
  tone: "highlight",
};
ctx.renderSiteNotice();
assert.equal(get("siteNotice").hidden, false);
assert.equal(get("siteNotice").className, "notice highlight");
assert.doesNotMatch(get("siteNotice").innerHTML, /javascript:/);

// Verify app.css defines distinct visual rules for .notice.info and .notice.highlight.
const css = fs.readFileSync(path.join(staticDir, "app.css"), "utf8");
const infoRule = css.match(/\.notice\.info\s*\{[^}]+\}/);
const highlightRule = css.match(/\.notice\.highlight\s*\{[^}]+\}/);
assert.ok(infoRule, "app.css must define .notice.info");
assert.ok(highlightRule, "app.css must define .notice.highlight");
assert.notEqual(infoRule[0], highlightRule[0], ".notice.info and .notice.highlight must be visually distinct");

// 3. Community browse: search, console filter, sort, badges, and smart routing (rom_save -> openRestore, project -> openForkDialog).
(async () => {
  await get("catalogBrowse").onclick();
  assert.equal(get("catalogControls").hidden, false);
  assert.equal(get("catalogList").hidden, false);
  assert.equal(get("catalogList")._cards.length, 2);
  assert.match(get("catalogList").innerHTML, /GameCube/, "browse card keeps informational platform badge");
  assert.match(get("catalogList").innerHTML, /ROM save/);
  assert.match(get("catalogList").innerHTML, /Rebuild verified/);
  assert.match(get("catalogList").innerHTML, /★ 90/);
  assert.match(get("catalogList").innerHTML, /392 \/ 500 functions/);

  // Sort by progress puts 78.4% ROM save first.
  get("catalogSort").value = "progress";
  get("catalogSort").onchange();
  assert.ok(
    get("catalogList").innerHTML.indexOf("Sample ROM Save") < get("catalogList").innerHTML.indexOf("Sample Decomp"),
    "progress sort orders highest match_percent first",
  );

  // Filter by console ("n64") shows only the ROM save; clicking routes to openRestore(repo_url).
  get("catalogPlatform").value = "n64";
  get("catalogPlatform").onchange();
  assert.equal(get("catalogList")._cards.length, 1);
  get("catalogList")._cards[0].onclick();
  assert.equal(ctx.S.dialogKind, "restore", "rom_save card opens Restore dialog");
  assert.equal(get("rsSource").value, "https://github.com/example/sample-rom-save");
  assert.equal(get("rsGame").focused, true, "openRestore(prefillSource) focuses the game path input");

  // Search filter ("stale") finds the project-mode entry; clicking opens fork dialog without forcing platform.
  get("catalogPlatform").value = "";
  get("catalogSearch").value = "stale";
  get("catalogSearch").oninput();
  assert.equal(get("catalogList")._cards.length, 1);
  get("catalogList")._cards[0].onclick();
  assert.equal(get("repoUrl").value, "https://github.com/example/sample-decomp");
  await get("forkGo").onclick();
  const forkCall = apiCalls.find((c) => c.url === "/api/fork");
  assert.ok(forkCall, "clicking Fork it posts /api/fork");
  assert.equal(forkCall.opts.body.repo, "https://github.com/example/sample-decomp");
  assert.equal(forkCall.opts.body.platform, "", "community card must leave platform empty for detect_platform()");

  // 4. Showcase settings panel: load info, save config, publish progress, clear token.
  await ctx.loadShowcaseInfo();
  assert.equal(get("showcaseSubmitBtn").href, "https://decompdecomp.xyz/projects?title=Sample+ROM#submit");
  assert.equal(get("showcaseClearToken").hidden, true);
  assert.equal(get("showcasePublishBtn").disabled, false);

  get("showcaseSlug").value = "sample-rom";
  get("showcaseToken").value = "sc_live_token_123456";
  get("showcaseAutoPublish").checked = true;
  get("showcaseIncludeModels").checked = true;
  await get("showcaseSaveBtn").onclick();
  const cfgCall = apiCalls.find((c) => c.url === "/api/showcase/config");
  assert.ok(cfgCall, "Save posts /api/showcase/config");
  assert.equal(cfgCall.opts.body.showcase_slug, "sample-rom");
  assert.equal(cfgCall.opts.body.token, "sc_live_token_123456");
  assert.equal(cfgCall.opts.body.auto_publish, true);
  assert.equal(cfgCall.opts.body.include_models, true);
  assert.equal(get("showcaseToken").value, "", "token input cleared after saving");
  assert.match(get("showcaseToken").placeholder, /sc_live_…/);
  assert.equal(get("showcaseClearToken").hidden, false);

  await get("showcasePublishBtn").onclick();
  const pubCall = apiCalls.find((c) => c.url === "/api/showcase/publish");
  assert.ok(pubCall, "Publish posts /api/showcase/publish");
  assert.match(get("showcaseStatus").innerHTML, /50%/);
  assert.match(get("showcaseStatus").innerHTML, /https:\/\/decompdecomp\.xyz\/projects\/sample-rom/);
  assert.match(get("showcaseStatus").innerHTML, /https:\/\/decompdecomp\.xyz\/badge\/sample-rom\.svg/);
  assert.ok(workCalls.every((w) => w.finished), "every beginWork() cleaned up in finally");

  await get("showcaseClearToken").onclick();
  assert.equal(get("showcaseClearToken").hidden, true);
  assert.equal(get("showcaseAutoPublish").checked, false);

  console.log("gui_site_config: ok");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
