"""Runs one objdiff comparison in a process of its own, and exits (objdiff.diff says why).

The job comes in on stdin and the answer leaves on stdout, both pickled, between this file and objdiff alone."""

import pickle
import site
import sys
from pathlib import Path


def main() -> None:
    site.addsitedir(str(Path(__file__).resolve().parents[2]))  # -I: the packages this file is part of
    from decompnet.forks import objdiff

    answer, sys.stdout = sys.stdout.buffer, sys.stderr  # nothing but the answer may go to stdout
    try:
        said = (True, objdiff._diff(*pickle.load(sys.stdin.buffer)))
    except objdiff.ObjdiffError as e:
        said = (False, str(e))
    answer.write(pickle.dumps(said, protocol=pickle.HIGHEST_PROTOCOL))


if __name__ == "__main__":
    main()
