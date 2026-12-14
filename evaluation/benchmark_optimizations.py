"""Benchmark different optimization strategies.

Compare:
- Original sequential pipeline
- Parallel pipeline (ThreadPoolExecutor)
- Cached pipeline (Plan B)
- Hybrid pipeline (Plan G: B + C + A)

Usage:
    uv run python -m evaluation.benchmark_optimizations
    uv run python -m evaluation.benchmark_optimizations --iterations 3 --skip-original
    uv run python -m evaluation.benchmark_optimizations --output results/optim_run.json
"""

import time
import json
import argparse
from datetime import datetime
from pathlib import Path
from typing import Callable
from config.settings import Settings
from evaluation.dataset import DATASET
from retrieval.embeddings import get_embeddings
from retrieval.vectorstore import load_vectorstore
from retrieval.pipeline import build_retrieval_pipeline
from retrieval.pipeline_parallel import build_retrieval_pipeline_parallel
from retrieval.pipeline_cached import (
    build_retrieval_pipeline_cached,
    QueryCache,
)
from retrieval.pipeline_hybrid import build_retrieval_pipeline_hybrid
from langchain_openai import ChatOpenAI
from langchain_core.documents import Document


def prepare_setup():
    """Load common resources once."""
    settings = Settings()
    embeddings = get_embeddings(settings)
    vectorstore = load_vectorstore(embeddings, settings)
    llm = ChatOpenAI(
        model=settings.llm_model,
        api_key=settings.openai_api_key.get_secret_value(),
        base_url=settings.openai_api_base,
        temperature=0,
    )

    # Prepare BM25 docs
    all_docs_result = vectorstore._collection.get(include=["documents", "metadatas"])
    bm25_docs = [
        Document(page_content=text, metadata=meta)
        for text, meta in zip(
            all_docs_result["documents"], all_docs_result["metadatas"]
        )
    ]

    return settings, embeddings, vectorstore, llm, bm25_docs


