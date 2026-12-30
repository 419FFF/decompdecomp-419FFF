"""A compile writes an agent's draft into the real source file, builds it, and takes it out again when it isn't kept.
Anything that ends the app or the compile in between (quitting, a crash, an error) left the draft there: it broke the
file's build, and with it every matched function in it. So the file as it was is noted on disk first, and put back
when the compile ends with an error or the app quits (restore_all), or, after a crash or a forced close, when the app
next starts.

A file's compiler or flags are changed the same way, for as long as a try of them lasts (Trial): quitting in between
left the file built the way being tried, and its matched functions no longer matching.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from ..forks.project import STATE

log = logging.getLogger("decompdecomp")
_recovered: set[str] = set()
_lock = threading.Lock()
_drafts = threading.RLock()  # guards _open and _closing, and is held while a draft is written into its file
_open: set = set()
_trials: set = set()
_closing = False


class Closing(RuntimeError):
    """The app is quitting: its drafts are out of the files, and nothing more goes in or is recorded."""


def _put_back(path: Path, data: bytes) -> None:
    for attempt in range(20):  # (a build, the antivirus or an indexer can hold it for a moment)
        try:
            path.write_bytes(data)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.25)


def _as_written(text: str) -> bytes:
    return text.replace("\n", os.linesep).encode("utf-8")


class Draft:
    """One source file's state while a draft is in it."""

    def __init__(self, root: Path):
        self.note = root / STATE / "pending" / f"{uuid.uuid4().hex}.json"
        self.held: tuple[Path, bytes] | None = None
        self.lost = False  # restore_all took it out: whatever it was judged to be, it isn't in the file
        self.wrote = b""

    def overwritten(self) -> bool:
        """Whether the file holds something other than the draft or what was there before: someone's own edit,
        which putting back would destroy."""
        try:
            now = self.held[0].read_bytes()
        except OSError:
            return False
        return now.replace(b"\r\n", b"\n") not in {t.replace(b"\r\n", b"\n") for t in (self.held[1], self.wrote)}

    def write(self, root: Path, path: Path, after: str, write) -> None:
        """Note what is in `path`, then `write()` the draft into it, with no quit in between."""
        with _drafts:
            if _closing:
                raise Closing("decompdecomp is closing: nothing more is compiled")
            self.hold(root, path, after)
            write()

    def hold(self, root: Path, path: Path, after: str) -> None:
        """Before `after` is written to `path`: note what is there now."""
        try:
            # (another candidate of the same trial: what to put back is still what was there before the first)
            before = self.held[1] if self.held is not None and self.held[0] == path else path.read_bytes()
        except FileNotFoundError:
            return
        self.held = (path, before)
        self.wrote = _as_written(after)
        self.note.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.note.with_suffix(".tmp")
        tmp.write_text(json.dumps({"file": path.relative_to(root).as_posix(), "before": before.decode("latin-1"),
                                   "after": _as_written(after).decode("latin-1")}), encoding="utf-8")
        os.replace(tmp, self.note)
        with _drafts:
            _open.add(self)

    def keep(self) -> None:
        """The file is to stay as it is now (a match, or a better try): nothing to put back."""
        with _drafts:
            if self.lost:
                self.lost = False
                raise Closing("decompdecomp is closing: this draft was taken out of the file")
            self.held = None
            _open.discard(self)
        try:
            self.note.unlink(missing_ok=True)
        except OSError:
            log.warning("could not remove %s", self.note)


def _settings_back(fp, console, source: str, compiler: str, flags: list[str] | None) -> None:
    """Give `source` this compiler and these flags again, writing only what differs."""
    if console.file_compiler(fp, source) != compiler:
        console.set_file_compiler(fp, source, compiler)
    if flags is not None and list(console.file_flags(fp, source) or []) != list(flags):
        console.set_file_flags(fp, source, list(flags))


