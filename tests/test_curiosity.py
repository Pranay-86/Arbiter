"""
The background scheduler.

Originally this suite also covered the first Curiosity Engine — daily
session budgets, single-topic research, "studied" bookkeeping. That design
was replaced (it produced trivia), so those assertions were testing
behaviour that no longer exists and have moved to `test_learning.py`, which
covers the work Arbiter actually does now.

What remains here is the scheduler itself, which is a separate concern and
worth testing on its own: it is the piece that was inert for months because
the original could not be stopped once started.
"""

import time


def run(t):
    from core.scheduler import (Scheduler, note_interaction,
                                seconds_since_interaction, system_is_quiet)

    t.section("startable, and — unlike the legacy one — stoppable")
    calls = []
    s = Scheduler(lambda: calls.append(1), idle_seconds=0.05,
                  poll_seconds=0.02, name="test")
    s.start()
    t.check("thread is running", s.running)
    time.sleep(0.3)
    t.check("job actually fired", len(calls) > 0, len(calls))
    started = time.time()
    stopped = s.stop(timeout=3)
    elapsed = time.time() - started
    t.check("stop() succeeds", stopped)
    t.check("stop() is prompt, not a poll-interval wait", elapsed < 1.0, elapsed)
    t.check("thread really gone", not s.running)
    t.check("double stop is safe", s.stop(timeout=1))
    t.check("restartable after stopping", s.start().running)
    s.stop()

    t.section("respects user presence")
    note_interaction()
    t.check("interaction resets the idle clock", seconds_since_interaction() < 0.5)
    before = len(calls)
    busy = Scheduler(lambda: calls.append("should-not-run"),
                     idle_seconds=999, poll_seconds=0.02, name="busy")
    busy.start()
    time.sleep(0.2)
    busy.stop()
    t.check("does not run while the user is active", len(calls) == before)

    t.section("a crashing job disables itself")
    def _boom():
        raise RuntimeError("boom")
    crashy = Scheduler(_boom, idle_seconds=0, poll_seconds=0.02, name="crashy")
    crashy.start()
    time.sleep(0.4)
    t.check("stops rather than looping forever", not crashy.running, crashy.status())
    t.check("failures recorded", crashy.failures >= 3, crashy.failures)
    t.check("last error captured", bool(crashy.last_error), crashy.last_error)
    crashy.stop()

    t.section("idle check is cheap enough to poll")
    # cpu_percent(interval=0.5) sleeps half a second per call, which made a
    # 0.1s poll actually take 0.6s. The non-blocking form must be used.
    start = time.time()
    for _ in range(5):
        system_is_quiet()
    elapsed = time.time() - start
    t.check("five idle checks take well under a second", elapsed < 0.5, elapsed)

    t.section("status reporting")
    s2 = Scheduler(lambda: None, idle_seconds=1, poll_seconds=0.05, name="reporter")
    status = s2.status()
    t.check("reports name", status["name"] == "reporter")
    t.check("reports not-running before start", status["running"] is False)
    s2.start()
    t.check("reports running after start", s2.status()["running"] is True)
    t.check("exposes idle threshold", s2.status()["idle_seconds"] == 1)
    s2.stop()
