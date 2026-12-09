import unittest
from types import SimpleNamespace
from unittest.mock import patch

from main import ProcessMonitor


def times(user, system, idle):
    return SimpleNamespace(user=user, system=system, idle=idle)


class CoreMonitorTests(unittest.TestCase):
    @patch("main.psutil.cpu_times")
    def test_initial_sample_and_loads(self, cpu_times):
        monitor = ProcessMonitor()
        cpu_times.return_value = [times(1, 1, 1)] * 4
        self.assertEqual(monitor.sample_cores(), [None] * 4)
        cpu_times.return_value = [times(1, 1, 21), times(7, 5, 11), times(16, 3, 4), times(1, 21, 1)]
        self.assertEqual(monitor.sample_cores(), [0, 50, 85, 100])
        cpu_times.assert_called_with(percpu=True)

    @patch("main.psutil.cpu_times")
    def test_reset_and_changed_core_count(self, cpu_times):
        monitor = ProcessMonitor()
        cpu_times.return_value = [times(2, 2, 2)] * 2
        monitor.sample_cores()
        cpu_times.return_value = [times(1, 1, 4), times(2, 2, 2)]
        self.assertEqual(monitor.sample_cores(), [None, None])
        cpu_times.return_value = [times(3, 3, 4)]
        self.assertEqual(monitor.sample_cores(), [None])

    @patch("main.psutil.cpu_percent", return_value=0.0)
    @patch("main.psutil.process_iter", return_value=[])
    @patch("main.psutil.cpu_times", return_value=[times(1, 1, 1)])
    def test_cached_request_does_not_reset_sampling_window(self, cpu_times, _, _total):
        monitor = ProcessMonitor()
        self.assertEqual(monitor.sample([])["core_cpu_percents"], [None])
        self.assertEqual(monitor.sample([])["core_cpu_percents"], [None])
        self.assertEqual(cpu_times.call_count, 1)
