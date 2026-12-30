"use strict";  // each script is strict on its own (see base.js)
/* ------------------------------------------------------------------ home */
let picked = null;
let consentPack = "";
const importWatchers = new Map();  // jid -> { id, kind, title, heading, name, started, job, cancelling, polling }
let uploadingImport = null;        // { title, name, started } while uploading before { job } returns
let failedImportId = null;         // jid currently shown in #dropError (dismissed via #errBack)
let dropDetached = false;          // user chose "Import another file" while an import runs in the sidebar
let busyTimer = null;              // single 1s interval updating #busyTime while #dropBusy is shown
let attachToken = 0;               // guards async showImportJob/attachImportJob fetches against rapid navigation

const SITE_NOTICE_KEY = "decomp-site-notice-dismissed";
/* Optional live announcement from decompdecomp.xyz (/api/app-config), dismissible per announcement id. */
function renderSiteNotice() {
  const box = $("siteNotice");
  if (!box) return;
  const ann = S.st && S.st.site_announcement;
  if (!ann || !ann.message) { box.hidden = true; return; }
  const key = `${ann.id || 0}:${ann.message}`;
  try { if (localStorage.getItem(SITE_NOTICE_KEY) === key) { box.hidden = true; return; } } catch { /* storage off */ }
  const toneClass = ann.tone === "warning" ? "bad" : ann.tone === "info" ? "info" : "highlight";
  box.className = `notice ${toneClass}`;
  box.hidden = false;
  const link = ann.link_url && /^https:\/\//i.test(ann.link_url)
    ? ` <a href="${esc(ann.link_url)}" target="_blank" rel="noopener">${esc(ann.link_label || "Details")} →</a>`
    : "";
  setHtml(box, `<span>${esc(ann.message)}${link}</span>
    <button class="ghost small-btn" type="button" id="siteNoticeOk">Dismiss</button>`);
  $("siteNoticeOk").onclick = () => {
    box.hidden = true;
    try { localStorage.setItem(SITE_NOTICE_KEY, key); } catch { /* storage off */ }
  };
}

/* Once, after this version's first start: the old `decomp mcp` entries it took out of the agents' settings
   (app/cleanup.py), each a sentence from the app, until the user dismisses them. Those entries started decompdecomp
   again whenever it was closed. */
function renderBridgesNotice() {
  const st = S.st || {}, removed = Array.isArray(st.bridges_removed) ? st.bridges_removed : [];
  const box = $("bridgesNotice");
  box.hidden = !removed.length || !!(st.settings && st.settings.bridges_removed_seen);
  if (box.hidden) return;
  setHtml(box, `<span><b>decompdecomp removed its old connection from your agents.</b> It isn't needed any more: helpers get
    what they need from the app itself.<ul class="small">${removed.map((s) => `<li>${esc(s)}</li>`).join("")}</ul></span>
    <button class="ghost small-btn" type="button" id="bridgesOk">Dismiss</button>`);
  $("bridgesOk").onclick = async () => {
    box.hidden = true;
    try { S.st.settings = await api("/api/settings", { method: "POST", body: { bridges_removed_seen: true } }); } catch { /* it shows again next time */ }
  };
}

function renderHomeCards(projects) {
  const box = $("projects");
  box.innerHTML = "";
  $("recent").hidden = !projects.length;
  $("home").classList.toggle("returning", projects.length > 0);  // your projects first once you have some
  // hundreds of games: the cards go in at once, and their meters are set in one frame, not one frame per card
  const cards = [], meters = [];
  for (const p of projects) {
    const pct = codePct(p);
    if (p.missing) {
      const card = document.createElement("article");
      card.className = "card missing";
      card.innerHTML = missingProjectHtml(p);
      card.querySelector("[data-remove-project]").onclick = () => removeMissingProject(p);
      cards.push(card);
      continue;
    }
    const a = document.createElement("a");
    a.className = "card";
    a.href = `#/p/${p.slug}`;
    if (p.broken) {
      a.innerHTML = `<div class="cc-top"><span class="plat">?</span></div><div><h4>${esc(p.title)}</h4>
        <p class="meta err-text">Can't be opened: ${esc(p.broken)}</p></div>`;
      cards.push(a);
      continue;
    }
    const meta = p.kind === "fork"
      ? `${p.origin === "scratch" ? "from scratch" : "public decomp"}${p.version ? " · " + esc(p.version) : ""}${p.ready ? "" : " · needs setup"}`
      : `${esc(p.rom?.game_code || "")}${p.rom?.region ? " · " + esc(p.rom.region) : ""} · ${esc(p.compiler?.name || "")}`;
    if (p.progress_error) a.title = p.progress_error;
    a.innerHTML = `<div class="cc-top"><span class="plat">${esc(p.platform_name || "?")}</span><span class="grow"></span><span class="meta">${esc(since(p.last_activity))}</span><span class="swatch pc-${colourOf(p.slug)}" aria-hidden="true"></span></div>
      <div><h4>${esc(p.title)}</h4><p class="meta ${p.progress_error ? "err-text" : ""}">${p.progress_error ? "Progress needs attention: " + esc(p.progress_error) : meta}</p></div>
      <div class="meter"><i></i></div><p class="meta"><b>${pctNum(pct)}%</b> of code · ${(p.matched || 0).toLocaleString()} / ${cFunctions(p).toLocaleString()} functions</p>`;
    cards.push(a);
    meters.push([a, pct]);
  }
  box.append(...cards);
  requestAnimationFrame(() => { for (const [a, pct] of meters) a.querySelector(".meter i").style.width = pct + "%"; });
}

async function loadHomeProjects() {
  loadState().catch(() => {});  // the version and the compiler lists: the projects don't wait for them
  try {
    const got = await api("/api/projects?since=");
    if (Array.isArray(got)) S.projects = got;
    else {
      S.projects = got.projects || [];
      if (Array.isArray(got.importing)) S.importing = got.importing;
    }
  } catch { /* keep S.projects and S.importing */ }
  if (!(S.importing || []).some((p) => p.kind === "import" && p.state === "running")) dropDetached = false;
  renderNav();
  renderHomeCards(S.projects || []);
}

async function showHome() {
  show("home");
  if (uploadingImport) {
    $("dropIdle").hidden = true;
    $("dropPicked").hidden = true;
    $("dropError").hidden = true;
    $("dropBusy").hidden = false;
    startBusyTimer();
  } else if (S.focusedImport) {
    const watcher = importWatchers.get(S.focusedImport);
    if (watcher && watcher.polling) renderBusyImport(watcher);
    else if (failedImportId === S.focusedImport) {
      $("dropIdle").hidden = true;
      $("dropPicked").hidden = true;
      $("dropBusy").hidden = true;
      $("dropError").hidden = false;
    } else {
      attachImportJob(S.focusedImport);
    }
  } else if (!picked) {
    resetDrop();
  }
  await loadHomeProjects();
  if (!uploadingImport && !picked && !S.focusedImport && !dropDetached && !$("home").hidden
      && (location.hash === "" || location.hash === "#/")) {
    const running = (S.importing || []).find((p) => p.kind === "import" && p.state === "running");
    if (running) attachImportJob(running.id);
  }
}

/* A project whose folder was deleted from the computer: its database records can still be removed here. */
function missingProjectHtml(p) {
  return `<div class="cc-top"><span class="plat">${esc(p.platform_short || p.platform_name || "?")}</span><span class="grow"></span><span class="swatch pc-${colourOf(p.slug)}" aria-hidden="true"></span></div>
    <div><h4>${esc(p.title)}</h4><p class="meta err-text">${esc(p.missing)}</p></div>
    <div class="row"><button class="ghost small-btn" type="button" data-remove-project="${esc(p.slug)}">Remove project…</button></div>`;
}

function removeMissingProject(p) {
  dialog("Remove project", `<p>Remove <b>${esc(p.title)}</b> from decompdecomp? Its folder is missing, so only decompdecomp's records of it (its matches and notes) are deleted.</p>
    <p class="muted small">${esc(p.missing || "")}</p>
    <div class="row"><button class="primary" id="rmMissingGo" type="button">Remove</button><button class="ghost" data-close type="button">Cancel</button></div>`);
  $("rmMissingGo").onclick = async () => {
    try {
      await api("/api/delete", { method: "POST", body: { slug: p.slug } });
      closeDialog();
      await showHome();
      loadNav();
      toast("Project removed from decompdecomp.");
    } catch (e) { toast(esc(e.message), "err"); }
  };
}

function resetDrop() {
  picked = null;
  consentPack = "";
  failedImportId = null;
  stopBusyTimer();
  $("dropIdle").hidden = false;
  $("dropPicked").hidden = true;
  $("dropBusy").hidden = true;
  $("dropError").hidden = true;
  if ($("impWork")) $("impWork").hidden = true;
  if ($("impUp")) $("impUp").hidden = true;
  if ($("busyCancel")) { $("busyCancel").hidden = true; $("busyCancel").disabled = false; $("busyCancel").textContent = "Cancel import"; }
  if ($("busyOther")) $("busyOther").hidden = true;
  $("own").checked = false;
  $("analyse").disabled = true;
  $("file").value = "";
}

