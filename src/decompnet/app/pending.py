"""A compile writes an agent's draft into the real source file, builds it, and takes it out again when it isn't kept.
Anything that ends the app or the compile in between (quitting, a crash, an error) left the draft there: it broke the
file's build, and with it every matched function in it. So the file as it was is noted on disk first, and put back
when the compile ends with an error, or, after a quit or crash, before the project is next compiled.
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

    def hold(self, root: Path, path: Path, after: str) -> None:
        """Before `after` is written to `path`: note what is there now."""
        try:
            before = path.read_bytes()
        except FileNotFoundError:
            return
        self.held = (path, before)
        self.note.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.note.with_suffix(".tmp")
        tmp.write_text(json.dumps({"file": path.relative_to(root).as_posix(), "before": before.decode("latin-1"),
                                   "after": _as_written(after).decode("latin-1")}), encoding="utf-8")
        os.replace(tmp, self.note)

    def keep(self) -> None:
        """The file is to stay as it is now (a match, or a better try): nothing to put back."""
        self.held = None
        try:
            self.note.unlink(missing_ok=True)
        except OSError:
            log.warning("could not remove %s", self.note)


@contextmanager
def guard(root: Path):
    """Inside the file's lock: `hold` before writing a draft, `keep` when it stays. An error puts the file back."""
    draft = Draft(root)
    try:
        yield draft
    except BaseException:
        if draft.held is not None:
            try:
                _put_back(*draft.held)
            except OSError:
                log.exception("could not put %s back; it is tried again at the next start", draft.held[0])
                raise
        draft.keep()
        raise
    draft.keep()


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
        _recovered.add(str(root))
