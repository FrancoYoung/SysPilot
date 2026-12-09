import unittest
from types import SimpleNamespace
from unittest.mock import patch

import main
from trial_report import evaluate_gain


def metrics(latency, throughput):
    return dict(foreground_samples=30, foreground_p95_ms=latency, background_tasks_per_second=throughput,
                foreground_tasks_per_second=20, periodic_tasks=3, periodic_misses=0)


class FakeWorker:
    def __init__(self, role, core, *args, **kwargs):
        self.role = role
        self.running = True
        self.created_at = 1
        self.process = SimpleNamespace(pid=id(self), is_running=lambda: self.running)
        self.original_priority = self.priority = "Normal"

    def read_priority(self):
        return self.priority

    def set_priority(self, label):
        self.priority = label

    def stop(self):
        self.running = False

    def status(self):
        return dict(role=self.role, pid=self.process.pid, running=self.running,
                    priority=self.priority, created_at=self.created_at)


class AutoTests(unittest.TestCase):
    def setUp(self):
        storage = patch.object(main, "archive", return_value=True)
        storage.start()
        self.addCleanup(storage.stop)
        worker = patch.object(main, "Worker", FakeWorker)
        worker.start()
        self.addCleanup(worker.stop)
        self.addCleanup(main.stop_experiment)
        self.current = main.experiment = main.Experiment(0, True, automatic=True)
        self.current.snapshot = self.snapshot
        self.step(10, 0)

    def snapshot(self, **kwargs):
        c = self.current
        return dict(self.sample, baseline_p95_ms=10,
                    processes=[w.status() for w in [c.foreground, c.periodic, *c.background]])

    def step(self, latency, throughput):
        self.sample = metrics(latency, throughput)
        main.auto_step(self.current)

    def test_boundary_keep_then_control(self):
        self.step(20, 100)
        self.step(16, 85)
        self.assertEqual(self.current.phase, "kept")
        self.assertTrue(all(w.priority == "Below Normal" for w in self.current.background))
        self.step(16, 85)
        self.assertEqual(self.current.phase, "rollback")
        self.assertTrue(all(w.running and w.priority == "Normal" for w in self.current.background))
        self.step(21, 99)
        self.assertIsNone(main.experiment)
        self.assertEqual(main.auto_result()["status"], "completed")
        self.assertEqual(main.auto_result()["diagnosis"]["current"], 20)
        self.assertEqual(len(main.auto_result()["samples"]), 4)
        self.assertTrue(all(not w.running for w in self.current.background))

    def test_too_much_loss(self):
        self.step(20, 100)
        self.step(10, 84)
        self.assertEqual(self.current.phase, "rollback")
        self.assertFalse(self.current.auto["verdict"]["keep"])

    def test_missing_latency(self):
        self.step(20, 100)
        self.step(None, 100)
        self.assertEqual(self.current.phase, "rollback")
        self.assertIsNone(self.current.auto["verdict"]["gain"])

    def test_low_gain_and_zero_baseline(self):
        self.assertFalse(evaluate_gain(metrics(20, 100), metrics(19, 100))["keep"])
        self.assertFalse(evaluate_gain(metrics(20, 0), metrics(10, 100))["keep"])

    def test_sparse_window_cannot_keep(self):
        before = dict(metrics(20, 100), foreground_samples=1)
        self.assertFalse(evaluate_gain(before, metrics(10, 100))["keep"])

    def test_no_contention(self):
        self.step(11, 100)
        self.assertEqual(main.auto_result()["status"], "skipped")
        self.assertEqual(main.auto_result()["diagnosis"]["decision"], "NO_OP")
        self.assertIsNone(main.experiment)
        self.assertNotIn("pids", main.auto_result())

    def test_early_exit(self):
        self.current.background[0].stop()
        self.step(20, 100)
        self.assertEqual(main.auto_result()["status"], "failed")
        self.assertIsNone(main.experiment)
        self.assertNotIn("pids", main.auto_result())

    def test_manual_stop(self):
        self.step(20, 100)
        main.stop_experiment()
        self.assertEqual(main.auto_result()["status"], "cancelled")
        self.assertEqual(main.auto_result()["final_phase"], "adjusted")
        self.assertTrue(self.current.cancel.is_set())
        self.assertTrue(all(w.priority == "Normal" and not w.running for w in self.current.background))

    def test_manual_actions_blocked(self):
        with self.assertRaises(main.HTTPException):
            main.release_pressure()