const drop = $("drop");
drop.addEventListener("click", (e) => { if (!$("dropIdle").hidden && !e.target.closest("button")) $("file").click(); });
drop.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && !$("dropIdle").hidden && e.target === drop) { e.preventDefault(); $("file").click(); } });
drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => {
  e.preventDefault(); drop.classList.remove("over");
  // a folder doesn't come through the browser: the path dialog reads it where it is (a PC game's .exe and its DLLs, or
  // the one game file in it: consoles.game_in)
  if (e.dataTransfer.items?.[0]?.webkitGetAsEntry?.()?.isDirectory) return askPath("That's a folder: give its path here, and decompdecomp reads the game from it where it is.");
  pickFiles(e.dataTransfer.files);
});
$("file").addEventListener("change", () => pickFiles($("file").files));
/* A game with its PC debug symbols or PS4 function map. */
const DEBUG_FILE = /\.(pdb|map)$|(?:^|\.)functions\.jsonl$/i;
function pickFiles(list) {
  const files = [...list], debug = files.filter((f) => DEBUG_FILE.test(f.name));
  const game = files.find((f) => !debug.includes(f)) || files[0];
  if (game) pickFile(game, debug.filter((f) => f !== game));
}
$("own").addEventListener("change", updateAnalyse);
$("cancelPick").onclick = resetDrop;

/* Read the header in the browser so the user sees what they picked before anything happens. */
function parseRom(buf) {
  const b = new Uint8Array(buf);
  const magic = [b[0], b[1], b[2], b[3]].map((x) => x.toString(16).padStart(2, "0")).join("");
  const order = { "80371240": "z64", "37804012": "v64", "40123780": "n64" }[magic];
  if (!order) throw new Error("This doesn't look like an N64 ROM (.z64, .n64 or .v64).");
  const z = new Uint8Array(Math.min(b.length, 0x101000));
  for (let i = 0; i < z.length; i += 4) {
    const w = order === "z64" ? [b[i], b[i + 1], b[i + 2], b[i + 3]] : order === "v64" ? [b[i + 1], b[i], b[i + 3], b[i + 2]] : [b[i + 3], b[i + 2], b[i + 1], b[i]];
    z.set(w, i);
  }
  const text = (from, to) => Array.from(z.slice(from, to)).map((c) => (c >= 32 && c < 127 ? String.fromCharCode(c) : "")).join("").trim();
  const dv = new DataView(z.buffer);
  let jumps = 0, branches = 0;
  for (let i = 0x1000; i + 4 <= z.length; i += 4) {
    const w = dv.getUint32(i);
    if (w >>> 26 === 2) jumps++;
    else if ((w & 0xffff0000) >>> 0 === 0x10000000) branches++;
  }
  const regions = { E: "North America", J: "Japan", P: "Europe", D: "Germany", F: "France", U: "Australia", I: "Italy", S: "Spain", A: "All regions", X: "Europe", Y: "Europe" };
  const code = text(0x3b, 0x3f);
  return {
    title: text(0x20, 0x34) || "Untitled", code, region: regions[code[3]] || "Unknown",
    size: b.length, order, entry: dv.getUint32(8), compiler: branches > jumps ? "IDO" : "KMC",
  };
}

/* Whether the import offers a compiler for what was dropped: only those for the program's processor (a 32-bit PC
   game's, never the 64-bit compiler, whose code can't match it; Compiler.target). The import refuses another all the
   same (scratch.create). */
const compilerFits = (info, compiler) => !info?.target || !compiler.target || compiler.target === info.target;

/* What the user dropped, from its first bytes (nothing is uploaded until they confirm). */
const platformName = (p) => ({ gcwii: "GameCube or Wii", playstation: "PlayStation 1, 2 or PSP" }[p] || consoleOf(p)?.name || "");
/* What installing a console's proprietary compiler pack (its first pack) means, and how its compiler is picked. */
const CW_PACK = {
  mwcc: { title: "CodeWarrior", text: "Install CodeWarrior, the compilers GameCube and Wii games were built with (about 80 MB). It's proprietary software, kept by the decomp community: only if you accept that.",
    note: "Not sure? Keep the default; you can change it later in configure.py if functions don't match." },
  msvc: { title: "Visual C++", text: "Install Visual C++ 6.0, .NET 2002 (7.0) and .NET 2003 (7.1), the compilers most PC games of 1998-2005 were built with (about 50 MB). It's proprietary software, kept by the decomp community: only if you accept that.",
    note: "decompdecomp reads which Visual C++ built the game from the program itself when it can; you can change it later in tools/configure.py. The functions are found by Ghidra (installed once, 540 MB, needs Java 21+)." },
  msvc2015: { title: "Visual C++ 2017 (14.16)",
    text: "Install Visual C++ 2017 (14.16) and its Windows 10 SDK, the compiler PC games of 2015-2019 were built with (about "
      + "220 MB): this game's program says it builds with it. It's proprietary software, kept by the decomp "
      + "community: only if you accept that. On Linux and macOS it runs through wine, which you install.",
    note: "decompdecomp reads which Visual C++ built the game from the program itself (a version it doesn't have yet "
      + "builds with the nearest it has, and the import says so); you can change it later in tools/configure.py. The "
      + "functions are found by Ghidra (installed once, 540 MB, needs Java 21+); a 64-bit program lists its own, and "
      + "Ghidra names them." },
  msvc2005: { title: "Visual C++ 2005 (8.0) to 2010 (10.0)", text: "Install Visual C++ 2005 (8.0), 2008 (9.0) and 2010 (10.0), the compilers PC games of 2005-2012 were built with (about 600 MB): this game's program says it's one of them. It's proprietary software, kept by the decomp community: only if you accept that.",
    note: "decompdecomp reads which Visual C++ built the game from the program itself; you can change it later in tools/configure.py. The functions are found by Ghidra (installed once, 540 MB, needs Java 21+)." },
  mwccarm: { title: "CodeWarrior for DS", text: "Install CodeWarrior for DS, the 24 compiler versions DS games were built with (about 50 MB). It's proprietary software, kept by the decomp community: only if you accept that.",
    note: "Not sure? Keep the default. Games mix versions: a file the game built with another one gets it later, when a helper finds the version its functions match with." },
};
// a pack not written up above (a newer Visual C++'s): its toolchain's own name and description say what it is
const cwPack = (id) => CW_PACK[id] || ((tc) => ({ title: tc?.name || id, note: CW_PACK.msvc2015.note,
  text: `Install ${tc?.name || id}: ${tc?.description || ""} It's proprietary software, kept by the decomp community: `
    + "only if you accept that." }))((S.st?.toolchains || []).find((t) => t.id === id));
const proprietaryPack = (id) => id && (CW_PACK[id] || (S.st?.toolchains || []).some((t) => t.id === id && t.license === "proprietary")) ? id : "";
// the pack the game's program asks for (a PC game's Visual C++: pcPack), else its console's first
const packOf = (info) => {
  const id = info?.pack !== undefined ? info.pack : consoleOf(info?.platform)?.packs[0];
  return proprietaryPack(id);
};
const chosenCompiler = (info) => {
  const row = $("compilerRow"), pick = $("compilerPick");
  const tc = row && !row.hidden && pick ? pick.value : "";
  if (!tc) return null;
  const shown = info?.platform === "gcwii" ? [consoleOf("gc"), consoleOf("wii")].filter(Boolean) : [consoleOf(info?.platform)].filter(Boolean);
  return shown.flatMap((c) => c.compilers || []).find((c) => c.id === tc) || null;
};
// the pack the currently chosen compiler needs ("" for a user's own kit copy), else the program's pack
function selectedPack(info) {
  const chosen = chosenCompiler(info);
  if (chosen && chosen.pack !== undefined && chosen.pack !== null) return chosen.pack === "" ? "" : proprietaryPack(chosen.pack);
  return packOf(info);
}

/* Which Visual C++ built a Windows program, from the head bytes the drop has read: scratch.describe in short. The
   pack that version builds with is the server's (the PC console's pack_by_version, its 2015-and-newer builds'
   vc14_builds), so a new pack needs nothing here. A game of 2005-2010 was offered the 6.0-7.1 pack, and its
   import then asked for 2005-2010's. Its Rich header
   counts the files each tool built (product id << 16 | build, XORed with its key): the compiler whose build is also
   the linker's built the game's own code, else the version that built the most files; without a Rich header, the
   linker's version says. (tests/test_gui.py keeps these ids scratch.RICH_COMPILERS' and RICH_LINKERS'.) */
const RICH_COMPILERS = {  // version -> its compilers' product ids (whole-program ones too), as [from, to) ranges
  "6.0": [[0x0a, 0x0c], [0x15, 0x19], [0x23, 0x25], [0x30, 0x36]], "7.0": [[0x1c, 0x1e], [0x39, 0x3b], [0x2b, 0x2d], [0x41, 0x45]],
  "7.1": [[0x4c, 0x56], [0x5f, 0x69]], "8.0": [[0x6d, 0x77], [0x82, 0x83]], "9.0": [[0x83, 0x87], [0x89, 0x90]],
  "10.0": [[0xaa, 0xac], [0xbc, 0xbe], [0xae, 0xb5], [0xc0, 0xc7]], "11.0": [[0xce, 0xd0], [0xd2, 0xd9]],
  "12.0": [[0xe0, 0xe2], [0xf2, 0xf4], [0xe4, 0xeb], [0xf6, 0xfd]], "14": [[0x104, 0x106], [0x108, 0x10f]],
};
const RICH_LINKERS = [0x04, 0x13, 0x1e, 0x20, 0x25, 0x28, 0x3c, 0x3d, 0x47, 0x56, 0x5a, 0x78, 0x91, 0x9d, 0xba, 0xcc,
  0xde, 0xf0, 0x102];
