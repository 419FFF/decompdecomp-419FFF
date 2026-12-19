"""The files an Xbox 360 game comes in: its program (default.xex) on its own, inside a downloaded or installed
package (LIVE or PIRS: often a file with no extension), or on a disc image (.iso). A title update is such a
package holding default.xexp, or that file on its own."""

from __future__ import annotations

import struct
from pathlib import Path

from ...forks.project import ForkError
from ..xbox import xdvdfs

PACKAGES = (b"LIVE", b"PIRS")
# where a disc image's game file system starts: a trimmed image (XISO), and full dumps of the three disc formats
DISC_STARTS = (0, 0x02080000, 0x0FD90000, 0x18300000)
MAX_PROGRAM = 512 << 20


def _head(path: Path, n: int = 4) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


class Package:
    """A read-only STFS package. Its files are read where they are, one block at a time."""

    def __init__(self, f):
        self.f = f
        f.seek(0)
        head = f.read(0x1000)
        header_size, = struct.unpack_from(">I", head, 0x340)
        self.base = (header_size + 0xFFF) & ~0xFFF
        self.shift = 0 if self.base == 0xB000 else 1
        self.title = head[0x411:0x511].decode("utf-16-be", "ignore").split("\0")[0].strip()
        count, = struct.unpack_from("<H", head, 0x37C)
        start = int.from_bytes(head[0x37E:0x381], "little")
        table = b"".join(self.block(start + i) for i in range(count))
        self.files = {}
        for i in range(0, len(table), 0x40):
            e = table[i:i + 0x40]
            length = e[0x28] & 0x3F
            if not length or e[0x28] & 0x80 or struct.unpack_from(">h", e, 0x32)[0] != -1:
                continue  # empty, a folder, or inside one: the program is at the top
            self.files[e[:length].decode("latin-1").lower()] = (
                int.from_bytes(e[0x2F:0x32], "little"), struct.unpack_from(">I", e, 0x34)[0], bool(e[0x28] & 0x40))

    def block(self, n: int) -> bytes:
        at = n  # hash tables sit between every 170 blocks
        if n >= 0xAA:
            at += (n // 0xAA + 1) << self.shift
        if n >= 0x70E4:
            at += (n // 0x70E4 + 1) << self.shift
        self.f.seek(self.base + (1 << self.shift) * 0x1000 + at * 0x1000)
        return self.f.read(0x1000)

    def read(self, name: str) -> bytes:
        start, size, in_order = self.files[name]
        if not in_order or size > MAX_PROGRAM:
            raise ForkError(f"{name} is stored in pieces inside this package: extract it with another tool first")
        return b"".join(self.block(start + i) for i in range((size + 0xFFF) // 0x1000))[:size]


def _on_disc(f) -> tuple[int, int, int] | None:
    """(file system's start, sector, size) of default.xex on a disc image, or None."""
    for base in DISC_STARTS:
        f.seek(base + xdvdfs.DESCRIPTOR)
        if f.read(len(xdvdfs.MAGIC)) != xdvdfs.MAGIC:
            continue
        f.seek(base + xdvdfs.DESCRIPTOR + 0x14)
        root, size = struct.unpack("<II", f.read(8))
        found: list = []
        xdvdfs._walk(f, base, root, size, "", found)
        for e in found:
            if e.path.lower() == "default.xex" and not e.directory and e.size <= MAX_PROGRAM:
                return base, e.sector, e.size
    return None


def is_game(path: Path) -> bool:
    try:
        head = _head(path)
        if head == b"XEX2":
            return True
        with open(path, "rb") as f:
            if head in PACKAGES:
                return "default.xex" in Package(f).files
            return _on_disc(f) is not None
    except (OSError, struct.error, ValueError):
        return False


def program(path: Path) -> tuple[bytes, str]:
    """(default.xex's bytes, a title for the game) from any of the files a game comes in."""
    path = Path(path)
    head = _head(path)
    if head == b"XEX2":
        folder = path.resolve().parent
        while folder.name.lower() in ("orig", "x360", "") and folder != folder.parent:
            folder = folder.parent
        title = path.stem if path.stem.lower() != "default" else folder.name
        return path.read_bytes(), "" if folder.parent.name == "uploads" and title == folder.name else title
    with open(path, "rb") as f:
        if head in PACKAGES:
            package = Package(f)
            if "default.xex" in package.files:
                return package.read("default.xex"), package.title or path.stem
        elif found := _on_disc(f):
            base, sector, size = found
            f.seek(base + sector * xdvdfs.SECTOR)
            return f.read(size), path.stem
    raise ForkError("no default.xex found: give an Xbox 360 disc image (.iso), a game package, or default.xex itself "
                    "(a Games on Demand folder or an archive has to be unpacked first)")


def patch(path: Path) -> bytes:
    """A title update's default.xexp, from the update's package or the file on its own."""
    path = Path(path)
    if not path.is_file():
        raise ForkError(f"there is no title update file at {path}")
    head = _head(path)
    if head == b"XEX2":
        return path.read_bytes()
    if head in PACKAGES:
        with open(path, "rb") as f:
            package = Package(f)
            if "default.xexp" in package.files:
                return package.read("default.xexp")
    raise ForkError("that isn't a title update for an Xbox 360 game: it holds no default.xexp")
