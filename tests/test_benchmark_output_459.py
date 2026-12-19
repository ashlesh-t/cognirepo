# SPDX-License-Identifier: MIT
import io
import json
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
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
