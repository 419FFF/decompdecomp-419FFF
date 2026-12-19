"""File helpers for Windows, where replacing a file fails (WinError 5/32) while a build, a scanner or an indexer has
it open for a moment."""

from __future__ import annotations

import os
import time
from pathlib import Path


def replace_file(tmp: Path, path: Path, seconds: float = 8.0) -> None:
    """tmp.replace(path), tried again for a few seconds when the target is held open. Last resort: write the text over
    the target in place (a reader may then see it half written, which is better than the whole run stopping)."""
    deadline = time.monotonic() + seconds
    delay = 0.02
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                break
            time.sleep(delay)
            delay = min(delay * 2, 0.5)
    path.write_bytes(Path(tmp).read_bytes())
    try:
        os.unlink(tmp)
    except OSError:
        pass
