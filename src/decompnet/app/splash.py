"""The loading window: shown while the app starts (Windows), gone when its real window is on screen.

A program of its own (tkinter, nothing else of the app's: it has to be up in a fraction of a second). It ends when a
visible window titled like the app belongs to this Python's pythonw, when the app that started it ends (its stdin
closes), or after GIVE_UP_SECONDS.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import tkinter
from ctypes import wintypes

TITLE = "decompdecomp"
GIVE_UP_SECONDS = 45
BACKGROUND, TEXT, MUTED, ACCENT = "#12110d", "#f4f1e8", "#9b978a", "#ffd829"


def app_window_shown() -> bool:
    """Whether the app's own window is visible: another process of this same Python, with the app's title."""
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    kernel.OpenProcess.restype = wintypes.HANDLE
    mine = os.path.normcase(os.path.dirname(sys.executable))
    found = []

    def look(window, _):
        if not user.IsWindowVisible(window):
            return True
        title = ctypes.create_unicode_buffer(64)
        user.GetWindowTextW(window, title, 64)
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if title.value != TITLE or pid.value == os.getpid():
            return True
        process = kernel.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if process:
            path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
            if kernel.QueryFullProcessImageNameW(wintypes.HANDLE(process), 0, path, ctypes.byref(size)):
                if os.path.normcase(os.path.dirname(path.value)) == mine:
                    found.append(window)
            kernel.CloseHandle(wintypes.HANDLE(process))
        return not found

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(look)
    user.EnumWindows(callback, 0)
    return bool(found)


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on a scaled screen
    except (AttributeError, OSError):
        pass
    root = tkinter.Tk()
    root.title(f"{TITLE} is starting")
    root.overrideredirect(True)
    scale = root.winfo_fpixels("1i") / 96
    width, height = int(360 * scale), int(150 * scale)
    root.geometry(f"{width}x{height}+{(root.winfo_screenwidth() - width) // 2}+{(root.winfo_screenheight() - height) // 2}")
    root.configure(background=BACKGROUND, highlightthickness=1, highlightbackground="#35332b")
    tkinter.Label(root, text=TITLE, background=BACKGROUND, foreground=TEXT,
                  font=("Segoe UI", 18, "bold")).pack(pady=(int(28 * scale), 0))
    tkinter.Label(root, text="Starting…", background=BACKGROUND, foreground=MUTED, font=("Segoe UI", 10)).pack()
    track = tkinter.Canvas(root, width=int(240 * scale), height=int(4 * scale), background="#2a2820",
                           highlightthickness=0)
    track.pack(pady=int(18 * scale))
    bar = track.create_rectangle(0, 0, int(60 * scale), int(4 * scale), fill=ACCENT, width=0)

    gone = threading.Event()

    def watch_app() -> None:  # the pipe from the app: it closes when the app ends, however it ends
        try:
            while sys.stdin and sys.stdin.read(1):
                pass
        except (OSError, ValueError):
            pass
        gone.set()

    threading.Thread(target=watch_app, daemon=True).start()
    started = time.monotonic()

    def tick(step: int = 0) -> None:
        travel = int(180 * scale)
        at = abs((step * int(6 * scale)) % (2 * travel) - travel)
        track.coords(bar, at, 0, at + int(60 * scale), int(4 * scale))
        if gone.is_set() or time.monotonic() - started > GIVE_UP_SECONDS or (step % 6 == 0 and app_window_shown()):
            root.destroy()
            return
        root.after(30, tick, step + 1)

    tick(1)
    root.mainloop()


if __name__ == "__main__":
    main()
