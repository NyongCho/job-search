"""Wall-clock boundaries for the Linux scheduled CLI and its synchronous source reads."""
import signal
import time
from contextlib import contextmanager


PRERUN_SECONDS = 3500
PUBLISH_SECONDS = 120  # Two SQLite writer locks (30s each), digest and subprocess exit.
VERIFY_SECONDS = 120
MIN_MODEL_SECONDS = 300


class BudgetExpired(Exception):
    pass


@contextmanager
def before(deadline):
    """Interrupt a blocking source/collection call on the scheduled CLI's main thread."""
    if deadline is None:
        yield
        return
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise BudgetExpired

    def expire(*_):
        raise BudgetExpired

    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, remaining)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
