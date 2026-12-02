import unittest

from trial_report import summarize_trial


def sample(latency, throughput, misses, tasks):
    return {
        "foreground_p95_ms": latency,
        "background_tasks_per_second": throughput,
        "periodic_misses": misses,
        "periodic_tasks": tasks,
    }


class TrialReportTests(unittest.TestCase):
    def test_fewer_misses_do_not_meet_zero_miss_constraint(self):
        intent = {"objective": "foreground", "constraints": {"max_periodic_misses": 0}}
        report = summarize_trial(intent, sample(80, 20, 5, 5), sample(60, 16, 2, 5))
        self.assertEqual(report["status"], "partial")
        self.assertEqual([check["status"] for check in report["checks"]], ["not_met", "met"])

    def test_deadline_objective_compares_rates_with_different_sample_counts(self):
        intent = {"objective": "deadline", "constraints": {}}
        report = summarize_trial(intent, sample(80, 20, 2, 5), sample(60, 16, 2, 4))
        self.assertEqual(report["status"], "not_met")

    def test_numeric_objective_is_met_at_the_requested_threshold(self):
        intent = {"objective": "background", "constraints": {"min_background_tasks_per_second": 10}}
        report = summarize_trial(intent, sample(80, 20, 5, 5), sample(60, 10, 1, 5))
        self.assertEqual(report["status"], "met")

    def test_no_due_tasks_does_not_prove_zero_misses(self):
        intent = {"objective": "deadline", "constraints": {"max_periodic_misses": 0}}
        report = summarize_trial(intent, sample(80, 20, 5, 5), sample(60, 16, 0, 0))
        self.assertEqual(report["status"], "unknown")