function pcVersion(head, pe) {  // [version, build]; the build is null when only the linker's version says
  const pc = consoleOf("pc") || {};
  const word = (at) => new DataView(head.buffer).getUint32(at, true);
  const find = (bytes, from, to, back) => {
    for (let at = back ? to - 4 : from; back ? at >= from : at <= to - 4; at += back ? -1 : 1)
      if (bytes.every((b, i) => head[at + i] === b)) return at;
    return -1;
  };
  const end = find([0x52, 0x69, 0x63, 0x68], 0x80, pe, false);  // "Rich", then its key
  const start = end > 0 ? find([..."DanS"].map((c, i) => c.charCodeAt(0) ^ head[end + 4 + i]), 0, end, true) : -1;
  const files = new Map(), linkers = new Set();  // "version build" -> files it compiled; the linkers' builds
  for (let at = start + 16; start >= 0 && at + 8 <= end; at += 8) {
    const comp = (word(at) ^ word(end + 4)) >>> 0, count = (word(at + 4) ^ word(end + 4)) >>> 0;
    const product = comp >>> 16, build = comp & 0xffff;
    if (RICH_LINKERS.includes(product)) linkers.add(build);
    let version = Object.keys(RICH_COMPILERS)
      .find((v) => RICH_COMPILERS[v].some(([lo, hi]) => product >= lo && product < hi));
    // 2015 and newer share ids: their builds say which
    if (version === "14") version = (pc.vc14_builds || []).find(([first]) => build >= first)?.[1] || "14.0";
    if (version) files.set(`${version} ${build}`, (files.get(`${version} ${build}`) || 0) + count);
  }
  const most = (counts) => [...counts].reduce((best, kv) => (kv[1] > best[1] ? kv : best))[0];
  if (!files.size) {  // the linker's version: 6.0, 7.10, 8.0, 14.16... (4.x's is 3.0 to 4.2)
    const major = head[pe + 24 + 2], minor = head[pe + 24 + 3];
    return [major === 3 ? "4.0" : major === 4 ? `4.${Math.min(Math.floor(minor / 10), 2)}` : major === 6 ? "6.0"
      : major === 7 ? (minor >= 10 ? "7.1" : "7.0") : `${major}.${major === 14 ? Math.floor(minor / 10) : 0}`, null];
  }
  const linked = [...files].filter(([k]) => linkers.has(+k.split(" ")[1]));
  if (linked.length) {
    const [version, build] = most(linked).split(" ");
    return [version, +build];
  }
  const byVersion = new Map();
  for (const [k, n] of files) byVersion.set(k.split(" ")[0], (byVersion.get(k.split(" ")[0]) || 0) + n);
  const version = most(byVersion);  // its newest build that compiled a tenth of its files (scratch.MAIN_BUILD_SHARE)
  return [version, Math.max(...[...files].filter(([k, n]) => k.split(" ")[0] === version && n * 10 >= byVersion.get(version))
    .map(([k]) => +k.split(" ")[1]))];
}
function pcPack(version) {
  const packs = consoleOf("pc")?.pack_by_version || {};
  return packs[version] ?? (packs[""] || "msvc");
}
const MB = (n) => (n < 1048576 ? `${Math.max(1, Math.round(n / 1024))} KiB` : `${(n / 1048576).toFixed(n < 10485760 ? 1 : 0)} MiB`);

/* A DS ROM (consoles/nds/scratch.is_nds): the header's own CRC-16 is right and the ARM9 program sits in main RAM. */
function isNds(head, dv) {
  if (head.length < 0x200) return false;
  let crc = 0xffff;
  for (let i = 0; i < 0x15e; i++) {
    crc ^= head[i];
    for (let b = 0; b < 8; b++) crc = crc & 1 ? (crc >>> 1) ^ 0xa001 : crc >>> 1;
  }
  const off = dv.getUint32(0x20, true), entry = dv.getUint32(0x24, true), ram = dv.getUint32(0x28, true), size = dv.getUint32(0x2c, true);
  return crc === dv.getUint16(0x15e, true) && off >= 0x200 && ram >= 0x02000000 && ram < 0x02400000 && entry >= ram && entry < ram + size;
}

/* A .cso (a compressed UMD or PlayStation disc; a .zso is its LZ4 kind): its CISO header starts with its own size
   (0x18, or 0 from older tools) where a GameCube or Wii CISO has its block size, 2 MiB by default
   (consoles/ps2/cso.py and consoles/gc_wii/scratch.py tell them apart the same way). */
const PSP_CISO_HEADER_SIZES = [0, 0x18];
const isPspCiso = (head, magic = "CISO") => head.length >= 8 && String.fromCharCode(...head.slice(0, 4)) === magic
  && PSP_CISO_HEADER_SIZES.includes(new DataView(head.buffer).getUint32(4, true));
// a PSP's ELF: a PRX module by its type, or a program whose flags name the Allegrex (a PS2's name the R5900)
const ELF_TYPE_PSP_PRX = 0xffa0, ELF_MACH_BITS = 0x00ff0000, ELF_MACH_ALLEGREX = 0x00a20000;
// a GBA cartridge: an ARM `b` at 0, the fixed 0x96 at 0xB2, and the header's complement checksum at 0xBD
function isGbaHead(head) {
  if (head.length < 0xc0 || head[0xb2] !== 0x96 || head[3] !== 0xea) return false;
  let sum = 0x19;
  for (let i = 0xa0; i < 0xbd; i++) sum += head[i];
  return ((-sum) & 0xff) === head[0xbd];
}

/* An original Xbox program (XBE): "XBEH", and a base address on a 4 KiB boundary at 0x104. */
function isXbe(head, dv) {
  return head.length >= 0x178 && dv.getUint32(0, true) === 0x48454258 && dv.getUint32(0x104, true) % 0x1000 === 0;
}

/* An Xbox disc image (XDVDFS): its descriptor is at 64 KiB in an XISO, past the video partition in a full dump. A
   full dump starts like a DVD video disc, so this is asked before the other disc checks. */
async function identifyXboxDisc(file) {
  for (const at of [0x10000, 0x18310000]) {
    if (file.size < at + 20) continue;
    if (String.fromCharCode(...new Uint8Array(await file.slice(at, at + 20).arrayBuffer())) === "MICROSOFT*XBOX*MEDIA")
      return { title: file.name.replace(/\.[^.]*$/, ""), size: file.size, platform: "xbox", order: "Xbox disc image" };
  }
  return null;
}

function identifyHead(head, file) {
  const dv = new DataView(head.buffer);
  const text = (a, b) => String.fromCharCode(...head.slice(a, b));
  const ascii = (a, b) => text(a, b).split("\0")[0].replace(/[^\x20-\x7e]/g, "").trim();
  const stem = file.name.replace(/\.[^.]*$/, "");
  const base = { title: stem, size: file.size };
  const pe = text(0, 2) === "MZ" && head.length >= 0x40 ? dv.getUint32(0x3c, true) : 0;
  if (isNds(head, dv)) return { ...base, platform: "nds", order: "DS ROM", code: ascii(12, 16), title: ascii(0, 12) || stem, entry: dv.getUint32(0x24, true) };
  if (isGbaHead(head)) return { ...base, platform: "gba", order: "GBA ROM", code: ascii(0xac, 0xb0), title: ascii(0xa0, 0xac) || stem, entry: dv.getUint32(0, true) };
  // a 32-bit x86 Windows program (PE32) or a 64-bit x64 one (PE32+, its image base 8 bytes at 24 of its optional
  // header): every 64-bit game builds with 2017's 64-bit compiler, the packs' only one (the server says which pack)
  const machine = pe && pe + 0x40 <= head.length && text(pe, pe + 4) === "PE\0\0" ? dv.getUint16(pe + 4, true) : 0;
  const pe32 = machine === 0x14c && dv.getUint16(pe + 24, true) === 0x10b;
  const pe64 = machine === 0x8664 && dv.getUint16(pe + 24, true) === 0x20b;
  if (pe32 || pe64) {
    const imageBase = pe64 ? dv.getUint32(pe + 52, true) * 2 ** 32 + dv.getUint32(pe + 48, true)
      : dv.getUint32(pe + 52, true);
    const dll = (dv.getUint16(pe + 22, true) & 0x2000) !== 0;  // (its header says so, whatever the file's name)
    const [version, build] = pcVersion(head, pe), target = pe64 ? "x64" : "x86";
    // it builds with a copy of the user's own, unless the packs have its exact build (scratch.own_copy)
    const own = !!consoleOf("pc")?.own_versions?.[target]?.includes(version)
      && !(consoleOf("pc").pack_builds?.[target] || []).some(([v, b]) => v === version && b === build);
    return { ...base, platform: "win32", order: `${pe64 ? "64-bit " : ""}Windows program (${dll ? ".dll" : ".exe"})`, dll,
      entry: dv.getUint32(pe + 40, true) ? imageBase + dv.getUint32(pe + 40, true) : null,  // (a DLL can have none)
      pack: own ? "" : pe64 ? consoleOf("pc")?.pack_x64 || "msvc2015" : pcPack(version), target, own };
  }
  if (text(0, 4) === "XEX2") return { ...base, platform: "xbox360", order: "Xbox 360 program (XEX)" };
  if (["LIVE", "PIRS"].includes(text(0, 4))) return { ...base, platform: "xbox360", order: "Xbox 360 package" };
  if (isXbe(head, dv)) return { ...base, platform: "xbox", order: "Xbox program (XBE)" };
  if (head.length >= 64 && text(0, 4) === "\x7fELF" && head[4] === 2 && head[5] === 1
      && [0xfe10, 0xfe04].includes(dv.getUint16(16, true)) && dv.getUint16(18, true) === 62)
    return { ...base, platform: "ps4", order: "decrypted Orbis ELF", entry: Number(dv.getBigUint64(24, true)) };
  if (text(0, 8) === "PS-X EXE") return { ...base, platform: "ps", order: "PS-X EXE program", entry: dv.getUint32(0x10, true) };
  // a PSP's UMD image names its system in the volume descriptor ("PSP GAME"); which other PlayStation a disc is
  // for, its SYSTEM.CNF says (the server reads it, and a CHD's too, which the browser can't look into)
  if (text(0x8001, 0x8006) === "CD001" && ascii(0x8008, 0x8028) === "PSP GAME") return { ...base, platform: "psp", order: "UMD disc image" };
  if (text(0x8001, 0x8006) === "CD001" || text(0x9319, 0x931e) === "CD001" || text(0x9311, 0x9316) === "CD001") return { ...base, platform: "playstation", order: "disc image" };
  if (text(0, 8) === "MComprHD") return { ...base, platform: "playstation", order: "CHD disc image" };
  // which PlayStation's disc a CSO holds is inside its compressed blocks: the server reads them
  if (isPspCiso(head)) return { ...base, platform: "playstation", order: "CSO disc image" };
  if (text(0, 4) === "\x7fELF" && head[5] === 1 && dv.getUint16(18, true) === 8) {
    const prx = dv.getUint16(16, true) === ELF_TYPE_PSP_PRX, psp = prx || (dv.getUint32(36, true) & ELF_MACH_BITS) === ELF_MACH_ALLEGREX;
    return { ...base, platform: psp ? "psp" : "ps2", order: prx ? "PRX module" : "ELF program", entry: dv.getUint32(24, true) };
  }
  // a PS3's program: a big-endian ELF64 executable for the 64-bit PowerPC (a retail EBOOT.BIN is a SELF: notSupported says so)
  if (text(0, 4) === "\x7fELF" && head[4] === 2 && head[5] === 2 && head.length >= 0x20 && dv.getUint16(16) === 2 && dv.getUint16(18) === 21)
    return { ...base, platform: "ps3", order: "ELF program", entry: Number(dv.getBigUint64(24)) };
  if (head.length > 0x60 && dv.getUint32(0x1c) === 0xc2339f3d) return { ...base, platform: "gc", order: "disc image", code: ascii(0, 6), title: ascii(0x20, 0x80) || stem };
  if (head.length > 0x60 && dv.getUint32(0x18) === 0x5d1c9ea3) return { ...base, platform: "wii", order: "disc image", code: ascii(0, 6), title: ascii(0x20, 0x80) || stem };
  const packed = { "RVZ\x01": "RVZ", "WIA\x01": "WIA", WBFS: "WBFS", CISO: "CISO" }[text(0, 4)] || (dv.getUint32(0, true) === 0xb10bc001 ? "GCZ" : null);
  if (packed) return { ...base, platform: "gcwii", order: `${packed} disc image` };
  if (head.length >= 0x100) {  // a DOL: section offsets, addresses and sizes that make sense, entry in RAM
    const entry = dv.getUint32(0xe0);
    let used = 0, ok = entry >= 0x80000000 && entry < 0x81800000;
    for (let i = 0; i < 18 && ok; i++) {
      const off = dv.getUint32(i * 4), addr = dv.getUint32(72 + i * 4), size = dv.getUint32(144 + i * 4);
      if (!size) continue;
      used++;
      ok = off >= 0x100 && off + size <= file.size && addr >= 0x80000000 && addr < 0x81800000;
    }
    if (ok && used) return { ...base, platform: "gc", order: "program (DOL)", entry };
  }
  return null;
}

