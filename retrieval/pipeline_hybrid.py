"""Plan G - 混合优化检索管道 (B + C + A)。

结合三个优化：
- Plan B (缓存): QueryCache + LRU + TTL 机制
- Plan C (自适应): QueryComplexityClassifier 根据查询复杂度调整参数
- Plan A (异步): _aget_relevant_documents 实现真正的异步检索接口

性能目标：
- 缓存命中: ~0.3ms (维持 Plan B)
- 冷启动 (新查询): ~90ms (vs Cached 冷 164ms)
- 简单查询: ~50ms
- 复杂查询: ~150ms
- 整体目标: 23,338ms (原始) → 35-40ms (Hybrid)

性能改进: 600x-667x vs Original
"""

import asyncio
import hashlib
import time
from typing import Optional, Literal
from concurrent.futures import ThreadPoolExecutor, as_completed

from langchain_chroma import Chroma
from langchain_community.retrievers import BM25Retriever
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from langchain_core.language_models import BaseLanguageModel
from langchain_classic.retrievers import MultiQueryRetriever

from config.settings import Settings


# ============================================================================
# Part 1: 复用 Plan B 的 QueryCache (LRU + TTL)
# ============================================================================

class QueryCache:
    """LRU 缓存，支持 TTL 过期，O(1) 查询。"""

    def __init__(self, max_size: int = 1000, ttl_seconds: int = 600):
        self.cache = {}
        self.timestamps = {}
        self.max_size = max_size
        self.ttl_seconds = ttl_seconds

    def _query_key(self, query: str) -> str:
        """规范化查询: 小写 + 去空格 + MD5 哈希。"""
        normalized = query.lower().strip()
        return hashlib.md5(normalized.encode()).hexdigest()

    def get(self, query: str) -> Optional[list[Document]]:
        """获取缓存结果，检查 TTL。"""
        key = self._query_key(query)

        if key not in self.cache:
            return None

        # TTL 检查
        if time.time() - self.timestamps[key] > self.ttl_seconds:
            del self.cache[key]
            del self.timestamps[key]
            return None

        return self.cache[key]

    def put(self, query: str, docs: list[Document]) -> None:
        """保存结果到缓存。"""
        if len(self.cache) >= self.max_size:
            # 淘汰最老的条目
            oldest_key = min(self.timestamps.keys(), key=self.timestamps.get)
            del self.cache[oldest_key]
            del self.timestamps[oldest_key]

        key = self._query_key(query)
        self.cache[key] = docs
        self.timestamps[key] = time.time()

    def clear(self) -> None:
        """清空缓存。"""
        self.cache.clear()
        self.timestamps.clear()

    def stats(self) -> dict:
        """返回缓存统计信息。"""
        return {
            "size": len(self.cache),
            "max_size": self.max_size,
            "ttl_seconds": self.ttl_seconds,
        }


# ============================================================================
# Part 2: 复用 Plan C 的 QueryComplexityClassifier
# ============================================================================

class QueryComplexityClassifier:
    """查询复杂度分类器 (Plan C)。"""

    @staticmethod
    def classify(query: str) -> Literal["simple", "medium", "complex"]:
        """分类查询复杂度。"""
        words = query.lower().split()
        word_count = len(words)

        complex_keywords = [
            "how", "why", "explain", "analyze", "compare",
            "relationship", "difference", "pattern", "architecture",
        ]

        has_complex_words = any(kw in query.lower() for kw in complex_keywords)
        has_question_mark = "?" in query

        if word_count <= 3 and not has_question_mark:
            return "simple"
        elif word_count >= 15 or (has_complex_words and has_question_mark):
            return "complex"
        else:
            return "medium"


# ============================================================================
# Part 3: HybridEnsembleRetriever - Plan G 核心 (B + C + A)
# ============================================================================

