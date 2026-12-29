"""The tools helpers get are the ones their project's console (or, for a ROM join, its engine) can do (#232): a DS
helper isn't offered joins it can't make, a GameCube one no function ends or C++ classes, and the API helper's
schemas say the same as the MCP tool list."""

import json

import pytest

from decompnet import consoles
from decompnet.agents.api import api_tool_schemas
from decompnet.app import agents, tools
from decompnet.app.engine import RomNetwork

# platform, project mode (a fork), tools that must be there, tools that must not
CASES = [
    ("gc", True, {"claim_function", "file_status", "split_file", "compiler_map"},
     {"join_functions", "report_boundary", "get_class", "guess_struct", "redraft", "search_flags"}),
    ("wii", True, {"claim_function", "file_status", "split_file", "compiler_map"},
     {"join_functions", "report_boundary", "get_class", "guess_struct", "redraft", "search_flags"}),
    ("nds", True, {"claim_function", "file_status", "split_file", "join_functions", "compiler_map"},
     {"report_boundary", "get_class", "guess_struct", "redraft", "search_flags"}),
    ("pc", True, {"join_functions", "report_boundary", "get_class", "guess_struct", "compiler_map", "redraft",
                  "search_flags"}, set()),
    ("n64", False, {"report_boundary", "get_class", "guess_struct", "compiler_map", "redraft", "search_flags"},
     {"join_functions", "read_file", "split_file"}),
    ("ps2", False, {"report_boundary", "get_class", "guess_struct", "compiler_map", "redraft", "search_flags"},
     {"join_functions", "read_file", "split_file"}),
]


@pytest.mark.parametrize("platform,fork,present,absent", CASES, ids=[c[0] for c in CASES])
def test_the_mcp_tools_and_api_schemas_are_what_the_console_can_do(platform, fork, present, absent):
    console = consoles.get(platform)
    names = tools.tool_names(fork, console)
    assert present <= set(names)
    assert absent.isdisjoint(names)
    # the API helper gets the same list, not a schema for a tool the MCP list leaves out
    assert {t["function"]["name"] for t in api_tool_schemas(fork=fork, names=names)} == set(names)


def test_an_old_prompt_calling_an_unoffered_tool_gets_a_sentence(tmp_path):
    """An older prompt (or a cached tool list) calling join_functions on a GameCube project is told why, not a
    traceback from the console's default."""
    net = RomNetwork(tmp_path / "app.db", tmp_path / "ws")
    root = tmp_path / "ws" / "gc"
    root.mkdir(parents=True)
    (root / "objdiff.json").write_text(json.dumps({"units": []}))
    net.forks._register("gc", "GC", "fork", root,
                        {"kind": "fork", "platform": "gc", "origin": "scratch", "ready": True}, "x")
    agent, _ = net.local_agent("old-prompt")
    text = tools.call(net, agent, "gc", "join_functions",
                      {"function": "a", "with_function": "b", "reason": "a has no epilogue"})
    assert text.startswith("error: join_functions isn't offered in GameCube projects")
    assert "can't join functions" in text and "Traceback" not in text


def test_a_rom_engine_that_can_join_offers_it_to_rom_consoles(monkeypatch):
    """#192 adds ROM joins in the engine, not on Console: once its join_functions handler exists (and FORK_ONLY no
    longer hides the tool), every ROM console gets it. Project mode still asks the console: PC joins, GameCube not."""
    monkeypatch.setattr(tools, "FORK_ONLY", tools.FORK_ONLY - {"join_functions"})
    monkeypatch.setattr(tools.RomNetwork, "join_functions", lambda *args, **kwargs: "", raising=False)
    for platform in ("n64", "ps2", "gba"):
        assert "join_functions" in tools.tool_names(False, consoles.get(platform))
    assert "join_functions" in tools.tool_names(True, consoles.get("pc"))
    assert "join_functions" not in tools.tool_names(True, consoles.get("gc"))


def test_the_rom_prompt_names_joins_only_when_the_engine_has_them(tmp_path, monkeypatch):
    """A ROM prompt follows the same gate as its tool list: no join_functions before #192, and the join guidance
    once the engine has it."""
    net = RomNetwork(tmp_path / "app.db", tmp_path / "ws")
    manager = agents.Manager(net, tmp_path, "http://127.0.0.1:1/mcp")
    session = agents.Session("1", "claude", "claude-1", "rom", "claude-1", {})
    monkeypatch.setattr(net, "overview", lambda slug: {
        "kind": "rom", "title": "Game", "platform": "n64", "compiler": {"toolchain": "gcc-2.7.2-kmc"}})
    assert "join_functions" not in manager._prompt(session)
    monkeypatch.setattr(tools, "FORK_ONLY", tools.FORK_ONLY - {"join_functions"})
    monkeypatch.setattr(tools.RomNetwork, "join_functions", lambda *args, **kwargs: "", raising=False)
    assert "join_functions" in manager._prompt(session)


