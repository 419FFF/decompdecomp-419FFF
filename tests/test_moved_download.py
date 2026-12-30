"""An archive that moved to another address, the same by its SHA-256, leaves the installs made from it good."""
import dataclasses

from decompnet import toolchains


def _saved(tc, **more):
    parts = [{"url": p["url"], "sha256": p.get("sha256")} for p in tc.parts_for()]
    return {"parts": parts, "commit": tc.commit, "fingerprint": toolchains.fingerprint(tc), **more}


def _entry(monkeypatch, tc, **part):
    now = dataclasses.replace(tc, parts=[{**p, **part} for p in tc.parts])
    monkeypatch.setattr(toolchains, "_entry", lambda tid: now)
    return now


def test_a_moved_archive_is_the_same_install_and_another_archive_is_not(monkeypatch, tmp_path):
    tc = toolchains._entry("msvc")
    saved = _saved(tc)
    now = _entry(monkeypatch, tc, url="https://example.org/moved.zip")
    assert toolchains.changed("msvc", saved, tmp_path) is False
    assert toolchains.fingerprint(now) in (tmp_path / toolchains.MANIFEST).read_text(encoding="utf-8")
    _entry(monkeypatch, tc, url="https://example.org/moved.zip", sha256="0" * 64)
    assert toolchains.changed("msvc", saved) is True


def test_an_archive_unpacked_elsewhere_is_another_install(monkeypatch):
    tc = toolchains._entry("msvc")
    _entry(monkeypatch, tc, dest="elsewhere")
    assert toolchains.changed("msvc", _saved(tc)) is True