class Trial:
    """One source file's own compiler and flags, noted before others are tried on it. Every change goes through
    `change`; `keep` when what is tried stays; `close` in the caller's `finally`."""

    def __init__(self, fp, console, platform: str, source: str, compiler: str, flags: list[str] | None):
        self.args = (fp, console, source, compiler, None if flags is None else list(flags))
        self.note = fp.root / STATE / "pending-settings" / f"{uuid.uuid4().hex}.json"
        self.saved = {"platform": platform, "source": source, "compiler": compiler, "flags": self.args[4]}
        self.kept = self.lost = False

    def change(self, write, *args):
        """Note the file's own settings, then `write(*args)` the ones to try, with no quit in between."""
        with _drafts:
            if _closing:
                raise Closing("decompdecomp is closing: nothing more is compiled")
            if self not in _trials:
                self.note.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.note.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.saved), encoding="utf-8")
                os.replace(tmp, self.note)
                _trials.add(self)
            return write(*args)

    def keep(self) -> None:
        """What was tried stays the file's (call before committing it)."""
        with _drafts:
            if self.lost:
                raise Closing("decompdecomp is closing: this file's own settings were put back")
            self.kept = True
            _trials.discard(self)
        self.note.unlink(missing_ok=True)

    def close(self) -> None:
        with _drafts:
            if self not in _trials:
                return
            _settings_back(*self.args)  # (raises: the note stays, for the next start)
            _trials.discard(self)
        self.note.unlink(missing_ok=True)


@contextmanager
def guard(root: Path):
    """Inside the file's lock: `hold` before writing a draft, `keep` when it stays. An error puts the file back."""
    draft = Draft(root)
    try:
        yield draft
    except BaseException:
        if draft.held is not None and not draft.overwritten():
            try:
                _put_back(*draft.held)
            except OSError:
                log.exception("could not put %s back; it is tried again at the next start", draft.held[0])
                raise
        draft.keep()
        raise
    draft.keep()


def restore_all() -> int:
    """As the app quits: take every draft still in a source file out of it, and let no more in. Returns how many."""
    global _closing
    restored = 0
    with _drafts:
        _closing = True
        for draft in list(_open):
            if draft.held is None:
                continue
            path, before = draft.held
            try:
                _put_back(path, before)
                draft.note.unlink(missing_ok=True)
            except OSError:
                log.exception("could not put %s back; it is tried again at the next start", path)
                continue
            draft.held, draft.lost = None, True
            _open.discard(draft)
            restored += 1
        for trial in list(_trials):
            try:
                _settings_back(*trial.args)
                trial.note.unlink(missing_ok=True)
            except Exception:
                log.exception("could not put %s's settings back; it is tried again at the next start", trial.args[2])
                continue
            trial.lost = True
            _trials.discard(trial)
            restored += 1
    return restored


def recover(root: Path) -> None:
    """Once a run, before the project's first compile: put back what an earlier run was stopped in the middle of."""
    with _lock:
        if str(root) in _recovered:
            return
        for note in sorted((root / STATE / "pending").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                saved = json.loads(note.read_text(encoding="utf-8"))
                path = root / saved["file"]
                if path.read_bytes() == saved["after"].encode("latin-1"):
                    _put_back(path, saved["before"].encode("latin-1"))
                    log.info("%s: took out a draft left by a compile that was cut off", saved["file"])
                else:  # changed since: someone else's work now
                    log.warning("%s changed after a compile was cut off; left as it is", saved["file"])
                note.unlink()
            except (OSError, KeyError, ValueError):
                log.exception("could not recover from %s", note)
        for note in sorted((root / STATE / "pending-settings").glob("*.json"), key=lambda p: p.stat().st_mtime,
                           reverse=True):
            try:
                _recover_settings(root, json.loads(note.read_text(encoding="utf-8")))
                note.unlink()
            except Exception:  # (a console's own error too: the note stays for the next start)
                log.exception("could not recover from %s", note)
        _recovered.add(str(root))


def _recover_settings(root: Path, saved: dict) -> None:
    from .. import consoles
    from ..forks.project import ForkProject

    fp = ForkProject(root, saved["platform"])
    _settings_back(fp, consoles.get(saved["platform"]), saved["source"], saved["compiler"], saved["flags"])
    log.info("%s: put its compiler and flags back after a try that was cut off", saved["source"])