def test_a_rom_project_without_engine_joins_names_the_engine(tmp_path, monkeypatch):
    """The refusal follows the same gate: ROM joins are the engine's (#192), not a console's, so say so."""
    monkeypatch.setattr(tools, "FORK_ONLY", tools.FORK_ONLY - {"join_functions"})
    net = RomNetwork(tmp_path / "app.db", tmp_path / "ws")
    with net.store.tx() as db:
        db.execute("INSERT INTO projects(slug,name,description,arch,big_endian,root,config) VALUES(?,?,?,?,?,?,?)",
                   ("rom", "ROM", "", "mips", 0, str(tmp_path), json.dumps({"kind": "rom", "platform": "n64"})))
    agent, _ = net.local_agent("old-prompt")
    text = tools.call(net, agent, "rom", "join_functions",
                      {"function": "a", "with_function": "b", "reason": "a has no epilogue"})
    assert text.startswith("error: join_functions isn't offered in Nintendo 64 projects")
    assert "the ROM engine can't join functions" in text and "Traceback" not in text


@pytest.mark.parametrize("platform,fork", [("n64", False), ("nds", True), ("pc", True)])
def test_task_scoped_tool_names_narrow_each_helpers_schema(platform, fork):
    """Decompiling helpers don't need polishing tools, and polishing helpers don't need decompile-only claim,
    compiler-search, boundary, join or recipe tools; manual MCP (task='') keeps everything."""
    console = consoles.get(platform)
    all_tools = set(tools.tool_names(fork, console))
    work_tools = set(tools.tool_names(fork, console, task="work"))
    readable_tools = set(tools.tool_names(fork, console, task="readable"))

    assert {"claim_function", "claim_readable", "make_readable"} <= all_tools
    assert tools.POLISH_ONLY.isdisjoint(work_tools)
    assert {"claim_function", "compile_and_diff", "release_function"} <= work_tools

    assert {"project_info", "get_function", "compile_and_diff", "last_diff", "release_function",
            "claim_readable", "make_readable", "rename_symbol", "read_data", "add_note", "search_notes",
            "share_knowledge", "guide"} <= readable_tools
    if fork:
        assert {"read_file", "search_code", "edit_file", "file_status", "tidy_done"} <= readable_tools
    else:
        assert {"get_context", "edit_context"} <= readable_tools
    decompile_only = {"claim_function", "function_brief",
                      "compile_patch", "try_recipes", "redraft", "split_function", "split_file", "join_functions",
                      "report_boundary", "compiler_map", "search_flags", "try_compiler", "suggest", "standins_for"}
    assert decompile_only.isdisjoint(readable_tools)
    assert {t["function"]["name"] for t in api_tool_schemas(fork=fork, names=list(work_tools))} == work_tools
    assert {t["function"]["name"] for t in api_tool_schemas(fork=fork, names=list(readable_tools))} == readable_tools


def test_project_tools_infers_a_managed_helpers_task_and_keeps_manual_mcp_full(tmp_path):
    """Managed helpers get task-scoped tools automatically (MCP scoped_tools calls project_tools); manual MCP
    connections aren't in helpers and keep the full tool list."""
    import asyncio
    from types import SimpleNamespace

    from starlette.testclient import TestClient

    from decompnet.app import server, window

    home = tmp_path / ".decomp"
    home.mkdir()
    net = RomNetwork(home / "app.db", tmp_path / "ws")
    root = tmp_path / "ws" / "pc"
    root.mkdir(parents=True)
    (root / "objdiff.json").write_text(json.dumps({"units": []}))
    net.forks._register("pc", "PC", "fork", root,
                        {"kind": "fork", "platform": "pc", "origin": "scratch", "ready": True}, "x")
    mcp, manager, security, _quit = server.build(net, home, 6509, "scope-secret")
    worker = manager._record("pc", "claude", "claude-work-1", "w", {})
    polisher = manager._record("pc", "claude", "claude-polish-1", "p", {"task": "readable"})
    work_agent, work_token = net.local_agent(worker.agent_name)
    polish_agent, polish_token = net.local_agent(polisher.agent_name)
    manager.assignments[work_agent.id] = "pc"
    manager.assignments[polish_agent.id] = "pc"
    client = TestClient(mcp.streamable_http_app(transport_security=security, host="127.0.0.1"),
                        base_url="http://127.0.0.1:6509",
                        headers={"User-Agent": window.TOKEN_AGENT + "scope-secret", "X-Decomp": "1"})
    manual_conn = client.post("/api/manual-mcp", json={"action": "create", "slug": "pc"}).json()
    manual_agent = net.authenticate(manual_conn["token"])

    work_names = set(tools.project_tools(net, "pc", work_agent))
    polish_names = set(tools.project_tools(net, "pc", polish_agent))
    manual_names = set(tools.project_tools(net, "pc", manual_agent))

    assert "claim_function" in work_names and tools.POLISH_ONLY.isdisjoint(work_names)
    assert {"claim_readable", "make_readable", "tidy_done", "rename_symbol",
            "compile_and_diff", "release_function", "last_diff"} <= polish_names
    assert {"claim_function", "search_flags", "join_functions", "report_boundary",
            "compile_patch", "try_recipes"}.isdisjoint(polish_names)
    assert {"claim_function", "claim_readable", "make_readable", "tidy_done"} <= manual_names

    # Verify the MCP tools/list handler returns the exact same task-scoped tool sets.
    handler = mcp._lowlevel_server._request_handlers["tools/list"].handler

    async def listed(token: str) -> set[str]:
        ctx = SimpleNamespace(request=SimpleNamespace(headers={"authorization": f"Bearer {token}"}))
        result = await handler(ctx, None)
        return {t.name for t in result.tools}

    assert asyncio.run(listed(work_token)) == work_names
    assert asyncio.run(listed(polish_token)) == polish_names
    assert asyncio.run(listed(manual_conn["token"])) == manual_names


