"""Audit checked-in evidence without running a model or mutating the reports."""

import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluation.aggregate import aggregate
from evaluation.benchmark_chat import summarize

REPORT = Path(__file__).parents[1] / "reports/data"


class BenchmarkEvidence(unittest.TestCase):
    def test_combined_report_uses_individual_paired_requests(self):
        data = aggregate(REPORT)
        expected = json.loads((REPORT / "overall.json").read_text())
        self.assertEqual(expected, data)
        pooled = data["groups"]["all"]
        self.assertEqual(pooled["current"]["n"], sum(data["datasets"].values()))
        self.assertAlmostEqual(
            pooled["speedup"]["mean_ms"],
            pooled["baseline"]["total_ms"] / pooled["current"]["total_ms"],
        )

    def test_summaries_match_recorded_answers_reviews_and_workload(self):
        for dataset in ["", "validation", "blind", "acceptance", "reserve"]:
            with self.subTest(dataset=dataset), TemporaryDirectory() as directory:
                source, output = REPORT / dataset, Path(directory)
                for path in source.glob("chat-*.json"):
                    shutil.copyfile(path, output / path.name)
                summarize(
                    output,
                    validation=dataset == "validation",
                    blind=dataset == "blind",
                    acceptance=dataset == "acceptance",
                    reserve=dataset == "reserve",
                )
                expected = json.loads((source / "chat-summary.json").read_text())
                actual = json.loads((output / "chat-summary.json").read_text())
                self.assertEqual(expected, actual)
                self.assertIn("quality", actual["arms"]["current"]["groups"]["all"])

    def test_retrieval_trials_keep_failures_and_match_the_chat_snapshot(self):
        runtime = json.loads((REPORT / "runtime.json").read_text())
        shared = json.loads((REPORT / "chat-summary.json").read_text())["shared"]
        self.assertEqual(runtime["chunks_sha256"], shared["chunks_sha256"])
        for group in ("core", "paraphrases"):
            for arm in runtime["retrieval"][group].values():
                samples = arm["samples"]
                self.assertEqual(len(samples), arm["n"])
                self.assertEqual(
                    arm["exceptions"], sum(bool(r["error"]) for r in samples)
                )
                self.assertEqual(
                    arm["n"], runtime["retrieval"]["rounds"] * arm["quality"]["total"]
                )
                self.assertAlmostEqual(
                    arm["mean_ms"], sum(r["ms"] for r in samples) / len(samples)
                )
