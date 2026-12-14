"""Pool individual paired /api/chat requests, retaining every dataset and case.

A descriptive view of this workload, not a held-out or production estimate.
Input: benchmark_chat's five directories with reviewed baseline/current results.
Run: python -B -m evaluation.aggregate
"""

import argparse
import json
import random
from pathlib import Path

from evaluation.benchmark_chat import ROOT, answer_digest, metrics, question_set
from evaluation.quality import evaluate_retrieval

DATASETS = ("", "validation", "blind", "acceptance", "reserve")
ARMS = ("baseline", "current")


def _paired_band(pairs, iterations=5000, seed=1729):
    """Resample pairs together. This only describes sensitivity to the case mix."""
    rng = random.Random(seed)
    ratios = []
    for _ in range(iterations):
        sample = rng.choices(pairs, k=len(pairs))
        before, after = zip(*sample, strict=True)
        ratios.append(sum(before) / sum(after))
    ratios.sort()
    return {
        "seed": seed,
        "iterations": iterations,
        "p2_5": ratios[int(iterations * 0.025)],
        "p97_5": ratios[int(iterations * 0.975) - 1],
    }


def aggregate(folder):
    cases = []
    rows = {arm: [] for arm in ARMS}
    labels = {arm: {} for arm in ARMS}
    suite = {}
    common = None
    for name in DATASETS:
        path = folder / name
        review = json.loads((path / "chat-judgments.json").read_text(encoding="utf-8"))
        questions = question_set(**{name: True}) if name else question_set()
        suite[name or "development"] = len(questions)
        cases.extend(questions)
        for arm in ARMS:
            data = json.loads((path / f"chat-{arm}.json").read_text(encoding="utf-8"))
            settings = {
                key: data[key]
                for key in (
                    "corpus_revision",
                    "chunks_sha256",
                    "encoder",
                    "model",
                    "temperature",
                    "enable_thinking",
                    "max_tokens",
                    "endpoint",
                    "transport",
                )
            }
            if common is None:
                common = settings
            if common != settings or data["arm"] != arm:
                raise ValueError(f"Benchmark conditions changed for {name}/{arm}")
            batch = data["rows"]
            if answer_digest(batch) != review["answer_sha256"][arm]:
                raise ValueError(f"Unreviewed answers for {name}/{arm}")
            if any(
                r[k] != q[k]
                for r, q in zip(batch, questions, strict=True)
                for k in ("id", "category", "question")
            ):
                raise ValueError(f"Unpaired questions for {name}/{arm}")
            rows[arm].extend(batch)
            labels[arm].update(review["labels"][arm])
    if len({q["id"] for q in cases}) != len(cases):
        raise ValueError("Duplicate case IDs")
    report = {
        "shared": common,
        "datasets": suite,
        "scope": "Descriptive only. Includes development and retested queries. See reserve/ for the final unseen set.",
        "groups": {},
        "returned_sources": {},
    }
    # Measure files visible at the HTTP boundary, after routing and definition checks.
    # Even perfect file coverage does not establish that the right lines were read.
    for arm in ARMS:
        paths = {
            r["id"]: r["sources"] if r["error"] is None else RuntimeError()
            for r in rows[arm]
        }
        coverage = evaluate_retrieval(cases, paths, k=5)
        complete, incomplete = [], []
        for item in coverage["per_case"]:
            key = item["id"]
            item["answer_label"] = labels[arm][key]["label"]
            if item["relevant_files"] and item["answer_label"] != "correct":
                missed = complete if item["recall_at_k"] == 1.0 else incomplete
                missed.append(key)
        coverage["misses_despite_complete_files"] = complete
        coverage["misses_with_incomplete_files"] = incomplete
        report["returned_sources"][arm] = coverage
    categories = {q["category"] for q in cases}
    groups = {
        "all": categories,
        "positive": categories - {"negative"},
        "natural_and_multi": {"natural", "multi"},
        **{name: {name} for name in sorted(categories)},
    }
    for name, selected in groups.items():
        filtered = {
            arm: [r for r in rows[arm] if r["category"] in selected] for arm in ARMS
        }
        block = {arm: metrics(filtered[arm], cases, labels[arm]) for arm in ARMS}
        block["speedup"] = {
            key: block["baseline"][key] / block["current"][key]
            for key in ("mean_ms", "p50_ms", "p95_ms")
        }
        report["groups"][name] = block
    report["case_mix_sensitivity"] = _paired_band(
        [
            (b["latency_ms"], c["latency_ms"])
            for b, c in zip(rows["baseline"], rows["current"], strict=True)
        ]
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=ROOT / "reports/data")
    args = parser.parse_args()
    result = aggregate(args.folder)
    path = args.folder / "overall.json"
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(path)


if __name__ == "__main__":
    main()
