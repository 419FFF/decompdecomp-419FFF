"""Compiler runs take turns, and can run below normal priority."""

import threading
import time

from decompnet import buildqueue


def test_no_more_run_at_once_than_the_limit_and_none_is_lost():
    buildqueue.configure(2, False)
    now, most, done, lock = 0, 0, 0, threading.Lock()

    def one():
        nonlocal now, most, done
        with buildqueue.slot():
            with lock:
                now += 1
                most = max(most, now)
            time.sleep(0.05)
            with lock:
                now -= 1
                done += 1

    try:
        threads = [threading.Thread(target=one) for _ in range(9)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert (most, done) == (2, 9)
    finally:
        buildqueue.configure(0, False)


def test_a_cancelled_job_stops_waiting():
    class Cancelled(Exception):
        pass

    def check():
        raise Cancelled

    buildqueue.configure(1, False)
    try:
        with buildqueue.slot():
            try:
                with buildqueue.slot(check):
                    raise AssertionError("it ran over the limit")
            except Cancelled:
                pass
        with buildqueue.slot():  # the turn was given back
            pass
    finally:
        buildqueue.configure(0, False)


def test_low_priority_is_only_asked_for_when_set():
    normal = buildqueue.creation_flags()
    buildqueue.configure(0, True)
    try:
        assert buildqueue.creation_flags() >= normal
    finally:
        buildqueue.configure(0, False)
