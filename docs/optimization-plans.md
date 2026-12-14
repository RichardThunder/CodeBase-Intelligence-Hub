# Retrieval Pipeline Optimization Plans

**Current Performance (Baseline)**
- Average speedup: 1.47x
- Overall improvement: +6.4%
- Avg latency: 14,098 ms (baseline) → 13,198 ms (parallel)
- Range: 3,192 ms to 35,218 ms (high variability)

---

## Plan A: Async/Await Optimization
**Target: 2.0x-2.5x speedup**

### Approach
Replace ThreadPoolExecutor with asyncio coroutines for better concurrency:
- Use `asyncio.gather()` instead of ThreadPoolExecutor for vector + BM25 retrieval
- Implement async versions of retriever.invoke()
- Reduce context switching overhead

### Implementation Steps
1. Create `AsyncParallelEnsembleRetriever` with asyncio
2. Test on latency-sensitive queries (code_lookup_005, code_lookup_011)
3. Measure memory and CPU usage

### Expected Benefits
- Lower latency for I/O-bound operations
- Better handling of concurrent requests
- Reduced overhead from thread pool management

### Risks
- Requires async-compatible dependencies
- May need wrapping of non-async retriever APIs

---

## Plan B: Smart Caching + Query Deduplication
**Target: 1.8x-2.2x speedup (for repeated queries)**

### Approach
- Cache embeddings and retrieval results for similar queries
- Deduplicate multi-query variants before retrieval
- Use semantic similarity to detect cache hits

### Implementation Steps
1. Add LRU cache for query embeddings (size: 100-1000)
2. Implement query variant deduplication in MultiQueryRetriever
3. Cache BM25 + vector results with TTL (5-10 minutes)
4. Measure cache hit rate and latency savings

### Expected Benefits
- Massive speedup for repeated or similar queries
- Reduced LLM calls for query expansion
- Lower database load

### Risks
- False positives in semantic similarity (answering wrong query)
- Memory overhead for cache storage
- Cache invalidation complexity

---

## Plan C: Adaptive Retrieval Depth
**Target: 1.6x-1.9x speedup**

### Approach
- Dynamically adjust `k` (number of results) based on query complexity
- Skip reranking for high-confidence results
- Use confidence-based early stopping

### Implementation Steps
1. Implement query complexity classifier (simple, medium, complex)
2. Use smaller k (5-10) for simple queries, larger k (20+) for complex
3. Add confidence threshold for early stopping in reranking
4. Skip cross-encoder reranking if MMR confidence is high (>0.85)

### Expected Benefits
- Simple queries retrieve fast (3-5x improvement possible)
- Reduced unnecessary reranking
- Better resource utilization

### Risks
- Trade-off between speed and quality
- Need validation that results don't degrade

---

## Plan D: Vector Store Optimization
**Target: 1.5x-2.0x speedup**

### Approach
- Use Chroma's batch retrieval API for multiple queries
- Optimize fetch_k ratio (currently 4x k)
- Use faster similarity metric (cosine vs L2)
- Pre-compute and cache common query embeddings

### Implementation Steps
1. Switch from MMR to cosine similarity for faster computation
2. Tune fetch_k from 4x to 2x (test trade-offs)
3. Use batch_query() if available in Chroma API
4. Enable Chroma's built-in caching

### Expected Benefits
- Faster vector similarity computation
- Reduced memory bandwidth
- Better Chroma cache utilization

### Risks
- MMR may produce better quality results than cosine
- Smaller fetch_k may miss good candidates

---

## Plan E: Lazy Reranking
**Target: 1.4x-1.7x speedup (when reranking enabled)**

### Approach
- Only rerank results if initial recall is low
- Batch process documents through CrossEncoder
- Cache reranker scores

### Implementation Steps
1. Implement recall-checking before reranking
2. Skip reranking if recall > 0.9
3. Batch documents for efficient reranker processing
4. Cache CrossEncoder scores per document pair

### Expected Benefits
- Reranking only when needed
- Faster turnaround for good retrievals
- Better CPU utilization

### Risks
- Need ground truth for recall checking
- Reranking may be needed more often than expected

---

## Plan F: Batch Query Processing
**Target: 1.5x-1.8x speedup (for multi-query)**

### Approach
- Generate all query variants first, then batch retrieve
- Parallelize LLM calls for multi-query generation
- Deduplicate variants before retrieval

### Implementation Steps
1. Enhance MultiQueryRetriever to batch generation
2. Use asyncio to generate multiple queries in parallel
3. Deduplicate before retrieval step
4. Batch ensemble retriever calls

### Expected Benefits
- Better pipeline parallelization
- Fewer redundant retrievals
- Cleaner execution graph

### Risks
- Complexity of coordination between steps
- Need to validate deduplication doesn't lose diversity

---

## Plan G: Hybrid - Combined Approach
**Target: 2.5x-3.5x speedup**

### Approach
Combine Plans A, B, and C:
1. Use asyncio (Plan A) for base parallelization
2. Add smart caching (Plan B) for repeated queries
3. Implement adaptive depth (Plan C) for simple queries

### Expected Benefits
- Multiplicative improvements from each component
- Best of all strategies
- Comprehensive optimization

### Implementation Order
1. Start with Plan A (asyncio) - foundational
2. Add Plan B (caching) - easy win for repeated queries
3. Add Plan C (adaptive) - complexity handling

### Risks
- Complex interaction between optimizations
- Harder to debug individual component performance
- Need careful validation

---

## Recommendations

### Quick Wins (Start Here)
1. **Plan B (Caching)** - Easiest to implement, works immediately
2. **Plan D (Vector Optimization)** - Simple tuning, good ROI
3. **Plan C (Adaptive Depth)** - Moderate complexity, significant improvement

### Medium-term Goals
1. **Plan A (Async)** - Requires refactoring but foundational
2. **Plan F (Batch Processing)** - Better architecture long-term

### Long-term Vision
1. **Plan G (Hybrid)** - Ultimate optimization combining all strategies

---

## Measurement Plan

For each plan, collect:
- **Latency**: min, max, p50, p95, p99 ms
- **Throughput**: queries/second
- **Quality**: recall@5, precision@5
- **Resource Usage**: CPU%, memory MB, peak memory
- **Cache Stats**: hit rate, miss rate (if applicable)

Run 50+ queries per plan to get reliable statistics.

---

## Next Steps

1. Choose priority plan from above
2. Implement with feature flag for A/B testing
3. Run benchmark_parallel.py to compare
4. Document results and learnings
5. Iterate on next plan
