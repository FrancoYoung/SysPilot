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
        self.process = SimpleNamespace(pid=id(self), is_running=lambda: self.running, cpu_affinity=lambda: [self.core])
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
            self.assertNotIn("adjusted", current.auto["samples"])
            self.assertNotIn("verdict", current.auto)
            self.assertEqual(current.auto["frames"]["attempt_1"][-1]["priority"], "Below Normal")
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
            frames = main.auto_result()["frames"]
            self.assertEqual([frames[k][-1]["core"] for k in ("pressure", "attempt_1", "adjusted", "rollback")], [0, 0, 7, 0])
            self.assertEqual(set(frames), set(main.auto_result()["samples"]))


class VerifiedExecutionTests(unittest.TestCase):
    def setUp(self):
        self.archive = self.enterContext(patch.object(main, "archive", return_value=True))
        self.enterContext(patch.object(main, "Worker", FakeMultiDimWorker))
        self.thread = self.enterContext(patch.object(main, "Thread"))
        self.addCleanup(main.stop_experiment)
        c = self.current = main.experiment = main.Experiment(0, True)
        c.apply_pressure(2)
        c.snapshot = lambda **kw: dict(
            _metrics(120, 30), processes=[w.status() for w in [c.foreground, c.periodic, *c.background]],
            comparison={"pressure": _metrics(120, 30)}, trial=c.trial, can_apply=c.can_apply(),
        )
        self.request = main.TrialRequest(analysis_id="verified")
        c.analysis = dict(
            analysis_id="verified", evidence={"phase": "pressure"}, decision="ISOLATE_AND_TRIM",
            intent={"objective": "balanced", "constraints": {}},
            targets=[dict(w.status(), suggested_core=2, suggested_memory_priority=1,
                          suggested_eco_qos=True, trim_memory=True) for w in c.background],
        )
        c.start_trial("verified")
        c.finish_trial("completed", _metrics(30, 35))
        self.assertTrue(c.can_apply())

    def test_reapply_preserves_report_until_explicit_revert(self):
        c = self.current
        original = c.trial["report"]
        main.apply_verified(self.request)
        self.assertFalse(c.can_apply())
        self.assertEqual(c.trial["execution"]["status"], "active")
        self.assertTrue(all(w.core == 2 and w.eco_qos and w.memory_priority == 1 for w in c.background))
        self.thread.assert_called_once()  # only the five-second trial owns a timer
        with self.assertRaises(main.HTTPException):
            main.apply_verified(self.request)
        with self.assertRaises(main.HTTPException):
            main.revert_verified(main.TrialRequest(analysis_id="stale"))
        main.revert_verified(self.request)
        self.assertIs(original, c.trial["report"])
        self.assertTrue(c.can_apply())
        self.assertTrue(all(w.running and w.core == 0 and not w.eco_qos and w.memory_priority == 5 for w in c.background))
        # Re-archives same record_id so H2 history merges sustained execution audit metadata
        self.assertEqual(self.archive.call_count, 2)
        main.apply_verified(self.request)
        self.assertEqual(c.trial["execution"]["status"], "active")

    def test_only_passed_current_trial_with_unchanged_targets_can_execute(self):
        c = self.current
        for status in ("partial", "unknown", "not_met"):
            c.trial["report"]["status"] = status
            with self.assertRaises(main.HTTPException):
                main.apply_verified(self.request)
        c.trial["report"]["status"] = "met"
        with self.assertRaises(main.HTTPException):
            main.apply_verified(main.TrialRequest(analysis_id="stale"))
        c.background[-1].created_at += 1
        with self.assertRaises(main.HTTPException):
            main.apply_verified(self.request)
        self.assertFalse(c.trial_changes)
        self.assertEqual(c.background[0].core, 0)

    def test_stop_restores_every_target_before_first_worker_exits(self):
        c = self.current
        main.apply_verified(self.request)
        with self.assertRaises(main.HTTPException):
            main.stop_experiment(main.StopRequest(experiment_id="stale"))
        first = c.background[0]
        stop = first.stop

        def check_then_stop():
            self.assertTrue(all(w.core == 0 and w.memory_priority == 5 and not w.eco_qos for w in c.background))
            stop()

        first.stop = check_then_stop
        result = main.stop_experiment(main.StopRequest(experiment_id=c.id))["final_snapshot"]
        self.assertEqual(result["trial"]["execution"]["status"], "restored")
        self.assertTrue(all(r["running"] for r in result["processes"]))
        self.assertTrue(all(not w.running for w in [c.foreground, c.periodic, *c.background]))
        self.assertIsNone(main.experiment)

    def test_release_restores_before_removing_background_and_blocks_reuse(self):
        c = self.current
        main.apply_verified(self.request)
        workers = list(c.background)
        main.release_pressure()
        self.assertEqual(c.phase, "recovery")
        self.assertTrue(all(w.core == 0 and not w.running for w in workers))
        self.assertTrue(c.foreground.running)
        with self.assertRaises(main.HTTPException):
            main.apply_verified(self.request)

    def test_partial_apply_rolls_back_and_failed_restore_can_be_retried(self):
        c = self.current
        with patch.object(c.background[-1], "trim_memory", side_effect=RuntimeError):
            with self.assertRaises(main.HTTPException):
                main.apply_verified(self.request)
        self.assertEqual(c.trial["execution"]["status"], "failed")
        self.assertTrue(all(w.core == 0 and not w.eco_qos for w in c.background))
        main.apply_verified(self.request)
        with patch.object(c.background[-1], "set_core", side_effect=RuntimeError):
            with self.assertRaises(main.HTTPException):
                main.revert_verified(self.request)
        self.assertFalse(c.can_apply())
        self.assertEqual(c.trial["execution"]["status"], "restore_failed")
        main.revert_verified(self.request)
        self.assertTrue(c.can_apply())
        self.assertTrue(all(w.core == 0 and not w.eco_qos for w in c.background))

    def test_negated_kill_phrase_is_not_blocked_as_unsupported(self):
        self.assertFalse(intent.unsupported_intent("我等会要腾讯会议共享屏幕，后台有编译任务很占CPU，帮我保住会议流畅但别把编译杀掉"))
        self.assertFalse(intent.unsupported_intent("不要杀死后台进程，优先保障界面流畅"))
        self.assertTrue(intent.unsupported_intent("帮我直接杀掉后台进程"))
        parsed = intent.local_intent(
            "我等会要腾讯会议共享屏幕，后台有编译任务很占CPU，帮我保住会议流畅但别把编译杀掉",
            intent.extract_constraints("我等会要腾讯会议共享屏幕，后台有编译任务很占CPU，帮我保住会议流畅但别把编译杀掉"),
        )
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["objective"], "balanced")
