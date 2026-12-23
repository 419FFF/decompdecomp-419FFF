"""An agent folder holding the trim mark gets Claude Code's trimmed start; any other gets the usual command."""
from decompnet.agents import claude


def _command(workdir):
    agent = next(v for v in vars(claude).values()
                 if isinstance(v, type) and v.__module__ == claude.__name__ and "session_command" in vars(v))
    return agent().session_command("claude", workdir, "http://localhost", "token", "claude-haiku-5-5#low")[0]


def test_only_a_marked_agent_is_trimmed(tmp_path):
    assert "--system-prompt" not in _command(tmp_path)
    (tmp_path / claude.TRIM_MARK).write_text("")
    cmd = _command(tmp_path)
    assert cmd[cmd.index("--tools") + 1] == "ToolSearch"  # without it, every tool description is sent up front
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert cmd[cmd.index("--system-prompt") + 1] == claude.TRIM_PROMPT
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5"