/* Files people try that decompdecomp can't start from: say what they are and why, not just "no". */
function notSupported(head, file) {
  const text = (a, b) => String.fromCharCode(...head.slice(a, b));
  const ext = (file.name.match(/\.([^.]+)$/) || [])[1]?.toLowerCase() || "";
  if (text(0, 2) === "MZ") {  // (a 32-bit x86 or 64-bit x64 one is identifyHead's): which machine, from its PE header
    const dv = new DataView(head.buffer), pe = head.length >= 0x40 ? dv.getUint32(0x3c, true) : 0;
    const machine = pe && pe + 6 <= head.length && text(pe, pe + 4) === "PE\0\0" ? dv.getUint16(pe + 4, true) : 0;
    if (machine === 0x14c || machine === 0x8664) {
      return "That Windows program's header is damaged: its optional header isn't a 32-bit or 64-bit program's. "
        + "Try a clean copy of the game's .exe or .dll.";
    }
    if (machine) {
      return "That Windows program isn't for an x86 processor (it's for ARM or another one). decompdecomp starts PC "
        + "games from their 32-bit or 64-bit x86 .exe or .dll.";
    }
    return "That's a DOS program, not a Windows one. decompdecomp starts PC games from their 32-bit or 64-bit "
      + "Windows .exe or .dll.";
  }
  if (ext === "nds") return "That doesn't look like a DS ROM: its header's checksum is wrong. Try a clean dump of your cartridge.";
  if (ext === "gba") return "That doesn't look like a Game Boy Advance ROM: its header's branch, fixed 0x96 byte or checksum is wrong. Try a clean dump of your cartridge.";
  if (["nsp", "xci", "nso", "nro", "nca"].includes(ext) || text(0, 4) === "NSO0" || text(0, 4) === "PFS0") return "That's a Nintendo Switch file. Switch games aren't supported yet.";
  if (["sfc", "smc"].includes(ext)) return "That's a Super Nintendo ROM. SNES games were written in assembly, not compiled from C, so there's no C source to match.";
  if (["nes", "gb", "gbc", "md", "gen", "sms", "gg", "pce"].includes(ext)) return "Games for that console were written in assembly, not compiled from C, so there's no C source to match.";
  if (ext === "cue") return "That's the .cue sheet: pick the .bin file next to it (the track with the game's data, usually Track 1).";
  if (["zip", "7z", "rar"].includes(ext)) return "That's an archive: unpack it first, then drop the game file inside.";
  if (ext === "apk") return "Android apps aren't supported yet.";
  if (isPspCiso(head, "ZISO") || ext === "zso") return "That's a ZSO image (LZ4-compressed), which decompdecomp can't read yet: decompress it to .iso first (maxcso --decompress does that), then drop the .iso.";
  if (text(0, 4) === "\0PBP" || ext === "pbp") return "That's a PSP EBOOT.PBP, a container: its program (DATA.PSP inside) is encrypted. Drop the game's UMD image (.iso) instead, or extract and decrypt the program first and drop that (.elf or .prx).";
  if (text(0, 4) === "SCE\0") return "That's a PlayStation 3 SELF (an encrypted EBOOT.BIN). decompdecomp never decrypts games: decrypt your own copy first with your own tools and keys (RPCS3 can do it for a game you installed), then drop the resulting EBOOT.ELF.";
  if (text(0, 4) === "~PSP") return "That's an encrypted PSP program. Decrypt it first and drop the decrypted .elf or .prx, or drop the game's UMD image (.iso).";
  return null;
}
// 1.0.3 rewrote most of the app: every platform is being tested again, and reports are how a platform moves up
const TRY_AND_TELL = `This version is new, so <a href="https://github.com/decompteam/decompdecomp/issues" target="_blank" rel="noopener">tell us how it goes</a> on your game.`;
const NOT_A_GAME = "That isn't a game file decompdecomp can start from scratch (yet). For other platforms, continue a public decomp.";

// A game bigger than this is read where it is, never copied through the window: WebView2's browser process dies on a
// copy that large, which ended the window (#154: a 2 GB disc image). A dropped or picked file carries no path, so the
// user gives one instead (askPath, whose dialog says the same). A PC game's debug files and a PS4 game's function map
// ride the same copy (runImport sends them with the game, and the import cuts them out of the body), so they count
// too. Only the app's own Windows window is WebView2 (pywebview's bridge is chrome.webview): the macOS and Linux
// windows, and `decomp serve`'s browsers, whose dropped file may be on another computer, copy as before.
const COPY_LIMIT = 64 * 1024 * 1024;
const tooBigForWebView2 = (bytes) => Boolean(globalThis.chrome?.webview) && bytes > COPY_LIMIT;

function tooBigToCopy(file, copied, sidecars = 0) {
  resetDrop();
  const what = sidecars ? `${file.name} with the files sent beside it` : file.name;
  return askPath(`${what} comes to ${MB(copied)}: too big to copy through this window, whose browser engine can die on `
    + `a copy that large. Give the game's path below and decompdecomp reads it from where it is, copying nothing.`);
}