def benchmark_pipeline(
    name: str,
    retriever,
    test_queries: list[str],
    iterations: int = 1,
) -> dict:
    """Benchmark a single retriever.

    Args:
        name: Pipeline name for display
        retriever: The retriever to test
        test_queries: List of queries to run
        iterations: Number of times to run each query

    Returns:
        Dictionary with timing results and statistics
    """
    print(f"\n{'='*60}")
    print(f"📊 Benchmarking: {name}")
    print(f"{'='*60}")

    results = {
        "name": name,
        "total_queries": len(test_queries) * iterations,
        "iterations": iterations,
        "queries": [],
        "latencies_ms": [],
        "errors": 0,
    }

    for iteration in range(iterations):
        print(f"\n📍 Iteration {iteration + 1}/{iterations}")

        for i, query in enumerate(test_queries, 1):
            print(f"  [{i}/{len(test_queries)}] {query[:50]}...", end=" ")

            try:
                start = time.perf_counter()
                docs = retriever.invoke(query)
                elapsed_ms = (time.perf_counter() - start) * 1000

                results["latencies_ms"].append(elapsed_ms)
                results["queries"].append(
                    {
                        "iteration": iteration + 1,
                        "query": query,
                        "latency_ms": elapsed_ms,
                        "docs_retrieved": len(docs),
                    }
                )

                print(f"✅ {elapsed_ms:7.0f}ms ({len(docs)} docs)")

            except Exception as e:
                print(f"❌ {str(e)[:50]}")
                results["errors"] += 1

    # Compute statistics
    if results["latencies_ms"]:
        latencies = results["latencies_ms"]
        results["stats"] = {
            "min_ms": min(latencies),
            "max_ms": max(latencies),
            "avg_ms": sum(latencies) / len(latencies),
            "median_ms": sorted(latencies)[len(latencies) // 2],
            "p95_ms": sorted(latencies)[int(len(latencies) * 0.95)],
            "p99_ms": sorted(latencies)[int(len(latencies) * 0.99)],
        }

    return results


def print_summary(benchmark_results: list[dict]) -> None:
    """Print comparison table of all pipelines."""
    print(f"\n{'='*80}")
    print("📈 OPTIMIZATION BENCHMARK SUMMARY")
    print(f"{'='*80}")

    if not benchmark_results:
        print("No results to summarize")
        return

    # Find baseline (usually first or named "Original")
    baseline = benchmark_results[0]
    baseline_avg = baseline.get("stats", {}).get("avg_ms", 0)

    print(
        f"\n{'Pipeline':<20} {'Avg Lat(ms)':>12} {'vs Baseline':>12} "
        f"{'Min':>10} {'Max':>10} {'P95':>10}"
    )
    print("-" * 80)

    for result in benchmark_results:
        stats = result.get("stats", {})
        avg = stats.get("avg_ms", 0)
        min_ms = stats.get("min_ms", 0)
        max_ms = stats.get("max_ms", 0)
        p95 = stats.get("p95_ms", 0)

        if baseline_avg > 0 and result != baseline:
            speedup = baseline_avg / avg
            speedup_str = f"{speedup:.2f}x" if speedup >= 1 else f"{speedup:.2f}x ⚠️"
        else:
            speedup_str = "baseline"

        print(
            f"{result['name']:<20} {avg:>11.0f}ms {speedup_str:>12} "
            f"{min_ms:>9.0f}ms {max_ms:>9.0f}ms {p95:>9.0f}ms"
        )

    print(f"\n💡 Note: Lower latency is better. Higher speedup is better.")


def main():
    parser = argparse.ArgumentParser(
        description="Benchmark optimization strategies for retrieval pipeline"
    )
    parser.add_argument(
        "--iterations",
        type=int,
        default=2,
        help="Number of iterations per query (default: 2)",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Output JSON file path",
    )
    parser.add_argument(
        "--skip-original",
        action="store_true",
        help="Skip original sequential pipeline",
    )
    parser.add_argument(
        "--skip-parallel",
        action="store_true",
        help="Skip current parallel pipeline",
    )
    parser.add_argument(
        "--skip-cached",
        action="store_true",
        help="Skip cached pipeline",
    )
    parser.add_argument(
        "--skip-hybrid",
        action="store_true",
        help="Skip hybrid pipeline (Plan G)",
    )

    args = parser.parse_args()

    print(f"🚀 Optimization Benchmark")
    print(f"Iterations per query: {args.iterations}")

    # Prepare test queries
    test_queries = [
        "Where is the BM25 retriever built?",
        "What function handles intent classification?",
        "What is the AgentState definition?",
        "How does the synthesizer work?",
        "What is the retrieval pipeline?",
    ]

    # Load setup once
    print("\n📦 Loading setup...")
    settings, embeddings, vectorstore, llm, bm25_docs = prepare_setup()

    benchmark_results = []

    # Original pipeline
    if not args.skip_original:
        print("\n🔨 Building original sequential pipeline...")
        retriever_original = build_retrieval_pipeline(
            vectorstore, bm25_docs, llm, settings
        )
        result = benchmark_pipeline(
            "Original", retriever_original, test_queries, args.iterations
        )
        benchmark_results.append(result)

    # Parallel pipeline
    if not args.skip_parallel:
        print("\n🔨 Building parallel pipeline...")
        retriever_parallel = build_retrieval_pipeline_parallel(
            vectorstore, bm25_docs, llm, settings
        )
        result = benchmark_pipeline(
            "Parallel", retriever_parallel, test_queries, args.iterations
        )
        benchmark_results.append(result)

    # Cached pipeline
    if not args.skip_cached:
        print("\n🔨 Building cached pipeline...")
        retriever_cached, cache = build_retrieval_pipeline_cached(
            vectorstore, bm25_docs, llm, settings
        )
        result = benchmark_pipeline(
            "Cached", retriever_cached, test_queries, args.iterations
        )
        benchmark_results.append(result)

        # Add cache stats
        cache_stats = cache.stats()
        result["cache_stats"] = cache_stats
        print(f"  Cache Stats: {cache_stats}")

    # Hybrid pipeline (Plan G: B + C + A)
    if not args.skip_hybrid:
        print("\n🔨 Building hybrid pipeline (Plan G: B + C + A)...")
        retriever_hybrid, cache_hybrid = build_retrieval_pipeline_hybrid(
            vectorstore, bm25_docs, llm, settings, enable_adaptive=True
        )
        result = benchmark_pipeline(
            "Hybrid", retriever_hybrid, test_queries, args.iterations
        )
        benchmark_results.append(result)

        # Add cache stats
        cache_stats = cache_hybrid.stats()
        result["cache_stats"] = cache_stats
        print(f"  Cache Stats: {cache_stats}")

    # Print summary
    print_summary(benchmark_results)

    # Save results
    if args.output or True:  # Always save
        timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        output_path = (
            Path(args.output) if args.output else Path("results") / f"optim_{timestamp}.json"
        )

        output_path.parent.mkdir(parents=True, exist_ok=True)

        payload = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "iterations": args.iterations,
            "total_queries": len(test_queries),
            "results": benchmark_results,
        }

        with open(output_path, "w") as f:
            json.dump(payload, f, indent=2)

        print(f"\n✅ Results saved to: {output_path}")


if __name__ == "__main__":
    main()
