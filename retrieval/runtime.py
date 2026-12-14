"""Serving retriever shared by chat, streaming and LCEL. No answer caching."""

from collections import Counter, OrderedDict
from concurrent.futures import Future
from itertools import count
from threading import Lock

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from pydantic import PrivateAttr

from config.settings import Settings
from retrieval.lexical import CodeIndex


def _identity(doc: Document):
    meta = doc.metadata
    return doc.id or (
        meta.get("file_path") or meta.get("source"),
        meta.get("start_line"),
        doc.page_content,
    )


def _fuse(sparse: list[Document], dense: list[Document]) -> list[Document]:
    """Reciprocal rank fusion at chunk level. Identical text in two files is distinct."""
    scores = Counter()
    by_id = {}
    for ranking in (sparse, dense):
        seen = set()
        for rank, doc in enumerate(ranking, 1):
            key = _identity(doc)
            if key not in seen:
                seen.add(key)
                by_id.setdefault(key, doc)
                scores[key] += 1 / (60 + rank)
    return [by_id[key] for key, _ in scores.most_common()]


def _diverse(docs: list[Document], k: int) -> list[Document]:
    """Reserve a slot for each source first, then fill from remaining chunks."""
    sources, first, overflow = set(), [], []
    for doc in docs:
        path = (
            doc.metadata.get("file_path")
            or doc.metadata.get("source")
            or _identity(doc)
        )
        if path in sources:
            overflow.append(doc)
        else:
            first.append(doc)
            sources.add(path)
            if len(first) == k:
                break
    return (first + overflow)[:k]


def _read_index(store: Chroma) -> CodeIndex:
    docs = []
    page = 1000
    for offset in count(0, page):
        batch = store.get(limit=page, offset=offset, include=["documents", "metadatas"])
        for key, content, meta in zip(
            batch["ids"], batch["documents"], batch["metadatas"], strict=True
        ):
            if content:
                docs.append(Document(id=key, page_content=content, metadata=meta or {}))
        if len(batch["ids"]) < page:
            break
    return CodeIndex(docs)


class RuntimeRetriever(BaseRetriever):
    """Per-collection snapshot and LRU. Identical misses share one in-flight request."""

    vectorstore: Chroma
    settings: Settings
    _index: CodeIndex | None = PrivateAttr(default=None)
    _lock: Lock = PrivateAttr(default_factory=Lock)
    _generation: int = PrivateAttr(default=0)
    _pending: dict = PrivateAttr(default_factory=dict)
    _cache: OrderedDict = PrivateAttr(default_factory=OrderedDict)
    _stats: Counter = PrivateAttr(default_factory=Counter)

    def refresh(self) -> None:
        # The writer finishes before publication. Old requests can never repopulate this LRU.
        index = (
            None
            if self.settings.retrieval_mode == "vector"
            else _read_index(self.vectorstore)
        )
        with self._lock:
            self._index = index
            self._generation += 1
            self._cache.clear()

    def stats(self) -> dict:
        with self._lock:
            return {
                **self._stats,
                "generation": self._generation,
                "entries": len(self._cache),
                "chunks": len(self._index.docs) if self._index is not None else None,
            }

    def _search(
        self, query: str, index: CodeIndex | None
    ) -> tuple[list[Document], str]:
        k = self.settings.retrieval_k
        if index is None:
            return self.vectorstore.similarity_search(query, k=k), "vector"
        if not index.docs:
            return [], "empty"
        limit = 3 * k
        sparse, confident = index.search(query, limit)
        if self.settings.retrieval_mode == "adaptive" and confident:
            return _diverse(sparse, k), "lexical"
        dense = self.vectorstore.similarity_search(query, k=limit)
        return _diverse(_fuse(sparse, dense), k), "hybrid"

    def _get_relevant_documents(self, query: str) -> list[Document]:
        query = query.strip()
        if not query:
            return []
        if len(query) > 4096:
            raise ValueError("Query exceeds 4096 characters")
        with self._lock:
            key = self._generation, query
            index = self._index
            if key in self._cache:
                self._stats["hit"] += 1
                self._cache.move_to_end(key)
                return _copy(self._cache[key])
            future = self._pending.get(key)
            leader = future is None
            if leader:
                self._pending[key] = future = Future()
            else:
                self._stats["coalesced"] += 1
        if not leader:
            return _copy(future.result())
        try:
            docs, route = self._search(query, index)
            with self._lock:
                self._stats[route] += 1
                size = self.settings.retrieval_cache_size
                if size and self._generation == key[0]:
                    self._cache[key] = docs
                    if len(self._cache) > size:
                        self._cache.popitem(last=False)
            output = _copy(docs)
            future.set_result(docs)
            return output
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._pending.pop(key, None)


def _copy(docs: list[Document]) -> list[Document]:
    return [doc.model_copy(deep=True) for doc in docs]


def build_runtime_retriever(
    vectorstore: Chroma, settings: Settings
) -> RuntimeRetriever:
    retriever = RuntimeRetriever(
        vectorstore=vectorstore, settings=settings.model_copy()
    )
    retriever.refresh()
    return retriever
