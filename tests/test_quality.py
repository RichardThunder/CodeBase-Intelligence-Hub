"""Contract tests for offline ranking and judgment metrics."""

import json
import unittest
from collections import Counter

from evaluation.quality import evaluate_answers, evaluate_retrieval, load_cases


def case(key, *files):
    return {
        "id": key,
        "category": "positive" if files else "negative",
        "relevant_files": files,
    }


class QualityTests(unittest.TestCase):
    def test_dataset_integrity(self):
        cases = load_cases(include_negatives=True)
        self.assertEqual(len(load_cases()), 30)
        self.assertEqual(len({row["id"] for row in cases}), len(cases))
        self.assertEqual(len({row["question"] for row in cases}), len(cases))
        self.assertEqual(
            Counter(row["category"] for row in cases),
            {"symbol": 12, "natural": 10, "multi": 8, "negative": 4},
        )
        for row in cases:
            files = row["relevant_files"]
            self.assertEqual(bool(files), row["category"] != "negative")
            self.assertEqual(len(set(files)), len(files))
            self.assertEqual(len(row["symbols"]), len(files) or 1)
            for path in files:
                self.assertTrue(path.endswith(".py"))
                self.assertFalse(
                    path.startswith(("evaluation/", "code-snippet/", "test"))
                )

    def test_file_ranking_and_exact_paths(self):
        cases = [case("a", "api/main.py", "api/routes.py")]
        paths = [
            "main.py",
            "./main.py",
            "copy/api/main.py",
            r"api\main.py",
            "api/routes.py",
        ]
        result = evaluate_retrieval(cases, {"a": paths}, k=3)
        self.assertEqual(result["top1_error_rate"], 1.0)
        self.assertEqual(result["hit_at_k"], 1.0)
        self.assertEqual(result["mrr_at_k"], 1 / 3)
        self.assertEqual(result["recall_at_k"], 0.5)
        self.assertEqual(result["precision_at_k"], 1 / 3)
        self.assertEqual(
            result["per_case"][0]["ranked_files"],
            ["main.py", "copy/api/main.py", "api/main.py"],
        )

    def test_failures_do_not_disappear_from_means(self):
        cases = [case(key, "a") for key in "abcd"]
        results = {"a": ["a"], "b": ["b"], "c": [], "d": TimeoutError("do not persist")}
        report = evaluate_retrieval(cases, results, k=5)
        self.assertNotIn("do not persist", json.dumps(report, allow_nan=False))
        for key in ("top1_accuracy", "top1_error_rate", "empty_rate", "error_rate"):
            self.assertEqual(report[key], 0.25)
        self.assertEqual(report["precision_at_k"], 0.05)
        for key in ("recall_at_k", "hit_at_k", "mrr_at_k"):
            self.assertEqual(report[key], 0.25)

    def test_unanswerable_questions_have_separate_denominators(self):
        cases = [case("a", "a"), case("b"), case("c"), case("d")]
        results = {"a": ["a"], "b": ["a"], "c": [], "d": TimeoutError()}
        report = evaluate_retrieval(cases, results, k=1)
        self.assertEqual(report["top1_accuracy"], 1.0)
        self.assertEqual(report["error_rate"], 0.0)
        self.assertEqual(report["negative_empty_rate"], 1 / 3)
        self.assertEqual(report["negative_error_rate"], 1 / 3)
        self.assertIsNone(report["by_category"]["negative"]["recall_at_k"])
        self.assertIsNone(report["by_category"]["positive"]["negative_empty_rate"])

    def test_invalid_rankings_are_rejected(self):
        rows = [case("a", "a")]
        for invalid in (
            {},
            {"a": [], "b": []},
            {"a": ["../a"]},
            {"a": ["/a"]},
            {"a": [r"C:\a"]},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                evaluate_retrieval(rows, invalid)
        with self.assertRaises(ValueError):
            evaluate_retrieval(rows, {"a": []}, k=0)
        with self.assertRaises(ValueError):
            evaluate_retrieval(rows * 2, {"a": []})
        with self.assertRaises(TypeError):
            evaluate_retrieval(rows, {"a": "a"})

    def test_answer_judgments_require_full_coverage(self):
        cases = [case("x")]
        for labels in ({}, {"x": "correct"}, {"x": "unknown"}):
            with self.subTest(labels=labels), self.assertRaises(ValueError):
                evaluate_answers(cases, labels)
        result = evaluate_answers(cases, {"x": "abstain"})
        self.assertEqual(result["accuracy"], 1)
        self.assertIsNone(result["accuracy_when_answered"])

    def test_abstention_only_counts_as_correct_for_negative_cases(self):
        cases = [case(key, "a") for key in "abcd"] + [case("x"), case("y")]
        result = evaluate_answers(
            cases,
            {
                "a": "correct",
                "b": "wrong",
                "c": "abstain",
                "d": "error",
                "x": "abstain",
                "y": "wrong",
            },
        )
        self.assertEqual(result["accuracy"], 2 / 6)
        self.assertEqual(result["wrong_answer_rate"], 2 / 6)
        self.assertEqual(result["unnecessary_abstention_rate"], 1 / 6)
        self.assertEqual(result["error_rate"], 1 / 6)
        self.assertEqual(result["abstention_rate"], 2 / 6)
        self.assertEqual(result["negative_abstention_rate"], 1 / 2)
        self.assertEqual(result["coverage"], 1 / 2)
        self.assertEqual(result["accuracy_when_answered"], 1 / 3)
