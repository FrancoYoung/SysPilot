import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import experiment_history as history
from trial_report import evaluate_gain


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.inbox = Path(folder.name)
        inbox = patch.object(history, "INBOX", self.inbox)
        inbox.start()
        self.addCleanup(inbox.stop)
        self.before = dict(foreground_p95_ms=40, background_tasks_per_second=100, foreground_samples=21)
        after = dict(foreground_p95_ms=30, background_tasks_per_second=90, foreground_samples=21)
        self.plan = dict(decision="DOWNGRADE_BACKGROUND", targets=[{"pid": 1, "priority": "Normal", "readback": "Normal"}])
        trial = dict(self.plan, before=self.before, after=after, phase="pressure", restored=True,
                     status="completed", analysis_id=str(uuid4()))
        self.current = SimpleNamespace(id=str(uuid4()), core=0, worker_count=2, window=3, trial=trial,
                                       phase="rollback", auto=True, baseline=None)
        self.result = dict(status="completed", samples={"pressure": self.before, "adjusted": after},
                           message="已恢复", verdict=evaluate_gain(self.before, after))

    def saved(self):
        self.assertTrue(history.archive(self.current, self.result))
        path, = self.inbox.glob("*.json")
        return json.loads(path.read_text("utf8"))

    def test_matches_and_exclusions(self):
        row = self.saved()
        excluded = [row]
        row = dict(row, id=str(uuid4()))
        for changes in [dict(status="failed"), dict(status="cancelled"), dict(restored=False),
                        dict(targets=[{"priority": "Normal", "readback": "已退出"}]), dict(workers=3), dict(decision="NO_OP"), dict(window=5), dict(mode="manual")]:
            excluded.append(dict(row, **changes))
        for changes in [dict(foreground_samples=19), dict(foreground_p95_ms=51), dict(background_tasks_per_second=70)]:
            excluded.append(dict(row, samples=dict(row["samples"], pressure=dict(self.before, **changes))))
        memory = history.recall([row, *excluded], self.current, self.before, self.plan)
        self.assertEqual((memory["count"], memory["passed"], memory["gain"], memory["loss"]), (1, 1, 25, 10))

    def test_rollbacks_count_as_failures(self):
        row = dict(self.saved(), id=str(uuid4()), verdict={"keep": False})
        self.assertEqual(history.recall([row], self.current, self.before, self.plan)["passed"], 0)

    def test_multiple_manual_trials(self):
        self.current.auto = None
        self.current.trial["report"] = {"status": "met"}
        for _ in range(2):
            self.current.trial["analysis_id"] = str(uuid4())
            self.assertTrue(history.archive(self.current))
        self.assertEqual(len(list(self.inbox.glob("*.json"))), 2)
        self.assertFalse(list(self.inbox.glob("*.tmp")))

    def test_service_unavailable(self):
        with patch.object(history.HTTPConnection, "request", side_effect=TimeoutError):
            self.assertIsNone(history.recent())
        self.assertNotIn("count", history.recall(None, self.current, self.before, self.plan))
