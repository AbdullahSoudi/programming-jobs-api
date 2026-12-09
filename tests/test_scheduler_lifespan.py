"""Exercise scheduler lifecycle with mocked database and collection work only."""
import asyncio
from datetime import datetime, timezone
import threading
import unittest
from unittest.mock import patch

from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_MAX_INSTANCES
from apscheduler.schedulers.background import BackgroundScheduler

import app


class SchedulerLifespanTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_fetch_uses_the_same_single_flight_guard_as_later_runs(self):
        started = threading.Event()
        release = threading.Event()
        completed = threading.Event()
        overlap_rejected = threading.Event()
        lock = threading.Lock()
        counts = {"calls": 0, "active": 0, "peak": 0}
        schedulers = []

        def fake_fetch():
            with lock:
                counts["calls"] += 1
                counts["active"] += 1
                counts["peak"] = max(counts["peak"], counts["active"])
            started.set()
            try:
                if not release.wait(5):
                    raise AssertionError("Test did not release its fake fetch")
            finally:
                with lock:
                    counts["active"] -= 1

        def make_scheduler():
            scheduler = BackgroundScheduler(timezone="UTC")
            scheduler.add_listener(lambda _event: overlap_rejected.set(), EVENT_JOB_MAX_INSTANCES)
            scheduler.add_listener(lambda _event: completed.set(), EVENT_JOB_EXECUTED)
            schedulers.append(scheduler)
            return scheduler

        with patch.object(app, "init_db") as initialize, \
                patch.object(app, "run_fetch_pipeline", fake_fetch), \
                patch.object(app, "BackgroundScheduler", make_scheduler):
            try:
                async with app.lifespan(app.app):
                    initialize.assert_called_once_with()
                    self.assertTrue(await asyncio.to_thread(started.wait, 2), "Initial fetch did not start promptly")
                    scheduler = schedulers[0]
                    # Model the next interval arriving while the startup fetch
                    # is still running, without waiting twenty minutes.
                    scheduler.modify_job("fetch_pipeline", next_run_time=datetime.now(timezone.utc))
                    scheduler.wakeup()
                    self.assertTrue(await asyncio.to_thread(overlap_rejected.wait, 2))
                    with lock:
                        self.assertEqual(counts["calls"], 1)
                        self.assertEqual(counts["peak"], 1)
                    release.set()
                    self.assertTrue(await asyncio.to_thread(completed.wait, 2))
                    # Releasing a long fetch must not permanently block the job.
                    completed.clear()
                    scheduler.modify_job("fetch_pipeline", next_run_time=datetime.now(timezone.utc))
                    scheduler.wakeup()
                    self.assertTrue(await asyncio.to_thread(completed.wait, 2))
                    with lock:
                        self.assertEqual(counts["calls"], 2)
                        self.assertEqual(counts["peak"], 1)
                self.assertFalse(scheduler.running)
            finally:
                release.set()
                for scheduler in schedulers:
                    if scheduler.running:
                        scheduler.shutdown(wait=True)

    async def test_each_lifespan_has_a_fresh_scheduler_and_stops_on_exception(self):
        schedulers = []
        finished = threading.Event()

        def make_scheduler():
            scheduler = BackgroundScheduler(timezone="UTC")
            scheduler.add_listener(lambda _event: finished.set(), EVENT_JOB_EXECUTED)
            schedulers.append(scheduler)
            return scheduler

        with patch.object(app, "init_db"), \
                patch.object(app, "run_fetch_pipeline", lambda: None), \
                patch.object(app, "BackgroundScheduler", make_scheduler):
            for attempt in range(2):
                finished.clear()
                with self.assertRaisesRegex(RuntimeError, "lifespan failure"):
                    async with app.lifespan(app.app):
                        self.assertTrue(await asyncio.to_thread(finished.wait, 2))
                        raise RuntimeError("lifespan failure")
                self.assertFalse(schedulers[attempt].running)
        self.assertEqual(len(schedulers), 2)
        self.assertIsNot(schedulers[0], schedulers[1])


if __name__ == "__main__":
    unittest.main()
