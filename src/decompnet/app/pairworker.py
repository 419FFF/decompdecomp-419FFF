"""Runs one pairing job of crossref in a process of its own, and exits.

Reading a game's program and assembly takes hundreds of MB for a moment, and Windows doesn't get that back from a
process that goes on living: done here, it all goes when this one ends. Reads the database only. The job comes in on
stdin and the answer leaves on stdout, both pickled, between this file and crossref alone."""

import logging
import pickle
import site
import sqlite3
import sys
from pathlib import Path


class _Store:
    """The reading half of the app's Store, which is all a pairing job asks of it."""

    def __init__(self, path: str):
        self.path = path
        self.db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=60)
        self.db.row_factory = sqlite3.Row

    def all(self, sql: str, *args):
        return self.db.execute(sql, args).fetchall()

    def one(self, sql: str, *args):
        return self.db.execute(sql, args).fetchone()


class _Net:
    def __init__(self, path: str, groups: dict):
        self.store, self._groups = _Store(path), groups

    def linked_projects(self) -> dict:
        return self._groups


def main() -> None:
    site.addsitedir(str(Path(__file__).resolve().parents[2]))  # -I: the packages this file is part of
    from decompnet.app import crossref

    answer, sys.stdout = sys.stdout.buffer, sys.stderr  # nothing but the answer may go to stdout
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    path, groups, job, proj = pickle.load(sys.stdin.buffer)
    answer.write(pickle.dumps(getattr(crossref, job)(_Net(path, groups), proj), protocol=pickle.HIGHEST_PROTOCOL))


if __name__ == "__main__":
    main()
