"""Offline file retrieval metrics and separate, externally judged answer metrics.

The cases describe Python source at dd4984b. Never index evaluation/ alongside
that corpus. The same question, file, and symbol often occur in the gold data.
Pass repo-relative paths in rank order, not chunks or snippets. No model calls.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from statistics import fmean

_CASES = Path(__file__).with_name("quality_cases.json")


def load_cases(include_negatives: bool = False) -> list[dict]:
    """By default return answerable questions only, suitable for recall metrics."""
    cases = json.loads(_CASES.read_text(encoding="utf-8"))
    return [case for case in cases if include_negatives or case["relevant_files"]]


def _relative(path: str) -> str:
    """Normalize separators and './' without collapsing unrelated repositories."""
    name = PurePosixPath(path.replace("\\", "/"))
    if not name.parts or ".." in name.parts or PureWindowsPath(path).anchor:
        raise ValueError(f"Expected repository-relative path, got {path!r}")
    return str(name)


def _check_ids(cases: Sequence[dict], results: Mapping) -> None:
    ids = {case["id"] for case in cases}
    if not ids or len(ids) != len(cases):
        raise ValueError("Provide at least one case with unique IDs")
    if ids != results.keys():
        raise ValueError(
            f"Missing or unexpected result IDs: {sorted(ids ^ results.keys())}"
        )


def _summary(rows: list[dict]) -> dict:
    # Do not let unanswerable queries inflate hit rate or depress recall.
    positives = [row for row in rows if row["relevant_files"]]
    negatives = [row for row in rows if not row["relevant_files"]]
    result = {
        "total": len(rows),
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "negative_empty_rate": (
            fmean(row["status"] == "empty" for row in negatives) if negatives else None
        ),
        "negative_error_rate": (
            fmean(row["status"] == "error" for row in negatives) if negatives else None
        ),
    }
    for metric in ("recall_at_k", "precision_at_k", "hit_at_k", "mrr_at_k"):
        result[metric] = fmean(row[metric] for row in positives) if positives else None
    for key, status in (
        ("top1_accuracy", "correct"),
        ("top1_error_rate", "wrong"),
        ("empty_rate", "empty"),
        ("error_rate", "error"),
    ):
        result[key] = (
            fmean(row["status"] == status for row in positives) if positives else None
        )
    return result


def evaluate_retrieval(
    cases: Sequence[dict], results: Mapping[str, Iterable[str] | Exception], k: int = 5
) -> dict:
    """Compute macro metrics over answerable cases, with fixed denominator k.

    Deduplicate files by first occurrence before taking k. A wrong first file,
    empty result and exception are disjoint; their rates plus top1_accuracy
    sum to one. Empty and failed queries get zero for every ranking metric.
    For negative cases only report returns of no files and infrastructure
    errors. A nonempty ranking alone does not imply an incorrect answer.
    """
    if not isinstance(k, int) or k < 1:
        raise ValueError("k must be a positive integer")
    _check_ids(cases, results)
    rows = []
    groups = defaultdict(list)
    for case in cases:
        key = case["id"]
        gold = {_relative(path) for path in case["relevant_files"]}
        paths = results[key]
        if isinstance(paths, str):
            raise TypeError("Provide a ranked iterable of paths, not a single string")
        ranked = []
        if isinstance(paths, Exception):
            status = "error"
        else:
            ranked = list(dict.fromkeys(_relative(path) for path in paths))[:k]
            if not ranked:
                status = "empty"
            elif not gold:
                status = "returned"
            else:
                status = "correct" if ranked[0] in gold else "wrong"

        hits = [rank for rank, path in enumerate(ranked, 1) if path in gold]
        row = {
            "id": key,
            "category": case["category"],
            "relevant_files": sorted(gold),
            "ranked_files": ranked,
            "status": status,
            "recall_at_k": len(hits) / len(gold) if gold else None,
            "precision_at_k": len(hits) / k if gold else None,
            "hit_at_k": int(bool(hits)) if gold else None,
            "mrr_at_k": (1 / hits[0] if hits else 0) if gold else None,
        }
        rows.append(row)
        groups[case["category"]].append(row)
    return {
        "k": k,
        **_summary(rows),
        "by_category": {name: _summary(group) for name, group in groups.items()},
        "per_case": rows,
    }


def evaluate_answers(cases: Sequence[dict], judgments: Mapping[str, str]) -> dict:
    """Aggregate human labels, never infer correctness from retrieval hits.

    On answerable cases mark 'correct' only for a fully supported answer,
    'wrong' for incomplete, unsupported or false claims, 'abstain' for an
    explicit refusal, 'error' for a failed request. On unanswerable cases
    the desired behavior is 'abstain'; any attempted answer is 'wrong'.
    Accuracy counts correct answers plus appropriate abstentions. Report
    refusals on answerable cases separately from wrong claims and failures.
    """
    _check_ids(cases, judgments)
    counts = Counter(judgments.values())
    if counts.keys() - {"correct", "wrong", "abstain", "error"}:
        raise ValueError("Unknown answer judgment")
    negatives = [case["id"] for case in cases if not case["relevant_files"]]
    if any(judgments[key] == "correct" for key in negatives):
        raise ValueError(
            "Use abstain for a correct refusal of an unanswerable question"
        )
    appropriate = sum(judgments[key] == "abstain" for key in negatives)
    unnecessary = counts["abstain"] - appropriate
    total = len(cases)
    answered = counts["correct"] + counts["wrong"]
    return {
        "total": total,
        "negative_count": len(negatives),
        "accuracy": (counts["correct"] + appropriate) / total,
        "wrong_answer_rate": counts["wrong"] / total,
        "unnecessary_abstention_rate": unnecessary / total,
        "error_rate": counts["error"] / total,
        "abstention_rate": counts["abstain"] / total,
        "negative_abstention_rate": appropriate / len(negatives) if negatives else None,
        "coverage": answered / total,
        "accuracy_when_answered": counts["correct"] / answered if answered else None,
    }
