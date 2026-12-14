import asyncio
import unittest

from langchain_core.documents import Document

from chains.citations import CitationStream, clean_locations, filter_locations
from chains.rag import generation_input
from retrieval.lexical import CodeIndex


class CitationTests(unittest.TestCase):
    def test_paths_preserved_across_stream_boundaries(self):
        raw = "See `src/a.py` (line 92) and `b.md` at line 3.\n查 a.py 第 8 行、b.py:75、c.md#L9，保留 maxlen=5。"
        expected = "See `src/a.py` and `b.md`.\n查 a.py、b.py、c.md，保留 maxlen=5。"
        self.assertEqual(clean_locations(raw), expected)
        for size in range(1, len(raw) + 1):
            state = CitationStream()
            output = "".join(
                state.feed(raw[i : i + size]) for i in range(0, len(raw), size)
            )
            self.assertEqual(output + state.finish(), expected)
        self.assertEqual(filter_locations.invoke(raw), expected)
        self.assertEqual(asyncio.run(filter_locations.ainvoke(raw)), expected)

    def test_details_and_neighbor_boundaries(self):
        docs = [
            Document(
                page_content="def fetch(): pass",
                metadata={
                    "source": "a.py",
                    "repo_root": root,
                    "start_line": n,
                    "symbols": '{"fetch":1}',
                },
            )
            for root, n in [("alpha", 1), ("alpha", 5), ("beta", 10)]
        ]
        CodeIndex(docs)
        self.assertIn("after", docs[0].metadata)
        self.assertNotIn("after", docs[1].metadata)
        self.assertNotIn("before", docs[2].metadata)
        chunk = {
            "metadata": {"excerpt": "brief"},
            "content": "full block",
            "file_path": "x.py",
        }
        self.assertIn("brief", generation_input("show fetch", [chunk])["context"])
        self.assertIn(
            "full block", generation_input("详细解释 fetch", [chunk])["context"]
        )

    def test_chinese_bigrams_alone_do_not_skip_semantic_search(self):
        docs = [
            Document(page_content="中文测试问题"),
            Document(page_content="unrelated"),
        ]
        result, confident = CodeIndex(docs).search("中文测试问题", 5)
        self.assertTrue(result)
        self.assertFalse(confident)
