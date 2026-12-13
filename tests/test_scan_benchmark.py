"""Verify counter units, overlap and trace privacy without installing psutil."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stoctave import scan_trace
from tools.scan_benchmark import events, summarize


class BenchmarkTests(unittest.TestCase):
    def test_metadata_trace_separates_library_and_catalog(self):
        from tools.scan_metadata import metadata_counts

        root = Path("scratch")
        music = Path("collection")
        lines = [f'openat("{music}/startup")', f'openat("{root / "trace-start"}")',
                 f'getdents64(7<{music}>, ...)', f'openat("{root / "profile" / "library.sqlite3-wal"}")',
                 f'statx("{music}/album")', 'stat("unrelated")', f'openat("{root / "trace-end"}")',
                 f'openat("{music}/shutdown")']
        self.assertEqual(metadata_counts(lines, root, music),
                         {"music": {"getdents64": 1, "statx": 1}, "catalog": {"openat": 1}})


    def test_scan_windows_use_elapsed_time_and_successful_pairs(self):
        rows = [dict(monotonic_ns=t, cpu=cpu, rss=memory, read_chars=chars, read_bytes=0, other_count=other)
                for t, cpu, memory, chars, other in [(0, 0, 12, 10, 2), (2_000_000_000, 1, 16, 510, 8),
                                                     (3_000_000_000, 1.2, 14, 1510, 80)]]
        markers = [dict(monotonic_ns=100, phase="start", reason="timer"),
                   dict(monotonic_ns=500, phase="end", reason="timer", failed=0, canceled=False),
                   dict(monotonic_ns=2_500_000_000, phase="start", reason="timer")]
        summary = summarize(rows, markers)
        self.assertEqual(summary["successful_timer_scans"], 1)
        self.assertEqual(summary["totals"]["read_chars"], 1500)
        self.assertEqual(summary["scan_window_peak_per_second"],
                         dict(cpu=.5, read_chars=250, read_bytes=0, other_count=3))
        self.assertEqual(summary["peak_rss_bytes"], 16)

    def test_trace_is_opt_in_and_filtered_by_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace"
            with patch.dict(os.environ, STOCTAVE_SCAN_TRACE=str(trace)):
                scan_trace.mark("start", "timer", 2)
            self.assertEqual(events(trace, -1), [])
            marker, = events(trace, os.getpid())
            self.assertEqual(set(marker), {"monotonic_ns", "pid", "phase", "reason", "paths"})
            self.assertNotIn(directory, trace.read_text())