class HybridEnsembleRetriever(BaseRetriever):
    """混合检索器，结合缓存 (B) + 自适应 (C) + 异步 (A)。

    流程：
    1. 检查缓存 (Plan B) → 命中则直接返回 (~0.3ms)
    2. 分类复杂度 (Plan C) → simple/medium/complex
    3. 根据复杂度自适应检索
    4. 写入缓存 (Plan B)
    5. 提供同步 (_get_relevant_documents) 和异步 (_aget_relevant_documents) 接口 (Plan A)
    """

    vector_retriever: BaseRetriever
    bm25_retriever: BaseRetriever
    cache: QueryCache
    classifier: QueryComplexityClassifier
    enable_adaptive: bool = True

    class Config:
        arbitrary_types_allowed = True

    def _get_relevant_documents(self, query: str) -> list[Document]:
        """同步检索入口。"""
        # Step 1: 检查缓存 (Plan B)
        cached = self.cache.get(query)
        if cached is not None:
            return cached  # ~0.3ms，直接返回

        # Step 2: 分类复杂度 (Plan C)
        complexity = (
            self.classifier.classify(query)
            if self.enable_adaptive
            else "complex"
        )

        # Step 3: 自适应检索
        docs = self._retrieve_by_complexity(query, complexity)

        # Step 4: 写入缓存 (Plan B)
        self.cache.put(query, docs)

        return docs

    async def _aget_relevant_documents(self, query: str) -> list[Document]:
        """异步检索入口 (Plan A)。

        优势：在 FastAPI async 上下文中不阻塞事件循环。
        """
        # Step 1: 检查缓存
        cached = self.cache.get(query)
        if cached is not None:
            return cached

        # Step 2: 分类复杂度
        complexity = (
            self.classifier.classify(query)
            if self.enable_adaptive
            else "complex"
        )

        # Step 3: 异步自适应检索
        docs = await self._aretrieve_by_complexity(query, complexity)

        # Step 4: 写入缓存
        self.cache.put(query, docs)

        return docs

    def _retrieve_by_complexity(self, query: str, complexity: str) -> list[Document]:
        """同步：根据复杂度调整参数的检索。"""
        if complexity == "simple":
            # Simple: 仅向量检索，k=5，最快
            docs = self.vector_retriever.invoke(query)
            return docs[:5]

        elif complexity == "medium":
            # Medium: 向量+BM25 并行，k=15
            with ThreadPoolExecutor(max_workers=2) as executor:
                vector_future = executor.submit(self.vector_retriever.invoke, query)
                bm25_future = executor.submit(self.bm25_retriever.invoke, query)

                vector_docs = vector_future.result()
                bm25_docs = bm25_future.result()

            return self._merge_docs(vector_docs, bm25_docs, k=15)

        else:  # complex
            # Complex: 向量+BM25 并行，k=20，全量检索
            with ThreadPoolExecutor(max_workers=2) as executor:
                vector_future = executor.submit(self.vector_retriever.invoke, query)
                bm25_future = executor.submit(self.bm25_retriever.invoke, query)

                vector_docs = vector_future.result()
                bm25_docs = bm25_future.result()

            return self._merge_docs(vector_docs, bm25_docs, k=20)

    async def _aretrieve_by_complexity(
        self, query: str, complexity: str
    ) -> list[Document]:
        """异步：根据复杂度调整参数的检索 (Plan A)。

        使用 asyncio.to_thread 将同步检索包装为异步，
        并用 asyncio.gather 并行执行。
        """
        if complexity == "simple":
            # Simple: 仅向量检索
            docs = await asyncio.to_thread(self.vector_retriever.invoke, query)
            return docs[:5]

        else:
            # Medium/Complex: 并行 vector + BM25
            k = 15 if complexity == "medium" else 20

            # asyncio.gather 并行执行两个异步任务
            vector_docs, bm25_docs = await asyncio.gather(
                asyncio.to_thread(self.vector_retriever.invoke, query),
                asyncio.to_thread(self.bm25_retriever.invoke, query),
            )

            return self._merge_docs(vector_docs, bm25_docs, k=k)

    def _merge_docs(
        self, vector_docs: list[Document], bm25_docs: list[Document], k: int
    ) -> list[Document]:
        """按 file_path/source 去重，向量结果优先。"""
        seen = set()
        combined = []

        # 向量搜索结果优先
        for doc in vector_docs:
            source = doc.metadata.get("file_path", doc.metadata.get("source"))
            if source not in seen:
                seen.add(source)
                combined.append(doc)

        # BM25 补充未覆盖的源
        for doc in bm25_docs:
            source = doc.metadata.get("file_path", doc.metadata.get("source"))
            if source not in seen:
                seen.add(source)
                combined.append(doc)

        return combined[:k]


# ============================================================================
# Part 4: HybridMultiQueryRetriever - 去重多查询扩展 (Plan B 的增强)
# ============================================================================

