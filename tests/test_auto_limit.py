"""Exercise the production admission policy with deterministic system counters."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gcx.parallel import AutoLimit
from gcx.scheduler import Scheduler


class AutoLimitTests(unittest.TestCase):
    def setUp(self):
        self.tuner = AutoLimit()
        self.limit = 3
        self.idle = self.total = self.now = 0
        timer = patch("gcx.parallel.time.monotonic", side_effect=lambda:self.now)
        timer.start()
        self.addCleanup(timer.stop)
        samples = patch("gcx.parallel.system_counters")
        self.counters = samples.start()
        self.addCleanup(samples.stop)

    def step(self, cpu=40, memory=50, free=8, queued=True, busy=None, after=5):
        self.now += after
        self.idle += 100 - cpu
        self.total += 100
        self.counters.return_value = self.idle, self.total, memory, int(free*1024**3)
        self.limit = self.tuner.adjust(self.limit, self.limit if busy is None else busy, queued)
        return self.limit

    def test_sampling_cooldown_and_sustained_demand(self):
        self.assertEqual(self.step(), 3)
        self.assertIsNone(self.tuner.status["cpu"])
        self.assertEqual(self.step(after=1), 3)
        self.assertEqual(self.counters.call_count, 1)
        self.assertEqual(self.step(), 3)
        self.assertEqual(self.step(), 4)
        self.assertEqual(self.tuner.status, dict(cpu=40,memory=50,unavailable=False))
        for _ in range(20):
            self.step()
        self.assertEqual(self.limit, 10)
        self.assertEqual(self.step(cpu=93), 9)
        self.assertEqual(self.step(memory=93), 8)
        self.assertEqual(self.step(free=.8), 7)
        self.assertEqual(self.step(memory=97), 1)
        self.assertEqual(self.step(cpu=100), 1)
        self.assertEqual(self.step(queued=False), 1)
        self.assertEqual(self.step(queued=False), 2)

    def test_no_ramp_without_backlog_or_when_busy(self):
        for _ in range(4):
            self.assertEqual(self.step(queued=False), 3)
            self.assertEqual(self.step(cpu=78), 3)
            self.assertEqual(self.step(busy=2), 3)
        self.limit = 8
        self.assertEqual(self.step(queued=False, busy=0), 3)

    def test_failure_uses_default_and_recovers(self):
        self.limit = 9
        self.counters.side_effect = OSError("no counters")
        self.assertEqual(self.step(), 3)
        self.assertTrue(self.tuner.status["unavailable"])
        self.counters.side_effect = None
        self.assertEqual([self.step() for _ in range(3)], [3,3,4])
        self.assertFalse(self.tuner.status["unavailable"])

    def test_scheduler_auto_admission_and_release_without_cancel(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scheduler = Scheduler(root)
            projects = [type("Project", (), dict(linked=True, store=SimpleNamespace(key=str(root/str(i)))))()
                        for i in range(6)]
            states = {p:dict(phase="run",job=str(i),paused=False) for i,p in enumerate(projects)}
            def update(cpu=20):
                self.now += 5
                self.total += 100
                self.idle += 100-cpu
                self.counters.return_value = self.idle, self.total, 40, 8*1024**3
                scheduler.admit(states)
            try:
                scheduler.set_limit("auto")
                update()
                self.assertEqual(len(scheduler.admitted),3)
                update()
                update()
                self.assertEqual(len(scheduler.admitted),4)
                update(95)
                self.assertEqual(scheduler.limit,3)
                self.assertEqual(len(scheduler.admitted),4)
                states[projects[0]]["phase"]="done"
                update()
                self.assertEqual(len(scheduler.admitted),3)
                self.assertIn(projects[4],scheduler.waiting)
                scheduler.set_limit(5)
                update()
                self.assertEqual(len(scheduler.admitted),5)
                self.assertEqual(self.counters.call_count,5)
            finally:
                scheduler.close([])