async function pickFile(file, extras = []) {
  const head = new Uint8Array(await file.slice(0, 0x9400).arrayBuffer());
  if (tooBigForWebView2(file.size)) {  // (a big archive or other non-game still hears what it is, not "give its path")
    const why = notSupported(head, file);
    return why ? toast(esc(why), "err") : tooBigToCopy(file, file.size);
  }
  // dropped before the page finished loading: the state first, as what the file is needs it (a PC program's pack is
  // the server's table: pcPack), and so do the compiler lists
  if (!S.st) await loadState().catch(() => {});
  let info = await identifyXboxDisc(file).catch(() => null) || identifyHead(head, file), buf = file;
  if (!info) {
    const why = notSupported(head, file);
    if (why || file.size > 64 * 1024 * 1024) return toast(esc(why || NOT_A_GAME), "err");
    buf = await file.arrayBuffer();
    try { info = parseRom(buf); info.platform = "n64"; } catch (e) {
      return toast(esc(NOT_A_GAME), "err");
    }
  }
  // Send only the sidecars this console reads beside its uploaded program. They ride the same copy, so they count
  // towards the copy limit too.
  const sidecars = extras.filter((f) => info.platform === "win32" ? /\.(pdb|map)$/i.test(f.name)
    : info.platform === "ps4" && /(?:^|\.)functions\.jsonl$/i.test(f.name));
  const copied = sidecars.reduce((n, f) => n + f.size, file.size);
  if (tooBigForWebView2(copied)) return tooBigToCopy(file, copied, sidecars.length);
  picked = { buf, info, name: file.name, extras: sidecars };
  $("romFile").textContent = file.name;
  $("romTitle").textContent = info.title;
  const p = info.platform;
  const facts = p === "n64"
    ? [["Game code", info.code || "—"], ["Region", info.region], ["Size", MB(info.size)], ["Format", info.order],
       ["Entry", hex8(info.entry)], ["Looks like", info.compiler === "IDO" ? "IDO" : "GCC (KMC)"]]
    : [["Platform", platformName(p)], ["Format", info.order], ["Size", MB(info.size)],
       info.code ? ["Game ID", info.code] : ["Entry", info.entry != null ? hex8(info.entry) : info.entry === null ? "none" : "from the disc"],
       ["Project", consoleOf(p)?.layout || ""], ...(picked.extras.length ? [["Function maps / debug symbols", picked.extras.map((f) => f.name).join(", ")]] : [])];
  $("romFacts").innerHTML = facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("");
  const level = platformStatus(p);
  const label = platformStatusLabel(p);
  const statusNote = platformStatusNote(p);
  $("romStatus").hidden = !level;
  $("romStatus").className = `plat-status ${level || ""}`;
  const noteSuffix = statusNote ? ` ${esc(statusNote)}` : "";
  $("romStatus").innerHTML = level === "recommended"
    ? `<b>★ ${esc(label || "Recommended")} platform.</b> The most tested path to a full decomp you can port and mod.${noteSuffix} ${TRY_AND_TELL}`
    : level === "supported"
      ? `<b>${esc(label || "Supported")}.</b> ${esc(platformName(p) || "This platform")} is ready to decompile.${noteSuffix}`
      : level === "new"
        ? `<b>${esc(label || "New")}.</b> ${esc(platformName(p) || "This platform")} support was recently added.${noteSuffix} ${TRY_AND_TELL}`
        : `<b>${esc(label || "Beta")}.</b> ${esc(platformName(p) || "This platform")} works, and needs more games tried on it.${noteSuffix} ${TRY_AND_TELL}`;
  if (consoleOf(p)?.games_in_folders && !info.dll) {  // a dropped .exe comes alone: its path brings its DLLs along
    $("romStatus").insertAdjacentHTML("beforeend", ` A dropped file comes alone: for the game's own DLLs too, <button class="link-btn" type="button" id="romByPath">use its path</button> (its folder, or the .exe) instead.`);
    $("romByPath").onclick = (e) => { e.stopPropagation(); resetDrop(); askPath(); };
  }
  setupCompilers(info);
  if (p === "win32") offerCompiler(head);
  S.focusedImport = null;
  $("dropIdle").hidden = true;
  $("dropBusy").hidden = true;
  $("dropError").hidden = true;
  $("dropPicked").hidden = false;
  updateAnalyse();
}

/* The compiler build that made most of a Windows program's C++ (its Rich header), as app/msvc.py reads it. */
function richBuild(head) {
  const dv = new DataView(head.buffer), pe = dv.getUint32(0x3c, true), counts = {};
  let at = -1;
  for (let p = 0x80; p + 8 <= Math.min(pe, head.length); p += 4) if (dv.getUint32(p, true) === 0x68636952) { at = p; break; }
  if (at < 0) return null;
  const key = dv.getUint32(at + 4, true), words = [];
  for (let p = at - 4; p > 0x3c; p -= 4) {
    const w = (dv.getUint32(p, true) ^ key) >>> 0;
    if (w === 0x536e6144) break;
    words.unshift(w);
  }
  for (let i = 3; i + 1 < words.length; i += 2) {
    if ([260, 261].includes(words[i] >>> 16)) counts[words[i] & 0xffff] = (counts[words[i] & 0xffff] || 0) + words[i + 1];
  }
  const best = Object.entries(counts).sort((a, b) => b[1] - a[1])[0];
  return best ? Number(best[0]) : null;
}

/* Says which Visual C++ the picked program needs, with a button to install it or to use the installed one. */
async function offerCompiler(head) {
  const build = richBuild(head);
  if (!build) return;
  const found = await api(`/api/msvc?build=${build}`).catch(() => null);
  if (!found?.toolset || !picked) return;
  compilerLine($("romFacts"), found, "beforeend");
}

/* One line about a toolset (msvc_needed.describe) with its button, put into `box`. */
function compilerLine(box, found, where) {
  box.querySelector(".msvc-line")?.remove();
  const have = found.installed
    ? (found.exact ? "installed" : `installed as build ${found.installed_build}, a different patch`) : "not installed";
  const label = found.installed ? "Use it" : "Install it";
  box.insertAdjacentHTML(where, `<div class="msvc-line"><dt>Built with</dt> <dd>Visual C++ ${esc(found.toolset)} (build ${found.build}): ${have}
    ${found.installed || found.component ? `<button type="button" class="link-btn msvc-go">${label}</button>` : ""}</dd></div>`);
  const go = box.querySelector(".msvc-go");
  if (!go) return;
  go.onclick = async (e) => {
    e.preventDefault(); e.stopPropagation();
    try {
      await api("/api/msvc", { method: "POST", body: { build: found.build, action: found.installed ? "use" : "install" } });
      toast(found.installed ? "Adding your Visual C++ to the app's compilers."
        : "Visual Studio's installer is starting. When it has finished, pick the game again.");
    } catch (err) { toast(esc(err.message), "err"); }
  };
}

function setupCompilers(info) {
  const p = info.platform, select = $("compilerPick"), note = $("compilerNote");
  const con = consoleOf(p) || { mode: "", compilers: [], packs: [], default_compiler: "" };
  $("compilerRow").hidden = false; note.hidden = true; $("mwConsent").hidden = true; $("mwAccept").checked = false; consentPack = "";
  select.onchange = null;
  $("allCompilers").hidden = true;
  // where the import recognises library code: the project covers the game's own code, or the whole program
  $("scopeRow").hidden = !con.sets_aside; $("scopePick").value = "game";
  // the console's own import questions (Console.import_options: Xbox asks about link-time code generation)
  $("importOptions").innerHTML = (con.import_options || []).map((o) => !o.choices.length ? `<div class="row"><label class="field grow"><span>${esc(o.label)}</span><span class="pick-row"><input id="opt-${esc(o.id)}" class="mono" data-option="${esc(o.id)}"><button class="ghost small-btn" type="button" data-pick="file" data-for="opt-${esc(o.id)}" data-title="${esc(o.label)}">File…</button></span></label></div>`
    : `<div class="row"><label class="field grow"><span>${esc(o.label)}</span><select data-option="${esc(o.id)}">${o.choices.map((c) => `<option value="${esc(c.value)}">${esc(c.text)}</option>`).join("")}</select></label></div>`).join("");
  if (con.mode === "rom" || p === "playstation") {
    // every compiler of its console first, so the import's test tries them all (a guess from the program can miss)
    const missing = missingCompilers(p), owned = missing.filter((t) => t.license === "proprietary");
    $("allCompilers").hidden = !missing.length;
    $("allAccept").checked = !owned.length;  // consent to proprietary software is the user's tick, never ours
    $("allText").textContent = `Install the ${plural(missing.length, "missing compiler")} first, so the import tests which one built the game`
      + (owned.length ? `. ${owned.map((t) => t.name).join(" and ")} ${owned.length > 1 ? "are" : "is"} proprietary software, kept by the decomp community: tick this only if you accept that.` : ".");
  }
  if (con.mode === "rom") {
    if (info.order.endsWith("disc image")) {
      $("compilerRow").hidden = true; note.hidden = false;
      note.textContent = "The compiler is picked from the disc's program, then tested on its code. You can change it later.";
    } else fillCompilers(select, info.compiler === "IDO" ? "ido-7.1" : con.default_compiler, con.id);
    return;
  }
  // a project of the community's kind: the compiler versions its build knows (a compressed GameCube or Wii disc: both)
  const shown = p === "gcwii" ? [consoleOf("gc"), consoleOf("wii")].filter(Boolean) : [con];
  const chosen = (c, v) => v.id === c.default_compiler && (p !== "gcwii" || c.id === "gc");
  const options = (c) => c.compilers.filter((v) => compilerFits(info, v))
    .map((v) => `<option value="${esc(v.id)}" ${chosen(c, v) ? "selected" : ""}>${esc(v.name)}</option>`).join("");
  select.innerHTML = shown.map((c) => `<optgroup label="${esc(c.name)}">${options(c)}</optgroup>`).join("")
    + (con.default_compiler ? "" : `<option value="" selected>Let decompdecomp pick (from the program itself)</option>`);
  select.value = con.default_compiler || "";
  select.onchange = () => updatePackConsent(info);
  updatePackConsent(info);
}

function updatePackConsent(info) {
  const con = consoleOf(info?.platform) || {};
  if (!info || con.mode === "rom") return;
  const note = $("compilerNote"), chosen = chosenCompiler(info), pack = selectedPack(info);
  const usingOwn = !pack && (chosen ? chosen.pack === "" : !!info.own);
  note.hidden = false;
  note.textContent = con.import_error || con.import_note || (pack ? cwPack(pack).note
    : usingOwn ? "Uses your own configured compiler copy (nothing is downloaded)."
    : "This project uses its console's compiler. Install it in Compilers & tools before importing.");
  if (!pack || con.import_error) {
    $("mwConsent").hidden = true; $("mwAccept").checked = false; consentPack = "";
    updateAnalyse();
    return;
  }
  $("mwText").textContent = cwPack(pack).text;
  if (consentPack !== pack) { $("mwAccept").checked = false; consentPack = pack; }
  $("mwConsent").hidden = !!(S.st?.toolchains || []).find((t) => t.id === pack && t.installed);
  updateAnalyse();
}

/* The compilers of a game's console this computer doesn't have (every PlayStation's for a disc not read yet: a CHD
   can be a PSP game's too). */
function missingCompilers(p) {
  const cons = p === "playstation" ? ["ps", "ps2", "psp"].map(consoleOf) : [consoleOf(p)];
  const tcs = S.st?.toolchains || [];
  return cons.filter(Boolean).flatMap((c) => c.installable || []).map((id) => tcs.find((t) => t.id === id)).filter((t) => t && !t.installed);
}