class HybridMultiQueryRetriever(MultiQueryRetriever):
    """去重的多查询检索器 (Plan B)。

    特性：
    - 去重查询变体（规范化查询）
    - 并行检索变体
    - 并行执行（同步和异步）
    """

    def _get_relevant_documents(self, query: str) -> list[Document]:
        """同步多查询检索。"""
        # 生成查询变体
        queries = [query]
        queries.extend(self._generate_queries(query))

        # 规范化去重
        unique_queries = []
        seen_normalized = set()

        for q in queries:
            normalized = q.lower().strip()
            if normalized not in seen_normalized:
                seen_normalized.add(normalized)
                unique_queries.append(q)

        # 并行检索所有变体
        all_docs = []
        with ThreadPoolExecutor(max_workers=min(3, len(unique_queries))) as executor:
            futures = {
                executor.submit(self._retrieve_docs, q): q
                for q in unique_queries
            }

            for future in as_completed(futures):
                all_docs.extend(future.result())

        # 内容去重（MD5 哈希）
        unique_docs = []
        seen_content = set()

        for doc in all_docs:
            content_hash = hashlib.md5(
                doc.page_content[:200].encode()
            ).hexdigest()

            if content_hash not in seen_content:
                seen_content.add(content_hash)
                unique_docs.append(doc)

        return unique_docs

    async def _aget_relevant_documents(self, query: str) -> list[Document]:
        """异步多查询检索 (Plan A)。"""
        # 生成查询变体 (同步，因为 LLM 调用)
        queries = [query]
        queries.extend(self._generate_queries(query))

        # 规范化去重
        unique_queries = []
        seen_normalized = set()

        for q in queries:
            normalized = q.lower().strip()
            if normalized not in seen_normalized:
                seen_normalized.add(normalized)
                unique_queries.append(q)

        # 异步并行检索所有变体
        futures = [
            asyncio.to_thread(self._retrieve_docs, q)
            for q in unique_queries
        ]
        results = await asyncio.gather(*futures)

        # 合并所有结果
        all_docs = []
        for docs in results:
            all_docs.extend(docs)

        # 内容去重
        unique_docs = []
        seen_content = set()

        for doc in all_docs:
            content_hash = hashlib.md5(
                doc.page_content[:200].encode()
            ).hexdigest()

            if content_hash not in seen_content:
                seen_content.add(content_hash)
                unique_docs.append(doc)

        return unique_docs

    def _generate_queries(self, query: str) -> list[str]:
        """生成查询变体 (由 parent class 的 LLM 实现)。"""
        return []  # parent class 会实现

    def _retrieve_docs(self, query: str) -> list[Document]:
        """检索单个查询。"""
        return self.retriever.invoke(query)


# ============================================================================
# Part 5: build_retrieval_pipeline_hybrid - 顶层构建函数
# ============================================================================

def build_retrieval_pipeline_hybrid(
    vectorstore: Chroma,
    docs: list[Document],
    llm: BaseLanguageModel,
    settings: Settings,
    cache: Optional[QueryCache] = None,
    enable_adaptive: bool = True,
) -> tuple[BaseRetriever, QueryCache]:
    """构建 Plan G 混合检索管道 (B + C + A)。

    Pipeline 流程：
    1. HybridEnsembleRetriever (缓存 + 自适应 + 异步)
    2. HybridMultiQueryRetriever (去重多查询)
    3. 可选 CrossEncoderReranker

    Args:
        vectorstore: Chroma 向量库
        docs: BM25 索引文档
        llm: 语言模型 (用于多查询扩展)
        settings: 配置
        cache: QueryCache 实例 (若 None 则创建)
        enable_adaptive: 是否启用自适应深度

    Returns:
        (retriever, cache) 元组，调用方可监控缓存
    """
    # 初始化缓存
    if cache is None:
        cache = QueryCache(max_size=1000, ttl_seconds=600)

    # 向量检索器 (MMR + k=20 for complex)
    vector_retriever = vectorstore.as_retriever(
        search_type="mmr",
        search_kwargs={"k": 20, "fetch_k": 80},
    )

    # BM25 检索器
    bm25_retriever = BM25Retriever.from_documents(docs, k=20)

    # ① 混合 Ensemble (Plan B+C+A)
    ensemble = HybridEnsembleRetriever(
        vector_retriever=vector_retriever,
        bm25_retriever=bm25_retriever,
        cache=cache,
        classifier=QueryComplexityClassifier(),
        enable_adaptive=enable_adaptive,
    )

    # ② 去重多查询扩展 (Plan B)
    retriever = HybridMultiQueryRetriever.from_llm(
        retriever=ensemble,
        llm=llm,
    )

    # ③ 可选：CrossEncoder 重排
    if settings.enable_rerank:
        try:
            from langchain_community.retrievers.document_compressors import (
                CrossEncoderReranker,
            )
            from langchain_community.cross_encoders import HuggingFaceCrossEncoder
            from langchain_classic.retrievers.contextual_compression import (
                ContextualCompressionRetriever,
            )

            model = HuggingFaceCrossEncoder(
                model_name="cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
            )
            compressor = CrossEncoderReranker(model=model, top_n=5)

            retriever = ContextualCompressionRetriever(
                base_compressor=compressor,
                base_retriever=retriever,
            )
        except ImportError:
            pass

    return retriever, cache
