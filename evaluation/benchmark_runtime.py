"""Paired retrieval ablations and incremental indexing on a frozen Python corpus.

Run with python -B -m evaluation.benchmark_runtime. No API key or user DB is used.
The first run downloads Chroma's checksum-verified local MiniLM ONNX model.
"""

import argparse
import hashlib
import importlib.metadata
import json
import math
import platform
import random
import statistics
import sys
import tracemalloc
from contextlib import redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from langchain_chroma import Chroma

from config.settings import Settings
from evaluation.benchmark_chat import REVISION, ROOT, snapshot
from evaluation.quality import evaluate_retrieval, load_cases
from retrieval.embeddings import MiniLMEmbeddings
from retrieval.ingestion import ingest_repo
from retrieval.runtime import build_runtime_retriever


def elapsed(start):
    return (perf_counter_ns() - start) / 1_000_000


def distribution(ms):
    ordered = sorted(ms)
    return {
        "n": len(ms),
        "p50_ms": statistics.median(ms),
        "p95_ms": ordered[math.ceil(0.95 * len(ms)) - 1],
        "mean_ms": statistics.fmean(ms),
        "serial_qps": 1000 / statistics.fmean(ms),
    }


def paired(cases, arms, rounds, seed):
    """Alternate arm order inside each paired trial. Keep errors in denominators."""
    rng = random.Random(seed)
    results = {name: {} for name in arms}
    samples = {name: [] for name in arms}
    for turn in range(rounds):
        for case in rng.sample(cases, len(cases)):
            for name in rng.sample(list(arms), len(arms)):
                retriever = arms[name]
                start = perf_counter_ns()
                try:
                    docs = retriever.invoke(case["question"])
                    ms = elapsed(start)
                    paths = [d.metadata["file_path"] for d in docs]
                except Exception as error:  # noqa: BLE001 - keep failed trials in metrics
                    ms = elapsed(start)
                    paths = error
                key = case["id"]
                if turn == 0:
                    results[name][key] = paths
                samples[name].append(
                    {
                        "round": turn + 1,
                        "id": key,
                        "ms": ms,
                        "error": type(paths).__name__
                        if isinstance(paths, Exception)
                        else None,
                        "changed": paths != results[name][key],
                    }
                )
    report = {}
    for name, rows in samples.items():
        report[name] = {
            **distribution([r["ms"] for r in rows]),
            "exceptions": sum(r["error"] is not None for r in rows),
            "ranking_changes": sum(r["changed"] for r in rows),
            "quality": evaluate_retrieval(cases, results[name], 5),
            "samples": rows,
        }
    return report


def settings(mode="adaptive", cache=0):
    return Settings(
        _env_file=None,
        embedding_model="local:all-MiniLM-L6-v2",
        chroma_host=None,
        retrieval_mode=mode,
        retrieval_cache_size=cache,
        retrieval_k=5,
    )


def retrieval(folder, chunks, encoder, rounds):
    store = Chroma(
        collection_name="paired",
        embedding_function=encoder,
        persist_directory=str(folder / "paired"),
    )
    store.add_documents(chunks, ids=[str(i) for i in range(len(chunks))])
    # The shipping baseline uses as_retriever() with implicit k=4. Match k=5 here
    # to isolate retrieval, and also record the historical setting for reference.
    start = perf_counter_ns()
    adaptive = build_runtime_retriever(store, settings())
    build_ms = elapsed(start)
    hybrid = build_runtime_retriever(store, settings("hybrid"))
    warm = build_runtime_retriever(store, settings(cache=256))
    arms = {
        "original_k4": store.as_retriever(),
        "vector_k5": store.as_retriever(search_kwargs={"k": 5}),
        "hybrid": hybrid,
        "adaptive": adaptive,
        "cached": warm,
    }
    for arm in arms.values():
        arm.invoke("warm up")
    output = {"index_build_ms": build_ms, "rounds": rounds, "seed": 1729}
    extended = json.loads(
        Path(__file__).with_name("paraphrases.json").read_text(encoding="utf-8")
    )
    for group, cases in [("core", load_cases()), ("paraphrases", extended)]:
        for case in cases:
            warm.invoke(case["question"])
        prev = adaptive.stats()
        group_report = paired(cases, arms, rounds, 1729)
        after = adaptive.stats()
        group_report["adaptive"]["routes"] = {
            key: after.get(key, 0) - prev.get(key, 0)
            for key in ("lexical", "hybrid", "hit")
        }
        for name, stats in group_report.items():
            print(
                group,
                name,
                {k: round(stats[k], 4) for k in ("p50_ms", "p95_ms", "mean_ms")},
                "recall",
                stats["quality"]["recall_at_k"],
                flush=True,
            )
        output[group] = group_report
    tracemalloc.start()
    extra = build_runtime_retriever(store, settings())
    output["index_python_bytes"], output["index_build_peak_python_bytes"] = (
        tracemalloc.get_traced_memory()
    )
    tracemalloc.stop()
    assert extra.stats()["chunks"] == len(chunks)
    output["warm_stats"] = warm.stats()
    return output