function updateAnalyse() {
  const needsConsent = !$("mwConsent").hidden;
  $("analyse").disabled = !!consoleOf(picked?.info?.platform)?.import_error || !$("own").checked || (needsConsent && !$("mwAccept").checked);
}
$("mwAccept").addEventListener("change", updateAnalyse);

/* `only`: the project's own (its overview's compilers: a 32-bit PC game's 32-bit ones, a 64-bit game's 64-bit one). */
function fillCompilers(select, current, platform, only) {
  // the console's compilers
  const own = (consoleOf(platform)?.compilers || []).map((c) => c.id).filter((id) => !only || only.includes(id));
  const tcs = (S.st?.toolchains || []).filter((t) => t.kind === "compiler" && (!own.length || own.includes(t.id)));
  if (own.length && !tcs.length) {  // versions of a compiler pack (DS's CodeWarriors), not toolchains of their own
    select.innerHTML = consoleOf(platform).compilers.filter((c) => own.includes(c.id))
      .map((c) => `<option value="${esc(c.id)}" ${c.id === current ? "selected" : ""}>${esc(c.name)}</option>`)
      .join("");
    return;
  }
  select.innerHTML = tcs.map((t) => {
    const note = !t.supported ? " (not available on this computer)" : t.installed ? "" : t.license === "proprietary" ? " (install in Compilers & tools)" : " (will be installed)";
    return `<option value="${esc(t.id)}" ${t.id === current ? "selected" : ""} ${t.supported ? "" : "disabled"}>${esc(t.name)} · ${esc(t.use)}${note}</option>`;
  }).join("");
}

const IMPORT_HEADING = {
  import: (t) => (t ? `Analysing ${t}…` : "Analysing…"),
  fork: (t) => (t ? `Forking ${t}…` : "Forking project…"),
  restore: (t) => (t ? `Opening ${t}…` : "Opening saved project…"),
  join: (t) => (t ? `Joining ${t}…` : "Joining room…"),
};
function importHeading(kind, title) {
  return (IMPORT_HEADING[kind] || IMPORT_HEADING.import)(title);
}
function lastLogStep(lines) {
  const last = (lines || []).filter((l) => String(l).trim()).pop();
  return last ? String(last).trim().replace(/\s+/g, " ").slice(0, 120) : "starting";
}
function elapsedText(startedSec) {
  if (!startedSec) return "";
  const s = Math.max(0, Math.round(Date.now() / 1000 - startedSec));
  return s >= 3 ? ` · ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : "";
}
function isWatchingImport(jid) {
  if (!jid) return false;
  const h = location.hash || "#/";
  if (h === `#/import/${jid}`) return true;
  return (h === "#/" || h === "") && !$("home").hidden && S.focusedImport === jid;
}
function stopBusyTimer() {
  if (busyTimer) { clearInterval(busyTimer); busyTimer = null; }
  if ($("busyTime")) $("busyTime").textContent = "";
}
function updateBusyTime() {
  const el = $("busyTime");
  if (!el || $("dropBusy").hidden) { stopBusyTimer(); return; }
  if (uploadingImport) { el.textContent = elapsedText(uploadingImport.started); return; }
  const watcher = S.focusedImport && importWatchers.get(S.focusedImport);
  if (watcher && watcher.started) el.textContent = elapsedText(watcher.started);
  else stopBusyTimer();
}
function startBusyTimer() {
  updateBusyTime();
  if (!busyTimer) busyTimer = setInterval(updateBusyTime, 1000);
}
function renderBusyImport(watcher) {
  $("dropIdle").hidden = true;
  $("dropPicked").hidden = true;
  $("dropError").hidden = true;
  $("dropBusy").hidden = false;
  $("busyTitle").textContent = watcher.heading || importHeading(watcher.kind, watcher.title);
  const lines = watcher.job?.log || [];
  $("busyStep").textContent = lastLogStep(lines);
  const logEl = $("jobLog");
  logEl.textContent = lines.join("\n");
  if (logEl._followTail !== false) logEl.scrollTop = logEl.scrollHeight;
  $("impUp").hidden = true;
  $("impWork").hidden = false;
  if ($("busyCancel")) {
    $("busyCancel").hidden = false;
    $("busyCancel").disabled = !!watcher.cancelling;
    $("busyCancel").textContent = watcher.cancelling ? "Cancelling…" : "Cancel import";
  }
  if ($("busyOther")) $("busyOther").hidden = false;
  startBusyTimer();
}

async function showImportJob(jid) {
  show("home");
  dropDetached = false;
  loadHomeProjects();
  await attachImportJob(jid);
}

async function attachImportJob(jid) {
  const token = ++attachToken;
  S.focusedImport = jid;
  dropDetached = false;
  const existing = importWatchers.get(jid);
  const pending = (S.importing || []).find((p) => p.id === jid);
  if (existing && existing.polling) {
    renderBusyImport(existing);
    markNav();
    return;
  }
  $("dropIdle").hidden = true;
  $("dropPicked").hidden = true;
  $("dropError").hidden = true;
  $("dropBusy").hidden = false;
  $("busyTitle").textContent = importHeading(pending?.kind || "import", pending?.title || "");
  $("busyStep").textContent = pending?.step || "loading…";
  $("jobLog").textContent = "";
  $("impUp").hidden = true;
  $("impWork").hidden = false;
  if ($("busyCancel")) { $("busyCancel").hidden = true; $("busyCancel").disabled = false; $("busyCancel").textContent = "Cancel import"; }
  if ($("busyOther")) $("busyOther").hidden = false;
  markNav();
  let job;
  try {
    job = await api(`/api/job?id=${encodeURIComponent(jid)}`);
  } catch (e) {
    if (token !== attachToken || S.focusedImport !== jid) return;
    S.focusedImport = null;
    resetDrop();
    loadNav();
    if (location.hash === `#/import/${jid}`) location.hash = "#/";
    toast(esc(e.message || "That import is no longer running."), "err");
    return;
  }
  if (token !== attachToken || S.focusedImport !== jid || $("home").hidden) return;
  const title = job.meta?.title || pending?.title || "";
  const kind = job.kind || pending?.kind || "import";
  if (job.state === "done") {
    S.focusedImport = null;
    resetDrop();
    loadNav();
    if (job.result?.slug) location.hash = `#/p/${job.result.slug}`;
    else if (location.hash === `#/import/${jid}`) location.hash = "#/";
    return;
  }
  if (job.state === "cancelled") {
    S.focusedImport = null;
    resetDrop();
    loadNav();
    if (location.hash === `#/import/${jid}`) location.hash = "#/";
    toast("Import cancelled.");
    return;
  }
  if (job.state === "error") {
    const err = new Error(job.error || "The job failed. Try again.");
    err.job = job;
    importFailed(title || "the game", err, (job.log || []).join("\n"), jid);
    markNav();
    return;
  }
  const watcher = {
    id: jid, kind, title, heading: importHeading(kind, title), name: title,
    started: job.t || pending?.started || Date.now() / 1000,
    job, cancelling: false, polling: false,
  };
  importWatchers.set(jid, watcher);
  renderBusyImport(watcher);
  markNav();
  watchImportJob(jid, watcher, true);
}

async function watchImportJob(jid, info = {}, alreadyFetched = false) {
  let watcher = importWatchers.get(jid);
  if (!watcher) {
    watcher = {
      id: jid, kind: info.kind || "import", title: info.title || "", heading: info.heading || "",
      name: info.name || info.title || "", started: info.started || Date.now() / 1000,
      job: info.job || null, cancelling: false, polling: false,
    };
    importWatchers.set(jid, watcher);
  } else {
    if (info.heading && !watcher.heading) watcher.heading = info.heading;
    if (info.title && !watcher.title) watcher.title = info.title;
    if (info.name && !watcher.name) watcher.name = info.name;
  }
  if (watcher.polling) return null;
  watcher.polling = true;
  let waitFirst = alreadyFetched;
  try {
    for (;;) {
      if (waitFirst) { waitFirst = false; await sleep(JOB_POLL_MS); }
      const job = await api(`/api/job?id=${encodeURIComponent(jid)}`);
      watcher.job = job;
      if (job.kind) watcher.kind = job.kind;
      if (job.t) watcher.started = job.t;
      if (job.meta?.title) watcher.title = job.meta.title;
      if (!watcher.heading) watcher.heading = importHeading(watcher.kind, watcher.title);
      if (job.state === "running") {
        if (isWatchingImport(jid)) renderBusyImport(watcher);
        await sleep(JOB_POLL_MS);
        continue;
      }
      watcher.polling = false;
      importWatchers.delete(jid);
      const watching = isWatchingImport(jid);
      const label = watcher.title || watcher.name || "Project";
      if (job.state === "done") {
        if (S.focusedImport === jid) S.focusedImport = null;
        if (watching) stopBusyTimer();
        loadNav();
        const slug = job.result?.slug;
        if (watching) {
          resetDrop();
          if (slug) location.hash = `#/p/${slug}`;
        } else {
          toast(slug ? `Ready: <a class="link" href="#/p/${esc(slug)}">${esc(label)}</a>` : `Ready: ${esc(label)}`, "match");
          if (!$("home").hidden && !$("dropIdle").hidden) loadHomeProjects();
        }
        return job.result;
      }
      if (job.state === "cancelled") {
        if (S.focusedImport === jid) S.focusedImport = null;
        if (watching) {
          resetDrop();
          if (location.hash === `#/import/${jid}`) location.hash = "#/";
        }
        loadNav();
        toast("Import cancelled.");
        return null;
      }
      if (watching) stopBusyTimer();
      loadNav();
      const err = new Error(job.error || "The job failed. Try again.");
      err.job = job;
      if (watching) {
        importFailed(label, err, (job.log || []).join("\n"), jid);
      } else {
        if (S.focusedImport === jid) S.focusedImport = null;
        const summary = String(err.message || "").split("\n")[0];
        toast(`Couldn't import <a class="link" href="#/import/${esc(jid)}">${esc(label)}</a>: ${esc(summary)}`, "err");
      }
      return null;
    }
  } catch (e) {
    watcher.polling = false;
    importWatchers.delete(jid);
    const watching = isWatchingImport(jid);
    if (watching) {
      stopBusyTimer();
      importFailed(watcher.title || watcher.name || "the game", e, (watcher.job?.log || []).join("\n"), jid);
    } else if (S.focusedImport === jid) {
      S.focusedImport = null;
    }
    loadNav();
    return null;
  }
}

