"""WSL compiler staging: complete tool caches, fresh installs, quoted paths, and real 32-bit compiles when installed."""

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from decompnet import toolchains, wsl
from decompnet.compiler import CompilerConfig, compile_source
from decompnet.elfobj import extract_function
from decompnet.project import compiler_config


@pytest.fixture
def tool_cache(tmp_path, monkeypatch):
    directories = tuple(tmp_path / name for name in ("compiler's tools", "runtime-i386"))
    for directory in directories:
        directory.mkdir()
        (directory / toolchains.MANIFEST).write_text('{"version":1}')
    monkeypatch.setattr(wsl, "_prepared_tools", set())
    monkeypatch.setattr(wsl, "_cache_directory", lambda: "/home/test/.cache/decompnet/toolchains")
    monkeypatch.setattr(wsl, "path", str)
    calls = []

    def run(argv, cwd, timeout):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(wsl, "run", run)
    return directories, calls


def test_parallel_compiles_share_one_complete_linux_tool_cache(tool_cache):
    from concurrent.futures import ThreadPoolExecutor

    directories, calls = tool_cache
    with ThreadPoolExecutor(4) as pool:
        paths = list(pool.map(lambda _: wsl.prepare_tools(directories), range(8)))
    assert len(calls) == 1 and all(path == paths[0] for path in paths)
    assert all(path.startswith("/home/test/.cache/decompnet/toolchains/") for path in paths[0])
    script = calls[0][-1]
    assert f"cp -R {shlex.quote(str(directories[0]))}" in script
    assert 'mv -T "$stage"' in script and '/.ready' in script


def test_reinstalling_a_compiler_gets_a_fresh_linux_copy(tool_cache):
    directories, calls = tool_cache
    first = wsl.prepare_tools(directories)
    (directories[0] / toolchains.MANIFEST).write_text('{"version":2}')
    assert wsl.prepare_tools(directories) != first and len(calls) == 2


def test_your_own_compilers_folder_needs_no_manifest_and_a_changed_file_gets_a_fresh_copy(tool_cache):
    """A kit's folder is the user's own: it has no install manifest, and every compile failed on Windows."""
    directories, calls = tool_cache
    (directories[0] / toolchains.MANIFEST).unlink()
    (directories[0] / "bin").mkdir()
    (directories[0] / "bin" / "cc1").write_bytes(b"one")
    first = wsl.prepare_tools(directories)
    assert wsl.prepare_tools(directories) == first and len(calls) == 1
    (directories[0] / "bin" / "cc1").write_bytes(b"another")
    assert wsl.prepare_tools(directories) != first and len(calls) == 2


def test_a_failed_linux_copy_is_not_cached(tool_cache, monkeypatch):
    directories, _ = tool_cache
    calls = []

    def failed(argv, *args):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "no space left")
    monkeypatch.setattr(wsl, "run", failed)
    for _ in range(2):
        with pytest.raises(OSError, match="no space left"):
            wsl.prepare_tools(directories)
    assert len(calls) == 2 and not wsl._prepared_tools


def test_linux_keeps_using_the_original_pinned_compiler(monkeypatch, tmp_path):
    monkeypatch.setattr(toolchains.sys, "platform", "linux")
    monkeypatch.delenv("DECOMP_WSL", raising=False)
    monkeypatch.setattr(toolchains, "runtime_dirs", lambda _: (tmp_path,))
    monkeypatch.setattr(wsl, "prepare_tools", lambda *_: pytest.fail("a native Linux compiler was copied to WSL"))
    cfg = compiler_config(tmp_path, {"compiler": {"toolchain": "gcc-2.7.2-kmc"}})
    assert not cfg.wsl and cfg.cmd[0].startswith(str(tmp_path))


def test_windows_compiles_headers_from_paths_with_spaces_and_unicode(tmp_path):
    if sys.platform != "win32" or toolchains.installed("gcc-2.7.2-kmc") is None:
        pytest.skip("needs the pinned N64 compiler on Windows and WSL 2")
    if not wsl.status()[0]:
        pytest.skip("needs a working WSL 2 distribution")
    headers = tmp_path / "headers with spaces ü"
    headers.mkdir()
    (headers / "extra.h").write_bytes(b'#define ANSWER \\\r\n7\r\n')
    cfg = compiler_config(tmp_path, {"compiler": {"toolchain": "gcc-2.7.2-kmc"}})
    cfg.include_dirs = (str(headers),)
    result = compile_source(cfg, '#include "extra.h"\n', 'int example(void) { return ANSWER; }')
    plain = compile_source(cfg, '', 'int example(void) { return 7; }')
    assert result.ok and plain.ok, result.log + plain.log
    assert extract_function(result.obj, "example").code == extract_function(plain.obj, "example").code


def test_wsls_memory_has_a_windows_path_and_back(monkeypatch):
    monkeypatch.setattr(wsl.sys, "platform", "win32")
    monkeypatch.setattr(wsl, "_run", lambda args, timeout: (0, "Debian\nwsl: A localhost proxy configuration was detected"))
    wsl.shm.cache_clear()
    try:
        assert wsl.shm() == "\\\\wsl.localhost\\Debian\\dev\\shm"
        assert wsl.path(wsl.shm() + "\\decompnet-1\\func.c") == "/dev/shm/decompnet-1/func.c"
    finally:
        wsl.shm.cache_clear()


def test_everything_a_wsl_compile_writes_is_in_its_work_folder_in_memory(tmp_path, monkeypatch):
    """Its script was in Windows' TEMP, GCC's temporary files in WSL's /tmp: both on the SSD, for every compile."""
    ran = []

    def run(args, **kwargs):
        script = Path(args[-1])
        ran.append((script, script.read_text()))
        (script.parent / "func.o").write_bytes(b"ok")
        return subprocess.CompletedProcess(args, 0, b"", b"")
    monkeypatch.setattr(wsl, "shm", lambda: str(tmp_path))
    monkeypatch.setattr(wsl, "path", str)
    monkeypatch.setattr(wsl.subprocess, "run", run)
    assert compile_source(CompilerConfig(cmd=["cc", "{src}"], wsl=True), "", "int f(void) { return 1; }").obj == b"ok"
    (script, body), = ran
    work = script.parent
    assert work.parent == tmp_path and not work.exists()
    command = shlex.join(["env", f"TMPDIR={work}", "cc", f"{work}/func.c"])  # (a Windows path is quoted)
    assert body.startswith("prlimit --pid=$$ --core=1:1")  # (no crash dumps)
    assert body.split("\n", 1)[1] == f"cd {shlex.quote(str(work))} || exit 1\nexec {command}\n"


def test_a_builds_script_stays_out_of_the_users_project(tmp_path, monkeypatch):
    scripts = []
    monkeypatch.setattr(wsl, "path", str)
    monkeypatch.setattr(wsl.subprocess, "run", lambda args, **_: scripts.append((Path(args[-1]).parent, Path(args[-1]).read_text()))
                        or subprocess.CompletedProcess(args, 0, b"", b""))
    wsl.run(["true"], tmp_path, 10, outputs=["func.o"])
    assert scripts[0][0] != tmp_path and "/dev/shm/decompnet-" in scripts[0][1] and "/tmp/decompnet-" not in scripts[0][1]
