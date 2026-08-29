"""
Background scheduler — runs work when the user is idle.

The original version (now `legacy/scheduler.py`) was never started by
anything, and could not have been: it looped with a bare `time.sleep()` and
no way to stop, so starting it would have blocked its thread forever and
made shutdown impossible. This is a rewrite rather than a repair.

Design:
  * a daemon thread, so a forgotten scheduler can never hold the process open
  * a `threading.Event` for sleeping, so `stop()` wakes it immediately
    instead of waiting out the interval
  * idle detection based on when the user last interacted, with an optional
    CPU check, so background work never competes with the user
  * every callback wrapped — a crashing job disables itself and logs, it
    does not take the thread down silently
"""

import threading
import time

from config.config_loader import cfg
from core.logger import get_logger

logger = get_logger("scheduler")

# Updated by the interfaces on every user message.
_last_interaction = time.time()
_interaction_lock = threading.Lock()


def note_interaction():
    """Record that the user just did something. Called by CLI and web."""
    global _last_interaction
    with _interaction_lock:
        _last_interaction = time.time()


def seconds_since_interaction() -> float:
    with _interaction_lock:
        return time.time() - _last_interaction


_cpu_primed = False


def system_is_quiet() -> bool:
    """
    True if the machine looks idle enough for background work.

    Uses psutil's non-blocking form (`interval=None`), which reports usage
    since the previous call. The obvious version, `cpu_percent(interval=0.5)`,
    *sleeps for half a second every time* — fine once, wasteful in a loop
    that polls forever, and it made the poll interval a lie (a 0.1s poll
    actually took 0.6s). The first non-blocking call always returns 0.0, so
    it is primed once at import and the answer is only trusted afterwards.

    CPU is checked only if psutil is present; a missing dependency must not
    stop the scheduler working, so it reads as "quiet".
    """
    global _cpu_primed
    threshold = cfg.get("system.idle_cpu_threshold", 10)
    try:
        import psutil
        if not _cpu_primed:
            psutil.cpu_percent(interval=None)   # prime; first call is meaningless
            _cpu_primed = True
            return True
        return psutil.cpu_percent(interval=None) < threshold
    except Exception:
        return True


class Scheduler:
    """
    Calls `job()` whenever the user has been idle for `idle_seconds`.

    Not a cron: it is deliberately "run when nobody is looking" rather than
    "run at 3am", because the point is to use spare capacity without ever
    competing with the person at the keyboard.
    """

    def __init__(self, job, idle_seconds=None, poll_seconds=30, name="scheduler"):
        self.job = job
        self.idle_seconds = idle_seconds if idle_seconds is not None else \
            cfg.get("system.idle_threshold", 300)
        self.poll_seconds = poll_seconds
        self.name = name

        self._stop = threading.Event()
        self._thread = None
        self.runs = 0
        self.failures = 0
        self.last_run = None
        self.last_error = None

    # ------------------------------------------------------------------ #

    def start(self):
        if self._thread and self._thread.is_alive():
            logger.warning("Scheduler %s already running", self.name)
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name=self.name,
                                        daemon=True)
        self._thread.start()
        logger.info("Scheduler %s started (idle threshold %ss)",
                    self.name, self.idle_seconds)
        return self

    def stop(self, timeout=5):
        """Ask the thread to finish. Returns True if it did."""
        self._stop.set()                      # wakes the wait() immediately
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
            alive = self._thread.is_alive()
            if alive:
                logger.warning("Scheduler %s did not stop within %ss "
                               "(a job is probably still running)",
                               self.name, timeout)
            return not alive
        return True

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ------------------------------------------------------------------ #

    def _loop(self):
        while not self._stop.is_set():
            # wait() returns True the moment stop() is called, so shutdown
            # never has to wait out a poll interval.
            if self._stop.wait(self.poll_seconds):
                break
            try:
                if not self._should_run():
                    continue
                self.runs += 1
                self.last_run = time.time()
                logger.info("Scheduler %s: user idle %.0fs — running job",
                            self.name, seconds_since_interaction())
                self.job()
            except Exception as exc:
                self.failures += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("Scheduler %s job failed", self.name)
                if self.failures >= 3:
                    logger.error("Scheduler %s: 3 consecutive failures — "
                                 "stopping to avoid a crash loop", self.name)
                    break
            else:
                self.failures = 0
        logger.info("Scheduler %s stopped", self.name)

    def _should_run(self) -> bool:
        if seconds_since_interaction() < self.idle_seconds:
            return False
        return system_is_quiet()

    def status(self) -> dict:
        return {
            "name": self.name,
            "running": self.running,
            "runs": self.runs,
            "failures": self.failures,
            "last_run": self.last_run,
            "last_error": self.last_error,
            "idle_seconds": self.idle_seconds,
            "seconds_since_interaction": round(seconds_since_interaction(), 1),
        }
