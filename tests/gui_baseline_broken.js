// project.js renderCompilerNotice shows a warning banner when a fork project's untouched baseline fails checksums.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const read = (file) => fs.readFileSync(path.join(__dirname, "../src/decompnet/app/static/js", file + ".js"), "utf8").replace(/\r\n/g, "\n");
function element() {
  return { hidden: true, className: "", innerHTML: "", _html: null, _working: false };
}
const elements = new Map();
const get = (id) => { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); };
const ctx = {
  $: get,
  S: { slug: "p" },
  setHtml(el, html) { el._html = html; el.innerHTML = html; },
};
vm.createContext(ctx);
const base = read("base");
vm.runInContext(base.slice(base.indexOf("const esc ="), base.indexOf("\n", base.indexOf("const esc ="))), ctx);
const source = read("project");
const start = source.indexOf("function renderCompilerNotice(ov) {");
const end = source.indexOf("function renderCompilerLine(ov) {");
vm.runInContext(source.slice(start, end), ctx);

const n = get("compilerNotice");
ctx.renderCompilerNotice({
  kind: "fork",
  ready: true,
  compiler: { installed: true, missing: [] },
  baseline_broken: "the project's checksum check fails before linking. Check src/foo.c (.rodata).\nFAILED: sha1",
});
assert.equal(n.hidden, false);
assert.equal(n.className, "notice bad");
assert.match(n.innerHTML, /checksum check fails before any change/);
assert.match(n.innerHTML, /src\/foo\.c \(\.rodata\)/);
assert.doesNotMatch(n.innerHTML, /FAILED: sha1<\/span>/);

ctx.renderCompilerNotice({
  kind: "fork",
  ready: true,
  compiler: { installed: true, missing: [] },
  baseline_broken: null,
});
assert.equal(n.hidden, true);
