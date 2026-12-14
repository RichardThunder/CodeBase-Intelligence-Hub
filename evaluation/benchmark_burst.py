"""Concurrent retrieval-only bursts, with identical inputs or distinct queries.

Run after, never during, model timing. The pool and local encoder are warmed.
Each worker's latency is from release of the barrier until retrieval returns.
"""

import argparse
import json
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns

from langchain_chroma import Chroma

from evaluation.benchmark_chat import REVISION, ROOT, snapshot
from evaluation.benchmark_runtime import distribution, elapsed, settings
from retrieval.embeddings import MiniLMEmbeddings
from retrieval.runtime import build_runtime_retriever


def burst(pool, retriever, questions, expected):
    def release():
        nonlocal start
        start = perf_counter_ns()

    start = 0
    ready = Barrier(len(questions), action=release, timeout=15)

    def fetch(query):
        ready.wait()
        try:
            results = retriever.invoke(query)
            duration = elapsed(start)
            correct = [d.id for d in results] == expected[query]
            return {"ms": duration, "error": None, "same_ranking": correct}
        except Exception as exc:  # noqa: BLE001 - retain failed retrievals in the sample
            return {
                "ms": elapsed(start),
                "error": type(exc).__name__,
                "same_ranking": False,
            }

    return list(pool.map(fetch, questions))


def run(folder, workers, rounds):
    docs, chunks = snapshot(folder / "src")
    store = Chroma(
        collection_name="burst",
        embedding_function=MiniLMEmbeddings(),
        persist_directory=str(folder / "chroma"),
    )
    store.add_documents(chunks, ids=[str(i) for i in range(len(chunks))])
    prompts = json.loads(
        Path(__file__).with_name("paraphrases.json").read_text(encoding="utf-8")
    )
    queries = [row["question"] for row in prompts]
    arms = {
        "vector_k5": store.as_retriever(search_kwargs={"k": 5}),
        "adaptive": build_runtime_retriever(store, settings(cache=0)),
    }
    expected = {
        name: {q: [d.id for d in arm.invoke(q)] for q in queries}
        for name, arm in arms.items()
    }
    rng = random.Random(1729)
    output = {
        "revision": REVISION,
        "files": len(docs),
        "chunks": len(chunks),
        "workers": workers,
        "rounds": rounds,
        "seed": 1729,
        "cache": 0,
    }
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(lambda _: None, range(workers)))
        for category in ["identical", "distinct"]:
            before = arms["adaptive"].stats()
            batches = {name: [] for name in arms}
            for i in range(rounds):
                # Cycle all 12 paraphrases once for repeated bursts.
                batch = (
                    [queries[i % len(queries)]] * workers
                    if category == "identical"
                    else rng.sample(queries, workers)
                )
                for name in rng.sample(list(arms), len(arms)):
                    rows = burst(pool, arms[name], batch, expected[name])
                    batches[name].append(
                        {
                            "queries": [queries.index(q) + 1 for q in batch],
                            "results": rows,
                        }
                    )
            after = arms["adaptive"].stats()
            output[category] = {}
            for name, trials in batches.items():
                rows = [sample for trial in trials for sample in trial["results"]]
                output[category][name] = {
                    **{
                        k: v
                        for k, v in distribution([s["ms"] for s in rows]).items()
                        if k != "serial_qps"
                    },
                    "exceptions": sum(s["error"] is not None for s in rows),
                    "ranking_mismatches": sum(not s["same_ranking"] for s in rows),
                    "samples": trials,
                }
            output[category]["adaptive"]["routes"] = {
                key: after.get(key, 0) - before.get(key, 0)
                for key in ("lexical", "hybrid", "coalesced", "hit")
            }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/data/burst.json")
    parser.add_argument("--workers", type=int, choices=range(2, 13), default=8)
    parser.add_argument("--rounds", type=int, default=12)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    with TemporaryDirectory() as tmp:
        result = run(Path(tmp).resolve(), args.workers, args.rounds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    for group in ("identical", "distinct"):
        for name, stats in result[group].items():
            print(group, name, {k: v for k, v in stats.items() if k != "samples"})


if __name__ == "__main__":
    main()