async function runImport(query, file, title, name = "", meta = {}) {
  const cleanTitle = (meta.title || "").trim() || name.replace(/\.[^.]*$/, "") || title.replace(/^\w+ |…$/g, "");
  const cleanPlat = (meta.platform_short || "").trim();
  let fullQuery = query;
  if (cleanTitle && !/(?:^|&)title=/.test(fullQuery)) fullQuery += `&title=${encodeURIComponent(cleanTitle)}`;
  if (cleanPlat && !/(?:^|&)platform_short=/.test(fullQuery)) fullQuery += `&platform_short=${encodeURIComponent(cleanPlat)}`;
  dropDetached = false;
  S.focusedImport = null;
  failedImportId = null;
  uploadingImport = { title, name, started: Date.now() / 1000 };
  $("dropIdle").hidden = true;
  $("dropPicked").hidden = true;
  $("dropError").hidden = true;
  $("dropBusy").hidden = false;
  $("busyTitle").textContent = title;
  $("busyStep").textContent = "starting";
  $("jobLog").textContent = "";
  $("impUp").hidden = !(file instanceof Blob);
  $("impWork").hidden = file instanceof Blob;
  if ($("busyCancel")) { $("busyCancel").hidden = true; $("busyCancel").disabled = false; $("busyCancel").textContent = "Cancel import"; }
  if ($("busyOther")) $("busyOther").hidden = true;
  startBusyTimer();
  let started;
  try {
    if (file instanceof Blob) {
      started = await uploadFile(`/api/import?${fullQuery}&name=${encodeURIComponent(name || file.name || "game.bin")}`, file,
        (p) => { $("impUp").firstElementChild.style.width = (p * 100).toFixed(1) + "%"; $("busyTitle").textContent = p < 1 ? `Copying ${title.replace(/^\w+ /, "")} into decompdecomp… ${(p * 100).toFixed(0)}%` : title; });
    } else {
      started = await api(`/api/import?${fullQuery}`, { method: "POST", raw: file ?? new ArrayBuffer(0) });
    }
  } catch (e) {
    uploadingImport = null;
    stopBusyTimer();
    $("impWork").hidden = true;
    importFailed(name || cleanTitle, e, $("jobLog").textContent, null);
    return;
  }
  uploadingImport = null;
  const jid = started.job;
  S.focusedImport = jid;
  const watcher = {
    id: jid, kind: "import", title: cleanTitle, heading: title, name: name || cleanTitle,
    started: Date.now() / 1000, job: null, cancelling: false, polling: false,
  };
  importWatchers.set(jid, watcher);
  if (isWatchingImport(jid)) renderBusyImport(watcher);
  loadNav();
  return watchImportJob(jid, watcher, false);
}

/* A failed import stays on screen with what happened, ready to report: a toast is gone before it's read. */
function importFailed(name, e, logText, jid = null) {
  const job = e.job || {};
  const log = (job.log ? job.log.join("\n") : logText || "").trim();
  failedImportId = jid || null;
  if (failedImportId) S.focusedImport = failedImportId;
  stopBusyTimer();
  $("dropIdle").hidden = true; $("dropPicked").hidden = true; $("dropBusy").hidden = true;
  $("dropError").hidden = false;
  if ($("impWork")) $("impWork").hidden = true;
  if ($("impUp")) $("impUp").hidden = true;
  $("errName").textContent = name || "the game";
  $("errMsg").textContent = e.message;
  $("errLog").textContent = [log, job.trace].filter(Boolean).join("\n\n") || "(nothing was logged)";
  // the log shows here: a link would leave the app's window for the user's browser, which the app doesn't answer
  $("errLogLink").onclick = async () => {
    try {
      const res = await fetch("/api/log");
      $("errLog").textContent = await res.text();
      $("errLog").closest("details").open = true;
      $("errLog").scrollTop = $("errLog").scrollHeight;
    } catch (e) { toast(esc(e.message), "err"); }
  };
  $("errCopy").onclick = async () => {
    if (await copyText(bugReport([`Importing: ${name}`, `Error: ${e.message}`], [log, job.trace].filter(Boolean).join("\n")))) toast("Copied: paste it into a GitHub issue");
    else toast("Couldn't reach the clipboard: select the text under What happened instead", "err");
  };
}
$("errBack").onclick = async (e) => {
  e.stopPropagation();
  const jid = failedImportId;
  failedImportId = null;
  S.focusedImport = null;
  dropDetached = true;
  resetDrop();
  if (location.hash.startsWith("#/import/")) location.hash = "#/";
  if (jid) {
    try { await api("/api/job/dismiss", { method: "POST", body: { id: jid } }); } catch { /* ignore */ }
    loadNav();
  }
};
if ($("busyCancel")) {
  $("busyCancel").onclick = async (e) => {
    e.stopPropagation();
    const jid = S.focusedImport;
    const watcher = jid && importWatchers.get(jid);
    if (!jid || !watcher || watcher.cancelling) return;
    watcher.cancelling = true;
    renderBusyImport(watcher);
    try {
      await api("/api/job/cancel", { method: "POST", body: { id: jid } });
    } catch (err) {
      watcher.cancelling = false;
      renderBusyImport(watcher);
      toast(esc(err.message), "err");
    }
  };
}
if ($("busyOther")) {
  $("busyOther").onclick = (e) => {
    e.stopPropagation();
    S.focusedImport = null;
    dropDetached = true;
    resetDrop();
    if (location.hash.startsWith("#/import/")) location.hash = "#/";
    markNav();
  };
}

async function ensureCodeWarrior() {
  if ($("mwConsent").hidden) return;
  const id = selectedPack(picked?.info);
  if (!id) return;
  $("busyTitle").textContent = `Installing ${cwPack(id).title}…`;
  const { job } = await api("/api/toolchain", { method: "POST", body: { id, accept_license: true } });
  await followJob(job, $("jobLog"));
  await loadState();
}

$("analyse").onclick = async () => {
  if (!picked || $("analyse").disabled) return;
  const tc = $("compilerRow").hidden ? "" : $("compilerPick").value;
  const title = `Analysing ${picked.info.title}…`;
  if (!$("mwConsent").hidden) {
    $("dropPicked").hidden = true; $("dropBusy").hidden = false; $("impUp").hidden = true;
    try { await ensureCodeWarrior(); } catch (e) {
      importFailed(cwPack(selectedPack(picked.info)).title, e, $("jobLog").textContent);
      return;
    }
  }
  // the debug files go after the game in the same upload; the server cuts them off and puts them beside it
  const body = new Blob([picked.buf, ...picked.extras]);
  const scope = $("scopeRow").hidden ? "" : $("scopePick").value;
  const all = !$("allCompilers").hidden && $("allAccept").checked ? "&all_compilers=1&accept=1" : "";
  const extras = picked.extras.length ? `&extras=${encodeURIComponent(JSON.stringify(picked.extras.map((f) => [f.name, f.size])))}` : "";
  const chosen = Object.fromEntries([...$("importOptions").querySelectorAll("[data-option]")].map((s) => [s.dataset.option, s.value.trim()]).filter(([, v]) => v));
  const options = Object.keys(chosen).length ? `&options=${encodeURIComponent(JSON.stringify(chosen))}` : "";
  const gameTitle = picked.info.title || picked.name.replace(/\.[^.]*$/, "");
  const platShort = consoleOf(picked.info.platform)?.short || "";
  runImport(`confirmed=1${tc ? `&toolchain=${encodeURIComponent(tc)}` : ""}${scope ? `&scope=${scope}` : ""}${options}${all}${extras}`,
    body, title, picked.name, { title: gameTitle, platform_short: platShort });
};
$("pathPick").onclick = (e) => { e.stopPropagation(); askPath(); };
function askPath(why = "") {
  // the game isn't known yet: the scope question shows when any platform's import recognises library code
  const asks = (S.st?.consoles || []).some((c) => c.sets_aside);
  const body = dialog("Use a file or folder on this computer", `${why ? `<p>${esc(why)}</p>` : ""}<p class="muted">For big disc images, and for a Windows game with DLLs of its own: decompdecomp reads the game where it is instead of copying it through the browser. A Windows game's folder, or its .exe, brings the game's own DLLs along (the import says which it found, and which it left out). Any other game is one file: give its path, or the path of a folder with only that game in it.</p>
    <label class="field"><span>Path to the game file, or the folder it is in</span><span class="pick-row"><input id="ppPath" class="mono" placeholder="/home/me/games/my-game.iso"><button class="ghost small-btn" type="button" data-pick="file" data-for="ppPath" data-title="Your copy of the game">File…</button><button class="ghost small-btn" type="button" data-pick="folder" data-for="ppPath" data-title="The game's folder">Folder…</button></span></label>
    <label class="field"><span>Xbox 360 only, optional: a title update to apply</span><span class="pick-row"><input id="ppUpdate" class="mono"><button class="ghost small-btn" type="button" data-pick="file" data-for="ppUpdate" data-title="The title update">File…</button></span></label>
    ${asks ? `<label class="field"><span>What should this project cover? (where decompdecomp recognises library code)</span><select id="ppScope">
      <option value="game" selected>The game's own code: library and middleware code it recognises is left out of agents' work and progress</option>
      <option value="program">The whole program: every function is decompiled and counted</option></select></label>` : ""}
    <label class="check"><input type="checkbox" id="ppOwn"><span>This is my own copy of this game, obtained legally. The results stay with me for my own use.</span></label>
    <div class="row"><button class="primary" id="ppGo" type="button" disabled>Start decompiling</button><button class="ghost" data-close type="button">Cancel</button></div>`);
  body.querySelector("#ppOwn").onchange = () => { $("ppGo").disabled = !$("ppOwn").checked; };
  $("ppPath").addEventListener("change", showNeeded);
  $("ppPath").addEventListener("input", showNeeded);
  async function showNeeded() {  // a Windows program's compiler, said as soon as its path is there
    const path = $("ppPath").value.trim();
    if (!/\.(dll|exe)$/i.test(path)) return;
    const found = await api(`/api/msvc?path=${encodeURIComponent(path)}`).catch(() => null);
    if (found?.toolset && $("ppPath")?.value.trim() === path) compilerLine($("ppPath").closest("label").parentElement, found, "beforeend");
  }
  body.querySelector("#ppGo").onclick = () => {
    const path = $("ppPath").value.trim();
    if (!path) return;
    const scope = asks ? $("ppScope").value : "";
    const update = $("ppUpdate").value.trim();
    const pathTitle = path.replace(/[\\/]+$/, "").split(/[\\/]/).pop().replace(/\.[^.]*$/, "") || "";
    closeDialog();
    const options = update ? `&options=${encodeURIComponent(JSON.stringify({ title_update: update }))}` : "";
    runImport(`confirmed=1&path=${encodeURIComponent(path)}${scope ? `&scope=${scope}` : ""}${options}`,
      undefined, pathTitle ? `Analysing ${pathTitle}…` : "Analysing your game…", pathTitle, { title: pathTitle });
  };
}
$("demoBtn").onclick = () => runImport("demo=1", undefined, "Opening Demo Quest 64…", "Demo Quest 64",
  { title: "Demo Quest 64", platform_short: "N64" });

