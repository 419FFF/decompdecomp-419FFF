"""A slow look kept for the GUI. Some of /api/state is hundreds of small file checks, and each gives up Python's lock:
beside one busy thread (matching in the background) 40 ms of them took 6 s. So the last answer is served, and it's
looked at again in the background once it's old; a change the app knows of (`key`) is looked at before answering."""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("decompdecomp")


class Cached:
    def __init__(self, look, fresh: float = 15.0):
        self.look, self.fresh = look, fresh
        self.value, self.key, self.at = None, None, 0.0
        self._looking = threading.Lock()

    def get(self, key=None):
        if self.at and key == self.key:
            if time.monotonic() - self.at > self.fresh and self._looking.acquire(blocking=False):
                threading.Thread(target=self._again, args=(key,), daemon=True, name="cached-look").start()
            return self.value
        with self._looking:
            if not self.at or key != self.key:  # (another request may just have looked)
                self._keep(key)
            return self.value

    def _keep(self, key) -> None:
        value = self.look()
        self.value, self.key, self.at = value, key, time.monotonic()

    def _again(self, key) -> None:
        try:
            self._keep(key)
        except Exception:  # the last answer stays; the next request tries again
            log.exception("looking again failed")
        finally:
            self._looking.release()
