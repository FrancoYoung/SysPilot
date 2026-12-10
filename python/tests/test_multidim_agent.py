import unittest
from types import SimpleNamespace
from unittest.mock import patch

import diagnosis
import intent
import main


def _metrics(latency, throughput, memory_mb=320.0):
    return dict(
        foreground_samples=30,
        foreground_p95_ms=latency,
        background_tasks_per_second=throughput,
        background_memory_mb=memory_mb,
        foreground_tasks_per_second=20,
        periodic_tasks=3,
        periodic_misses=0,
    )


class FakeMultiDimWorker:
    def __init__(self, role, core, *args, **kwargs):
        self.role = role
        self.core = core
        self.original_core = core
        self.running = True
        self.created_at = 1
        self.process = SimpleNamespace(pid=id(self), is_running=lambda: self.running)
        self.original_priority = self.priority = "Normal"
        self.eco_qos = False
        self.original_memory_priority = self.memory_priority = 5
        self.trimmed = False

    def read_priority(self):
        return self.priority

    def set_priority(self, label):
        self.priority = label

    def set_core(self, core):
        self.core = core

    def set_eco_qos(self, enabled):
        self.eco_qos = enabled

    def set_memory_priority(self, level):
        self.memory_priority = level

    def trim_memory(self):
        self.trimmed = True

    def stop(self):
        self.running = False

    def status(self):
        return dict(
            role=self.role,
            pid=self.process.pid,
            running=self.running,
            priority=self.priority,
            original_priority=self.original_priority,
            core=self.core,
            original_core=self.original_core,
            eco_qos=self.eco_qos,
            memory_priority=self.memory_priority,
            memory_mb=20.0 if self.trimmed else 160.0,
            created_at=self.created_at,
        )


class MultiDimAgentTests(unittest.TestCase):
    def test_natural_scenarios_intent_parsing(self):
        cases = [
            ("我在开会共享屏幕，后台别把界面卡住，但也别停后台", "balanced"),
            ("电脑内存快满了，把后台冷内存腾出来", "memory"),
            ("我要离开工位半小时，全力跑后台任务，界面卡点无所谓", "background"),
            ("开着 6 个后台别把前台界面卡住", "foreground"),
        ]
        for text, expected in cases:
            limits = intent.extract_constraints(text)
            self.assertIsNotNone(limits, text)
            parsed = intent.local_intent(text, limits)
            self.assertIsNotNone(parsed, text)
            self.assertEqual(parsed["objective"], expected, text)

    def test_multidim_candidates_include_isolation_and_memory(self):
        workers = [
            {"role": "background", "pid": 101, "created_at": 1, "priority": "Normal", "original_priority": "Normal", "core": 0},
            {"role": "background", "pid": 102, "created_at": 1, "priority": "Normal", "original_priority": "Normal", "core": 0},
        ]
        evidence = {
            "phase": "pressure",
            "core": 0,
            "available_cores": [0, 1, 2, 3],
            "baseline_p95_ms": 20.0,
            "foreground_p95_ms": 95.0,
            "background_tasks_per_second": 24.0,
            "background_memory_mb": 320.0,
            "periodic_tasks": 3,
            "periodic_misses": 1,
            "minimum_increase": 0.2,
        }
        candidates = diagnosis.intent_candidates(evidence, workers, [])
        self.assertIn("DOWNGRADE_BACKGROUND", candidates)
        self.assertIn("ISOLATE_AND_TRIM", candidates)
        self.assertIn("MIGRATE_BACKGROUND_CORES", candidates)
        self.assertIn("TRIM_BACKGROUND_MEMORY", candidates)
        self.assertEqual(candidates["ISOLATE_AND_TRIM"]["targets"][0]["suggested_core"], 2)
        self.assertTrue(candidates["ISOLATE_AND_TRIM"]["targets"][0]["trim_memory"])

    def test_auto_replan_after_strategy_a_starves_background(self):
        with patch.object(main, "archive", return_value=True), patch.object(main, "Worker", FakeMultiDimWorker):
            current = main.experiment = main.Experiment(0, True, automatic=True, replan_core=7)
            self.addCleanup(main.stop_experiment)
            sample_box = {"data": _metrics(20, 0, 0)}

            def fake_snapshot(measurement_started=None, **kwargs):
                base = dict(
                    sample_box["data"],
                    baseline_p95_ms=20,
                    core=current.core,
                    processes=[w.status() for w in [current.foreground, current.periodic, *current.background]],
                )
                if measurement_started is not None:
                    base["foreground_p95_ms"] = None
                return base

            current.snapshot = fake_snapshot

            # 1. Idle -> Pressure
            main.auto_step(current)
            self.assertEqual(current.phase, "pressure")

            # 2. Pressure -> Strategy A (DOWNGRADE_BACKGROUND)
            sample_box["data"] = _metrics(120, 30, 320)
            main.auto_step(current)
            self.assertEqual(current.phase, "adjusted")
            self.assertTrue(all(w.priority == "Below Normal" for w in current.background))

            # 3. Strategy A starves background (loss 90% > 15%) -> Agent reflects and Re-plans Strategy B!
            sample_box["data"] = _metrics(24, 3, 320)
            main.auto_step(current)
            self.assertEqual(current.phase, "replan")
            self.assertIn("attempt_1", current.auto)
            self.assertIn("replan", current.auto)
            self.assertTrue(all(w.priority == "Normal" and w.core == 7 and w.trimmed and w.memory_priority == 1 for w in current.background))

            # 4. Strategy B succeeds (latency 22ms = 81.7% gain, throughput 29 = 3.3% loss, memory freed 280 MiB) -> kept!
            sample_box["data"] = _metrics(22, 29, 40)
            main.auto_step(current)
            self.assertEqual(current.phase, "kept")
            self.assertTrue(current.auto["verdict"]["keep"])
            self.assertEqual(current.auto["verdict"]["memory_freed_mb"], 280.0)

            # 5. Kept -> Rollback (all dimensions restored cleanly)
            main.auto_step(current)
            self.assertEqual(current.phase, "rollback")
            self.assertTrue(all(w.core == 0 and not w.eco_qos and w.memory_priority == 5 for w in current.background))

            # 6. Rollback -> Completed
            sample_box["data"] = _metrics(115, 29, 40)
            main.auto_step(current)
            self.assertIsNone(main.experiment)
            self.assertEqual(main.auto_result()["status"], "completed")
            self.assertTrue(main.auto_result()["verdict"]["keep"])