/* A "Choose…" button beside a path: the system's own chooser (app/picker.py) fills it in. Typing still works. */
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-pick]");
  if (!b) return;
  e.preventDefault();  // (inside a label: not a click on its input)
  b.disabled = true;
  try {
    const { path } = await api("/api/pick", { method: "POST", body: { kind: b.dataset.pick, title: b.dataset.title || "" } });
    if (path) { $(b.dataset.for).value = path; $(b.dataset.for).dispatchEvent(new Event("input")); }
  } catch (err) { toast(esc(err.message), "err"); } finally { b.disabled = false; }
});

/* Open a saved project (app/saves.py): a save folder, or the git repository it was pushed to, and the user's own copy
   of the game (never in the save). Like an import, it runs in the background and opens the project when it's done. */
let restoreJob = null, restoreInput = { source: "", path: "", own: false }, restorePolling = false;
let restoreStarting = false, restoreCancelling = false, restoreError = "";
const restoreBusy = () => restoreStarting || restoreJob?.state === "running";
function renderRestore() {
  if (!$("rsGo")) return;
  const busy = restoreBusy();
  $("rsWork").hidden = !busy || !!restoreError;
  const message = restoreError || restoreJob?.error;
  $("rsStatus").textContent = message ? `Opening saved project stopped: ${message}`
    : restoreCancelling ? "Cancelling saved project opening…" : busy ? "Opening saved project…"
    : restoreJob?.state === "cancelled" ? "Saved project opening cancelled."
    : restoreJob?.state === "done" ? "Saved project opened." : "";
  $("rsStatus").hidden = !$("rsStatus").textContent;
  $("rsGo").disabled = busy || !restoreInput.own;
  $("rsGo").textContent = busy ? "Opening…" : "Open it";
  $("rsCancel").disabled = restoreCancelling;
  $("rsCancel").textContent = restoreCancelling ? "Cancelling…" : busy ? "Cancel opening" : "Cancel";
  for (const id of ["rsSource", "rsGame", "rsOwn"]) $(id).disabled = busy;
  $("dialogBody").querySelectorAll("[data-pick]").forEach((b) => { b.disabled = busy; });
  // Paint the latest poll first so showJobError can append detail absent from the streamed lines.
  if (!message) showJobError($("rsLog"), "");
  $("rsLog").textContent = restoreStarting ? "Starting saved project…" : (restoreJob?.log || []).join("\n");
  $("rsLog").hidden = !$("rsLog").textContent;
  if (message) showJobError($("rsLog"), message);
}
function openRestore(prefillSource) {
  const running = restoreBusy();
  const hasPrefill = typeof prefillSource === "string" && prefillSource.trim() !== "";
  if (hasPrefill && !running) {
    restoreInput = { ...restoreInput, source: prefillSource.trim() };
    restoreError = "";
    if (restoreJob && restoreJob.state !== "running") restoreJob = null;
  }
  const body = dialog("Open a saved project", `<p class="muted">Your progress on a game, saved by decompdecomp (on this computer or another one): the matched C, notes, names and settings. The game itself is never in a save: you add your own copy, and decompdecomp checks it's the same game.</p>
    <label class="field"><span>The save: the project's <code>progress</code> folder (or the folder you saved to), or the git address you pushed it to</span><span class="pick-row"><input id="rsSource" class="mono" placeholder="/home/you/saves/my-game, or a git address"><button class="ghost small-btn" type="button" data-pick="folder" data-for="rsSource" data-title="The saved project's folder">Choose…</button></span></label>
    <label class="field"><span>Your copy of the game: its path on this computer</span><span class="pick-row"><input id="rsGame" class="mono" placeholder="/home/you/games/my-game.z64"><button class="ghost small-btn" type="button" data-pick="file" data-for="rsGame" data-title="Your copy of the game">Choose…</button></span></label>
    <label class="check"><input type="checkbox" id="rsOwn"><span>This is my own copy of this game, obtained legally. The results stay with me for my own use.</span></label>
    <div class="row"><button class="primary" id="rsGo" type="button" disabled>${running ? "Opening…" : "Open it"}</button><button class="ghost" id="rsCancel" type="button">${running ? "Cancel opening" : "Cancel"}</button></div>
    <p class="muted small" id="rsStatus" role="status" hidden></p>
    <div class="workbar" id="rsWork" role="progressbar" aria-label="Opening saved project" hidden><i></i></div>
    <pre class="joblog tall" id="rsLog"${running ? "" : " hidden"}></pre>`, "restore");
  $("rsSource").value = restoreInput.source;
  $("rsGame").value = restoreInput.path;
  $("rsOwn").checked = restoreInput.own;
  const remember = () => {
    restoreInput = { source: $("rsSource").value, path: $("rsGame").value, own: $("rsOwn").checked };
    renderRestore();
  };
  $("rsSource").oninput = remember;
  $("rsGame").oninput = remember;
  $("rsOwn").onchange = remember;
  body.querySelector("#rsCancel").onclick = async () => {
    if (restoreBusy()) {
      restoreCancelling = true;
      renderRestore();
      // A pending opening request has no ID yet; cancel it as soon as its ID arrives.
      if (restoreJob?.state === "running") await cancelRestore();
      return;
    }
    restoreInput = { source: "", path: "", own: false };
    restoreJob = null; restoreError = "";
    closeDialog();
  };
  body.querySelector("#rsGo").onclick = async () => {
    if (restoreBusy() || !restoreInput.own) return;
    const source = restoreInput.source.trim(), path = restoreInput.path.trim();
    if (!source || !path) {
      restoreError = "Say where the save is and where your copy of the game is.";
      renderRestore(); return;
    }
    restoreStarting = true; restoreJob = null; restoreError = "";
    renderRestore();
    try {
      const { job } = await api("/api/restore", { method: "POST", body: { source, path, confirmed: true } });
      restoreJob = { id: job, state: "running", log: [] };
      restoreStarting = false;
      loadNav();
      if (restoreCancelling) await cancelRestore();
      renderRestore();
      await watchRestore(job);
    } catch (e) {
      restoreStarting = false; restoreCancelling = false; restoreError = e.message;
      renderRestore();
    }
  };
  renderRestore();
  if (hasPrefill && !running && $("rsGame")?.focus) $("rsGame").focus();
  if (restoreJob?.state === "running") watchRestore(restoreJob.id);
}

async function cancelRestore() {
  try {
    await api("/api/job/cancel", { method: "POST", body: { id: restoreJob.id } });
    // A failed status request must not leave an accepted cancellation invisible until the drawer is reopened.
    if (restoreJob?.state === "running") watchRestore(restoreJob.id);
  } catch (e) {
    restoreCancelling = false;
    restoreError = e.message;
    renderRestore();
  }
}

async function watchRestore(id) {
  if (restorePolling || restoreJob?.id !== id || restoreJob.state !== "running") return;
  restorePolling = true;
  try {
    for (;;) {
      const job = await api(`/api/job?id=${id}`);
      restoreJob = job;
      if (job.state !== "running") {
        restoreCancelling = false;
        restoreError = "";
        renderRestore();
        loadNav();
        if (job.state !== "done") return;
        restoreInput = { source: "", path: "", own: false };
        restoreJob = null; restoreError = "";
        toast(`Saved project opened: ${plural(job.result.matched || 0, "matched function")} back${job.result.lost && job.result.lost.length ? `; ${job.result.lost.length} no longer match` : ""}.`, "match");
        if (S.dialogKind === "restore") closeDialog();
        location.hash = `#/p/${job.result.slug}`;
        return;
      }
      renderRestore();
      await sleep(JOB_POLL_MS);
    }
  } catch (e) {
    restoreError = e.message;
    renderRestore();
  } finally { restorePolling = false; }
}