def test_tool_policy_presets_contain_only_real_tools():
    """Legacy tool names removed from HANDLERS must not linger in tool_policy presets."""
    from decompnet.app import tool_policy

    real = set(tools.HANDLERS)
    removed = {"get_candidate", "compile_variants", "get_assembly", "try_local_repairs", "compile_family",
               "family_targets", "report_candidate_issue", "compiler_experiments", "get_compiler_trial"}
    assert tool_policy.REQUIRED <= real
    assert tool_policy.MATCHING <= real
    assert removed.isdisjoint(tool_policy.MATCHING)
    for preset, (_, keep) in tool_policy.PRESETS.items():
        if keep is not None:
            assert keep <= real, preset
            assert removed.isdisjoint(keep), preset
        assert set(tool_policy.preset_disabled(preset)) <= real


def test_a_polishing_helper_can_release_a_reopened_function_with_only_readable_tools(tmp_path, monkeypatch):
    """If a matched function held by a polishing helper is reopened, _push_back refuses release_function until the
    helper has compiled it once since the claim: READABLE_TOOLS must offer compile_and_diff alongside
    release_function so the helper can release it and move on using only its offered tools."""
    from types import SimpleNamespace

    net = RomNetwork(tmp_path / "app.db", tmp_path / "ws")
    with net.store.tx() as db:
        pid = db.execute("INSERT INTO projects(slug,name,description,arch,big_endian,root,config) VALUES(?,?,?,?,?,?,?)",
                         ("rom", "ROM", "", "mips", 1, str(tmp_path), json.dumps({
                             "kind": "rom", "platform": "n64",
                             "compiler": {"toolchain": "gcc-2.7.2-kmc", "flags": []},
                             "rom": {"title": "ROM", "game_code": "NROM", "region": "E", "size": 1024}}))).lastrowid
        db.execute("INSERT INTO context_versions(project_id, version, header, message, created_at) "
                   "VALUES(?, 1, '', 'seed', 0)", (pid,))
        for name, n_insns in (("func_a", 20), ("func_b", 12)):
            db.execute("INSERT INTO functions(project_id,name,size,n_insns,status,unit,matched_source) "
                       "VALUES(?,?,?,?,?,?,?)",
                       (pid, name, n_insns * 4, n_insns, "matched", "u", f"int {name}(void) {{ return 0; }}"))
    manager = agents.Manager(net, tmp_path, "http://127.0.0.1:1/mcp")
    polisher = manager._record("rom", "claude", "claude-polish-1", "p", {"task": "readable"})
    polish_agent, _ = net.local_agent(polisher.agent_name)

    offered = set(tools.project_tools(net, "rom", polish_agent))
    assert offered <= tools.READABLE_TOOLS

    def call_offered(name: str, args: dict) -> str:
        assert name in offered and name in tools.READABLE_TOOLS
        return tools.call(net, polish_agent, "rom", name, args)

    assert "MAKE READABLE: func_a" in call_offered("claim_readable", {})
    with net.store.tx() as db:  # reopened while held (e.g. a check-again or header change)
        db.execute("UPDATE functions SET status='open', readable=0 WHERE name='func_a'")

    assert "match it or release_function it first" in call_offered("claim_readable", {})
    assert "compile_and_diff it first" in call_offered("make_readable",
                                                       {"function": "func_a", "source": "/* clean */\nint func_a(void) { return 0; }"})
    assert call_offered("release_function", {"function": "func_a", "notes": "reopened"}).startswith(
        "Not released yet: you haven't compiled func_a since you claimed it")
    # Still refused without a compile, however often asked.
    assert call_offered("release_function", {"function": "func_a", "notes": "reopened"}).startswith("Not released yet")

    monkeypatch.setattr(net, "_compile", lambda *args, **kwargs: SimpleNamespace(ok=False, obj=b"", log="syntax error"))
    assert "COMPILE ERROR" in call_offered("compile_and_diff", {"function": "func_a", "source": "int func_a(void) { return 1; }"})
    released = call_offered("release_function", {"function": "func_a", "notes": "reopened while polishing"})
    assert released.startswith("Released func_a") and "Call claim_readable for a new one." in released
    assert "Next: claim_readable()" in call_offered("project_info", {})  # (it isn't offered claim_function)
    assert net.store.one("SELECT 1 FROM claims WHERE agent_id=?", polish_agent.id) is None
    assert "MAKE READABLE: func_b" in call_offered("claim_readable", {})


