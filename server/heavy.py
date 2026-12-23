"""One heavy numeric solve at a time server-wide: simulation runs (server/sim/runner.py) and generative design runs
(server/gen/runner.py) take turns here. First come, first served; a waiting run stays `queued` in its own table and gives
up its place when `cancelled()` says so.

    with heavy.slot(cancelled) as ok:
        if ok:
            ...run...
"""
import threading
from collections import deque
from contextlib import contextmanager

_cond = threading.Condition()
_waiting = deque()
_busy = False


def busy():
    return _busy


@contextmanager
def slot(cancelled=lambda: False, poll=0.2):
    """Yields True when the slot is ours (and frees it afterwards), False when `cancelled()` became true while waiting."""
    global _busy
    ticket = object()
    got = False
    with _cond:
        _waiting.append(ticket)
    try:
        while not got:
            if cancelled():                 # outside the lock: it may read the database
                break
            with _cond:
                if _waiting[0] is ticket and not _busy:
                    _busy = got = True
                else:
                    _cond.wait(poll)
        with _cond:
            _waiting.remove(ticket)
            _cond.notify_all()
        ticket = None
        yield got
    finally:
        with _cond:
            if ticket is not None:
                _waiting.remove(ticket)
            if got:
                _busy = False
            _cond.notify_all()
