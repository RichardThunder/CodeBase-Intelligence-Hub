"""Retrieval ranking, cache isolation, deduplicated misses and generation fencing."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock

from langchain_chroma import Chroma
from langchain_core.documents import Document

from config.settings import Settings
from retrieval.lexical import CodeIndex, tokens
from retrieval.runtime import _diverse, _fuse, build_runtime_retriever
from tools.code_tools import get_code_tools


def doc(key, file, text, **metadata):
    return Document(id=key, metadata={"file_path": file, **metadata}, page_content=text)


def setup(mode="adaptive", size=2):
    store = Mock(spec=Chroma)
    store.get.return_value = {
        "ids": ["x", "y"],
        "documents": ["from one import parseHTTP", "def parseHTTP(): pass"],
        "metadatas": [
            {"file_path": "usage.py"},
            {"file_path": "one.py", "symbols": '{"parseHTTP":1}'},
        ],
    }
    store.similarity_search.return_value = [doc("z", "two.py", "semantic result")]
    cfg = Settings(
        _env_file=None, retrieval_mode=mode, retrieval_cache_size=size, retrieval_k=5
    )
    return store, build_runtime_retriever(store, cfg)


class RuntimeTests(unittest.TestCase):
    def test_identifiers_and_query_routing(self):
        self.assertTrue(
            {"code", "base", "http", "loader", "加载"}.issubset(
                tokens("CodeBase_HTTP_Loader 加载器")
            )
        )
        store, retriever = setup()
        self.assertEqual(
            retriever.invoke("parseHTTP")[0].metadata["file_path"], "one.py"
        )
        store.similarity_search.assert_not_called()
        self.assertEqual(retriever.invoke("unfamiliar concept")[0].id, "z")
        self.assertEqual(retriever.stats()["hybrid"], 1)
        self.assertEqual(retriever.stats()["lexical"], 1)
        self.assertEqual(CodeIndex([]).search("absent", 5), ([], False))
        self.assertIn(
            "one.py", get_code_tools(retriever)[0].invoke({"query": "parseHTTP"})
        )

    def test_distinct_chunks_and_files_survive_fusion(self):
        a = doc("1", "one.py", "same")
        b = doc("2", "two.py", "same")
        c = doc("3", "one.py", "different")
        self.assertEqual(_fuse([a, b, a], [c, b])[0], b)
        self.assertEqual(_diverse([a, c, b], 3), [a, b, c])
        self.assertEqual(_diverse([a, c, b], 2), [a, b])

    def test_lru_and_nested_copy(self):
        store, retriever = setup("vector")
        result = retriever.invoke("one")
        result[0].metadata["file_path"] = "corrupted"
        self.assertEqual(retriever.invoke(" one ")[0].metadata["file_path"], "two.py")
        for text in ("two", "one", "three", "two"):
            retriever.invoke(text)
        self.assertEqual(store.similarity_search.call_count, 4)
        self.assertEqual(retriever.stats()["entries"], 2)
        self.assertEqual(retriever.stats()["hit"], 2)
        self.assertEqual(retriever.invoke("  "), [])
        with self.assertRaises(ValueError):
            retriever.invoke("a" * 4097)

    def test_concurrent_misses_share_work_and_refresh_fences_old_results(self):
        store, retriever = setup("vector")
        started, release = Event(), Event()

        def slow(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(5))
            return [doc("old", "old.py", "before")]

        store.similarity_search.side_effect = slow
        with ThreadPoolExecutor(4) as pool:
            futures = [pool.submit(retriever.invoke, "same") for _ in range(4)]
            self.assertTrue(started.wait(5))
            try:
                deadline = monotonic() + 3
                while (
                    retriever.stats().get("coalesced", 0) < 3 and monotonic() < deadline
                ):
                    sleep(0.005)
                self.assertEqual(store.similarity_search.call_count, 1)
                self.assertEqual(retriever.stats()["coalesced"], 3)
                retriever.refresh()
                store.similarity_search.side_effect = None
                self.assertEqual(retriever.invoke("same")[0].id, "z")
            finally:
                release.set()
            self.assertTrue(all(f.result()[0].id == "old" for f in futures))
        self.assertEqual(retriever.invoke("same")[0].id, "z")
        self.assertEqual(store.similarity_search.call_count, 2)

    def test_failure_is_not_cached_and_disabled_cache(self):
        store, retriever = setup("hybrid", 0)
        store.similarity_search.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            retriever.invoke("parseHTTP")
        store.similarity_search.side_effect = None
        retriever.invoke("parseHTTP")
        retriever.invoke("parseHTTP")
        self.assertEqual(store.similarity_search.call_count, 3)
        self.assertEqual(retriever.stats()["entries"], 0)