def test_project_info_returns_live_knowledge_and_instructions_for_managed_helpers(tmp_path):
    """project_info always includes shared knowledge and project instructions for managed helpers too, so knowledge
    accepted or instructions edited after the session started are immediately visible."""
    net = RomNetwork(tmp_path / "app.db", tmp_path / "ws")
    with net.store.tx() as db:
        pid = db.execute("INSERT INTO projects(slug,name,description,arch,big_endian,root,config) VALUES(?,?,?,?,?,?,?)",
                         ("rom", "ROM", "", "mips", 1, str(tmp_path), json.dumps({
                             "kind": "rom", "platform": "n64",
                             "compiler": {"toolchain": "gcc-2.7.2-kmc", "flags": []},
                             "rom": {"title": "ROM", "game_code": "NROM", "region": "E", "size": 1024}}))).lastrowid
        db.execute("INSERT INTO context_versions(project_id, version, header, message, created_at) "
                   "VALUES(?, 1, '', 'seed', 0)", (pid,))
    manager = agents.Manager(net, tmp_path, "http://127.0.0.1:1/mcp")
    helper = manager._record("rom", "claude", "claude-managed-1", "m", {})
    managed_agent, _ = net.local_agent(helper.agent_name)
    manual_agent, _ = net.local_agent("manual-abcd")

    assert "guides are below" in manager.prompt(helper) and "guides are below" not in manager.prompt(helper, guides=False)
    plain_managed = tools.call(net, managed_agent, "rom", "project_info", {})
    assert "Next: claim_function()" in plain_managed
    assert "already in your session prompt" not in plain_managed and "ROM (NROM, E)" in plain_managed

    net.set_instructions("rom", "Prefer clean structs for player state.")
    proposer, _ = net.local_agent("claude-opus-1")
    said = net.knowledge.share(proposer, "rom", "Player velocity is stored in fixed-point Q16.16.")
    kid = int(said.split("#")[1].split(".")[0])
    net.knowledge.decide("rom", kid, accept=True)

    direct = tools.project_info(net, "rom")
    manual = tools.call(net, manual_agent, "rom", "project_info", {})
    managed = tools.call(net, managed_agent, "rom", "project_info", {})

    for info in (direct, manual, managed):
        assert "Player velocity is stored in fixed-point Q16.16." in info
        assert "Prefer clean structs for player state." in info
        assert "already in your session prompt" not in info
        assert "ROM (NROM, E)" in info

    # Knowledge accepted and instructions edited mid-session are picked up immediately by managed helpers.
    net.set_instructions("rom", "Switch focus to audio helpers next.")
    said2 = net.knowledge.share(proposer, "rom", "Audio sample pointers are 16-byte aligned.")
    kid2 = int(said2.split("#")[1].split(".")[0])
    net.knowledge.decide("rom", kid2, accept=True)
    updated_managed = tools.call(net, managed_agent, "rom", "project_info", {})
    assert "Player velocity is stored in fixed-point Q16.16." in updated_managed
    assert "Audio sample pointers are 16-byte aligned." in updated_managed
    assert "already in your session prompt" not in updated_managed
    assert "Switch focus to audio helpers next." in updated_managed
    assert "Prefer clean structs for player state." not in updated_managed


def test_fork_compile_and_diff_api_schema_documents_batch_judging():
    """API helpers in forks should know batch-judging ('a, b, c') works there too, matching FORK_PROMPT."""
    fn = next(t["function"] for t in api_tool_schemas(fork=True) if t["function"]["name"] == "compile_and_diff")
    assert "a, b, c" in fn["description"]
    assert "a, b, c" in fn["parameters"]["properties"]["function"]["description"]