def legacy_ingest(corpus):
    """Import only the pinned git fixture's original ingest modules for the baseline."""
    saved = {k: v for k, v in sys.modules.items() if k.split(".")[0] == "retrieval"}
    for k in saved:
        del sys.modules[k]
    sys.path.insert(0, str(corpus))
    try:
        from retrieval import ingestion

        if not Path(ingestion.__file__).is_relative_to(corpus):
            raise RuntimeError("Baseline source mismatch")
        return ingestion
    finally:
        sys.path.pop(0)
        for k in list(sys.modules):
            if k.split(".")[0] == "retrieval":
                del sys.modules[k]
        sys.modules.update(saved)


def ingestion(folder, corpus, encoder):
    old = legacy_ingest(corpus)
    cfg = settings()
    stores = {
        name: Chroma(
            collection_name=name,
            embedding_function=encoder,
            persist_directory=str(folder / name),
        )
        for name in ("baseline", "current")
    }
    rows = []
    for run, scenario in enumerate(
        ("initial", "unchanged", "one_file", "unchanged_again")
    ):
        if scenario == "one_file":
            with (corpus / "main.py").open("a", encoding="utf-8") as f:
                f.write("\n# A reproducible small edit to one existing file.\n")
        for name in list(stores) if run % 2 == 0 else list(reversed(stores)):
            store = stores[name]
            # Inject the same pre-loaded encoder and store at the same boundary.
            with (
                patch.object(old, "get_embeddings", return_value=encoder),
                patch.object(old, "build_vectorstore", return_value=store),
                redirect_stdout(StringIO()),
            ):
                start = perf_counter_ns()
                if name == "baseline":
                    written = old.ingest_repo(str(corpus), cfg)
                else:
                    written = ingest_repo(str(corpus), cfg, vectorstore=store)
                ms = elapsed(start)
            contents = store.get(include=["documents"])["documents"]
            unique = sorted(set(contents))
            row = {
                "scenario": scenario,
                "arm": name,
                "ms": ms,
                "written": written,
                "total": len(contents),
                "distinct_texts": len(unique),
                "distinct_sha256": hashlib.sha256(
                    json.dumps(unique).encode()
                ).hexdigest(),
            }
            if (
                run == 0
                and name == "current"
                and rows[0]["distinct_sha256"] != row["distinct_sha256"]
            ):
                raise RuntimeError(
                    "Different initial document contents, inspect loaders"
                )
            if name == "baseline" and not written:
                raise RuntimeError("Baseline did not index anything")
            print(row, flush=True)
            rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "reports/data/runtime.json"
    )
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    with TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        corpus = folder / "corpus"
        docs, chunks = snapshot(corpus)
        encoder = MiniLMEmbeddings()
        encoder.embed_query("initialize")
        report = {
            "started_at": datetime.now(UTC).isoformat(),
            "corpus_revision": REVISION,
            "chunks_sha256": hashlib.sha256(
                json.dumps(
                    [(d.page_content, d.metadata) for d in chunks], sort_keys=True
                ).encode()
            ).hexdigest(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "versions": {
                p: importlib.metadata.version(p)
                for p in [
                    "chromadb",
                    "langchain-chroma",
                    "langchain-core",
                    "onnxruntime",
                ]
            },
            "encoder": "ONNX all-MiniLM-L6-v2 CPU",
            "files": len(docs),
            "chunks": len(chunks),
            "retrieval": retrieval(folder, chunks, encoder, args.rounds),
            "ingestion": ingestion(folder, corpus, encoder),
        }
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
