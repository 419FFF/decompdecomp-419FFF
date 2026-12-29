"""Export or verify site/consoles.json from decompnet.consoles.

Usage:
    uv run python -m decompnet.consoles --write   # write site/consoles.json
    uv run python -m decompnet.consoles --check   # fail if site/consoles.json is stale
    uv run python -m decompnet.consoles           # print manifest JSON to stdout
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import site_manifest

ROOT = Path(__file__).resolve().parents[3]
TARGET = ROOT / "site" / "consoles.json"


def render() -> str:
    return json.dumps(site_manifest(), indent=2, sort_keys=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export or verify site/consoles.json from decompnet.consoles.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--write", action="store_true", help="Write site/consoles.json in the repository root.")
    group.add_argument("--check", action="store_true", help="Exit non-zero if site/consoles.json is out of date.")
    args = parser.parse_args(argv)

    expected = render()
    if args.check:
        if not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != expected:
            print("site/consoles.json is out of date; run: uv run python -m decompnet.consoles --write",
                  file=sys.stderr)
            return 1
        return 0

    if args.write:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(expected, encoding="utf-8", newline="\n")
        print(f"Wrote {TARGET.relative_to(ROOT)}")
        return 0

    sys.stdout.write(expected)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
