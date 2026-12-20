# SPDX-License-Identifier: MIT
import io
import json
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from interface.tools import benchmark as b


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.result = dict(timestamp="today", token_reduction_pct=11, symbol_lookup_ms=1,
                           grep_ms=2, lookup_speedup_vs_grep_x=2, cache_speedup_x=3,
                           memory_recall_at_1=.5, memory_recall_at_3=.75,
                           context_relevance_pct=60, symbol_hit_rate=.8)

    def report(self, previous, as_json=False, compare=True):
        history = [previous]
        def run():
            history.append(self.result)
            return self.result
        out = io.StringIO()
        with patch.object(b, "run_benchmark", run), redirect_stdout(out), patch.object(
                b, "load_last_run", lambda: history[-1]):
            b.run_and_report(as_json=as_json, compare=compare)
        return out.getvalue()

    def test_previous(self):
        output = self.report(dict(self.result, grep_ms=4))
        self.assertIn("-2 ms vs last run", output)
        self.assertEqual(output.count("vs last run"), 9)

    def test_small_delta(self):
        self.assertIn("+0.001 ms", self.report(dict(self.result, symbol_lookup_ms=.999)))

    def test_ratio(self):
        self.assertIn("+25 pp", self.report(dict(self.result, memory_recall_at_1=.25)))

    def test_first(self):
        self.assertIn("No previous", self.report(None))

    def test_plain(self):
        self.assertNotIn("vs last run", self.report(self.result, compare=False))

    def test_json(self):
        self.result["_details"] = object()
        self.assertNotIn("_details", json.loads(self.report(None, as_json=True)))

    def test_skips_index_records_and_compares_with_latest_benchmark(self):
        older = dict(self.result, timestamp="older", grep_ms=8)
        latest = dict(self.result, timestamp="latest", grep_ms=4)
        index = dict(timestamp="index", index_build_s=1, index_peak_rss_mb=2,
                     index_symbols=3, index_files=4)
        for partial_tail in (False, True):
            with self.subTest(partial_tail=partial_tail):
                output = self.report_from_history([older, latest, index], partial_tail)
                self.assertIn("-2 ms vs last run", output)
                self.assertNotIn("No previous benchmark run available.", output)

    def test_index_only_history_is_first_benchmark(self):
        output = self.report_from_history([dict(timestamp="index", index_build_s=1)])
        self.assertIn("No previous benchmark run available.", output)
        self.assertNotIn("vs last run", output)

    def test_large_delta_has_no_exponent(self):
        self.result["cache_speedup_x"] = 26480
        output = self.report(dict(self.result, cache_speedup_x=11000))
        self.assertIn("+15480x vs last run", output)
        self.assertNotIn("e+04", output)

    def report_from_history(self, records, partial_tail=False):
        with TemporaryDirectory() as root:
            history = Path(root) / "benchmark_history.jsonl"
            history.write_text("".join(json.dumps(item) + "\n" for item in records)
                               + ('{"timestamp":' if partial_tail else ""), encoding="utf-8")
            out = io.StringIO()
            with patch("core.config.paths.get_path", return_value=str(history)), patch.object(
                    b, "run_benchmark", return_value=self.result), redirect_stdout(out):
                b.run_and_report(as_json=False, compare=True)
            return out.getvalue()

    def test_abort_progress(self):
        out, err = io.StringIO(), io.StringIO()
        module = SimpleNamespace(CircuitOpenError=RuntimeError)
        with patch.dict(sys.modules, {"data.memory.circuit_breaker": module}), patch.object(
                b, "_sample_repo_queries", return_value=[]), patch.object(
                b, "measure_token_reduction", side_effect=RuntimeError("busy")), redirect_stdout(
                out), redirect_stderr(err):
            b.run_and_report(as_json=True, compare=False)
        self.assertTrue(json.loads(out.getvalue())["aborted"])
        self.assertIn("[1/7]", err.getvalue())
