"""A manifest beside old compilers, without which Windows leaks memory at every run of one (oldprograms.py)."""

import struct

import pytest

from decompnet import oldprograms, toolchains


def _program(machine=0x14C, manifest=b"") -> bytes:
    return b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x40) + b"PE\0\0" + struct.pack("<H", machine) + bytes(200) + manifest


@pytest.mark.parametrize("data, old", [
    (_program(), True),
    (_program(machine=0x8664), False),
    (_program(manifest=b'<requestedExecutionLevel level="asInvoker"/>'), False),
    (b"MZ", False),
    (b"#!/bin/sh\n", False),
])
def test_which_programs_windows_takes_for_old_ones(tmp_path, data, old):
    (tmp_path / "a.exe").write_bytes(data)
    assert oldprograms.without_manifest(tmp_path / "a.exe") == old


def test_each_old_program_gets_one_once(tmp_path, monkeypatch):
    monkeypatch.setattr(oldprograms.sys, "platform", "win32")
    (tmp_path / "Bin").mkdir()
    old, new, kept = tmp_path / "Bin" / "CL.EXE", tmp_path / "Bin" / "new.exe", tmp_path / "own.exe"
    old.write_bytes(_program()), new.write_bytes(_program(machine=0x8664)), kept.write_bytes(_program())
    (tmp_path / "own.exe.manifest").write_text("its own")
    before = old.stat().st_mtime_ns
    assert oldprograms.add_manifests(tmp_path) == 1
    assert "asInvoker" in (tmp_path / "Bin" / "CL.EXE.manifest").read_text() and old.read_bytes() == _program()
    assert old.stat().st_mtime_ns > before  # else Windows goes by what it remembers
    assert not (tmp_path / "Bin" / "new.exe.manifest").exists() and (tmp_path / "own.exe.manifest").read_text() == "its own"
    assert oldprograms.add_manifests(tmp_path) == 0


def test_only_windows_needs_them(tmp_path, monkeypatch):
    monkeypatch.setattr(oldprograms.sys, "platform", "linux")
    (tmp_path / "cl.exe").write_bytes(_program())
    assert oldprograms.add_manifests(tmp_path) == 0 and not (tmp_path / "cl.exe.manifest").exists()


def test_compilers_installed_before_get_them_at_start(tmp_path, monkeypatch):
    monkeypatch.setenv("DECOMPNET_TOOLCHAINS", str(tmp_path))
    monkeypatch.setattr(oldprograms.sys, "platform", "win32")
    pack = next(t for t, tc in toolchains.registry().items() if tc.kind == "compiler" and not tc.local)
    (tmp_path / pack).mkdir()
    (tmp_path / pack / "cl.exe").write_bytes(_program())
    (tmp_path / "something else").mkdir()
    (tmp_path / "something else" / "cl.exe").write_bytes(_program())
    assert toolchains.settle_old_programs() == 1 and (tmp_path / pack / "cl.exe.manifest").exists()
