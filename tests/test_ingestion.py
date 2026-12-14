"""Offline ingestion tests. Never open the configured collection or call an API."""

import json
import unittest
from collections import OrderedDict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

from config.settings import Settings
from retrieval import ingestion
from retrieval.ingestion import ingest_repo, ingest_single_document
from retrieval.loaders import load_codebase_with_parser, load_docs_simple
from retrieval.splitters import split_document


class LocalEmbeddings(Embeddings):
    def __init__(self):
        self.calls = []

    def embed_documents(self, texts):
        self.calls.append(list(texts))
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text):
        return [1.0, float(len(text)), float(text.count("\n"))]


class IngestionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.settings = Settings(_env_file=None, embedding_model="fake")
        self.embed = LocalEmbeddings()
        self.store = Chroma(
            collection_name=f"test-ingest-{uuid4()}",
            embedding_function=self.embed,
        )
        self.addCleanup(self.store.delete_collection)
        cache = patch.object(ingestion, "_file_ids", OrderedDict())
        cache.start()
        self.addCleanup(cache.stop)

    def ingest(self, **kwargs):
        return ingest_repo(
            str(self.repo), self.settings, vectorstore=self.store, **kwargs
        )

    def test_prune_before_read_and_do_not_follow_links(self):
        for name in (".venv", "build", "x.egg-info", ".git", "node_modules"):
            child = self.repo / name
            child.mkdir()
            (child / "bad.py").write_bytes(b"\xff")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "bad.py").write_bytes(b"\xff")
        (self.repo / "outside").symlink_to(outside, target_is_directory=True)
        (self.repo / "bad.py").symlink_to(outside / "bad.py")
        (self.repo / "readme.md").write_text("说明")
        (self.repo / "a.py").write_bytes(b"# coding: latin-1\nlabel = 'caf\xe9'")
        for loader in (load_docs_simple, load_codebase_with_parser):
            docs = loader(str(self.repo))
            self.assertEqual(
                [doc.metadata["language"] for doc in docs], ["python", "markdown"]
            )
            self.assertIn("café", docs[0].page_content)

    def test_ast_positions_and_parallel_order(self):
        code = (
            "# header\n" * 501
            + "@decorator\nasync def run():\n"
            + "    value = 1\n" * 160
            + "    def nested(): pass\n\n"
            + "FLAG = True\n\nclass Output:\n    pass\n"
        )
        (self.repo / "long.py").write_text(code)
        (self.repo / "plain.py").write_text('text = """\ndef fake(): ...\n"""')
        docs = load_codebase_with_parser(str(self.repo))
        chunks = split_document(docs, num_threads=4)
        self.assertEqual(chunks, split_document(docs, num_threads=1))
        symbols = {}
        for chunk in chunks:
            here = json.loads(chunk.metadata["symbols"])
            for name, line in here.items():
                self.assertIn(name, code.splitlines()[line - 1])
                self.assertIn(name, chunk.page_content)
                self.assertGreaterEqual(line, chunk.metadata["start_line"])
            symbols.update(here)
        self.assertEqual(symbols, {"run": 503, "Output": 668})
        self.assertTrue(any("@decorator" in chunk.page_content for chunk in chunks))
        self.assertTrue(any("FLAG = True" in chunk.page_content for chunk in chunks))

    def test_warm_scan_cold_scan_missing_id_and_model_change(self):
        (self.repo / "source.py").write_text("def one(): return 1")
        (self.repo / "notes.md").write_text("Documentation")
        self.assertEqual(self.ingest(), 2)
        ids = set(self.store.get(include=[])["ids"])
        with patch("retrieval.loaders._python_documents", side_effect=AssertionError):
            self.assertEqual(self.ingest(num_threads=1), 0)
        ingestion._file_ids.clear()  # Simulate a new process.
        self.assertEqual(self.ingest(), 0)
        self.assertEqual(len(self.embed.calls), 1)
        self.store.delete(ids=[next(iter(ids))])
        self.assertEqual(self.ingest(), 1)
        self.assertEqual(set(self.store.get(include=[])["ids"]), ids)
        self.settings.embedding_model = "changed"
        self.assertEqual(self.ingest(), 2)
        new_ids = set(self.store.get(include=[])["ids"])
        self.assertEqual(len(new_ids), 2)
        self.assertTrue(ids.isdisjoint(new_ids))

    def test_updates_and_removals_preserve_other_roots_legacy_and_single_file(self):
        self.store.add_documents([Document(page_content="legacy")], ids=["legacy"])
        other = self.root / "other"
        other.mkdir()
        (other / "notes.md").write_text("another repo")
        ingest_repo(str(other), self.settings, vectorstore=self.store)
        file = self.repo / "notes.md"
        file.write_text("old")
        with patch(
            "retrieval.ingestion.get_vectorstore", return_value=self.store
        ) as get:
            self.assertEqual(
                ingest_single_document(str(file), self.settings, "separate"), 1
            )
            self.assertEqual(get.call_args.args[0].chroma_collection, "separate")
            self.assertNotEqual(self.settings.chroma_collection, "separate")
        protected = set(self.store.get(include=[])["ids"])
        self.assertEqual(self.ingest(), 1)
        file.write_text("new")
        self.assertEqual(self.ingest(), 1)
        self.assertCountEqual(
            self.store.get()["documents"], ["legacy", "another repo", "old", "new"]
        )
        file.unlink()
        self.assertEqual(self.ingest(), 0)
        self.assertEqual(set(self.store.get(include=[])["ids"]), protected)

    def test_single_edit_preserves_unchanged_chunks_in_same_file(self):
        source = self.repo / "long.py"
        prefix = "# header\n" * 501 + "def one(): return 1\n"
        source.write_text(prefix + "def two(): return 2\n")
        before = self.ingest()
        self.assertGreater(before, 2)
        ids = set(self.store.get(include=[])["ids"])
        source.write_text(prefix + "def two(): return 3\n")
        self.assertEqual(self.ingest(), 1)
        new_ids = set(self.store.get(include=[])["ids"])
        self.assertEqual(len(ids & new_ids), before - 1)
        self.assertEqual(len(new_ids), before)
        self.assertEqual(self.embed.calls[-1], ["def two(): return 3"])

    def test_failed_scan_or_partial_write_never_removes_last_good_ids(self):
        src = self.repo / "a.py"
        src.write_text("old = True")
        self.ingest()
        old = self.store.get(include=[])["ids"][0]
        src.write_bytes(b"\xff")
        with self.assertRaisesRegex(ValueError, "a.py"):
            self.ingest()
        src.write_text("new = True")
        (self.repo / "b.md").write_text("second batch")
        original = self.store.add_documents

        def fail_second(docs, ids):
            if docs[0].page_content == "second batch":
                raise RuntimeError("embedding unavailable")
            return original(docs, ids=ids)

        with (
            patch.object(self.store, "add_documents", side_effect=fail_second),
            self.assertRaisesRegex(RuntimeError, "embedding unavailable"),
        ):
            self.ingest(num_threads=1, batch_size=1)
        self.assertIn(old, self.store.get(include=[])["ids"])
        self.assertEqual(self.ingest(), 1)
        self.assertCountEqual(
            self.store.get()["documents"], ["new = True", "second batch"]
        )

    def test_single_batch_missing_ack_and_bad_arguments(self):
        (self.repo / "item.md").write_text("item")
        with (
            patch.object(self.store, "add_documents", return_value=[]),
            self.assertRaisesRegex(RuntimeError, "Incomplete"),
        ):
            self.ingest()
        for kwargs in ({"batch_size": 0}, {"num_threads": 0}):
            with self.assertRaises(ValueError):
                self.ingest(**kwargs)
        self.assertEqual(self.store.get(include=[])["ids"], [])

    def test_syntax_error_keeps_text_and_splitter_failure_aborts(self):
        (self.repo / "bad.py").write_text("def unfinished(")
        docs = load_codebase_with_parser(str(self.repo))
        self.assertTrue(docs[0].metadata["parse_error"])
        with (
            patch(
                "retrieval.splitters._split_single_document", side_effect=RuntimeError
            ),
            self.assertRaises(RuntimeError),
        ):
            split_document(docs * 2)
        self.assertEqual(self.ingest(), 1)
        self.assertEqual(self.store.get()["documents"], ["def unfinished("])
