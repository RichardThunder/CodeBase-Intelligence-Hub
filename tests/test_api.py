"""Exercise FastAPI without external models, credentials, or the user's vector DB."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_chroma import Chroma
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from api.routes import create_routes
from config.settings import Settings
from retrieval.runtime import build_runtime_retriever


class LauncherTests(unittest.TestCase):
    def test_reload_uses_an_import_string_on_loopback(self):
        from main import main

        with patch("uvicorn.run") as run, patch("builtins.print"):
            main()
        run.assert_called_once_with(
            "api.main:app", host="127.0.0.1", port=8000, reload=True, log_level="info"
        )


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.session = uuid4().hex
        self.store = Chroma(
            collection_name=f"api-{self.session}",
            embedding_function=DeterministicFakeEmbedding(size=8),
        )
        self.addCleanup(self.store.delete_collection)
        self.settings = Settings(
            _env_file=None,
            embedding_model="fake",
            retrieval_mode="adaptive",
            chroma_collection="test-api",
            retrieval_cache_size=16,
        )
        self.search = build_runtime_retriever(self.store, self.settings)
        self.model = FakeListChatModel(responses=["first\nsecond"])
        app = FastAPI()
        app.include_router(create_routes(self.search, self.model, self.settings))
        self.client = self.enterContext(TestClient(app))
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def ingest(self):
        response = self.client.post("/api/ingest", json={"repo_path": str(self.root)})
        self.assertEqual(response.status_code, 202)
        return self.client.get("/api/ingest/" + response.json()["job_id"]).json()

    def ask(self, query, sources=True):
        return self.client.post(
            "/api/chat",
            json={
                "query": query,
                "session_id": self.session,
                "include_sources": sources,
            },
        )

    def test_refresh_even_after_delete_and_response_metadata(self):
        query = "Where is process_data defined?"
        self.assertEqual(self.ask(query).json()["metadata"]["answer_mode"], "abstain")
        path = self.root / "worker.py"
        path.write_text("# Worker\ndef process_data(): return 42\n")
        self.assertEqual(self.ingest(), {"status": "complete", "chunks_created": 1})
        answer = self.ask(query).json()
        self.assertEqual(answer["sources"][0]["line"], 2)
        self.assertEqual(answer["sources"][0]["file_path"], "worker.py")
        self.assertEqual(answer["metadata"]["answer_mode"], "definition")
        self.assertEqual(answer["metadata"]["tool_trace"]["status"], "ok")
        self.assertEqual(self.ask(query, False).json()["sources"], [])
        path.unlink()
        self.assertEqual(self.ingest()["chunks_created"], 0)
        self.assertEqual(self.ask(query).json()["metadata"]["answer_mode"], "abstain")
        self.assertEqual(
            self.client.get("/api/health").json()["retrieval"]["chunks"], 0
        )

    def test_status_validation_and_safe_failure(self):
        self.assertEqual(self.ask("   ").status_code, 422)
        self.assertEqual(self.ask("x" * 4097).status_code, 422)
        self.assertEqual(self.client.get("/api/ingest/unknown").status_code, 404)
        self.assertEqual(
            self.client.post(
                "/api/ingest",
                json={
                    "collection": "other",
                    "repo_path": str(self.root),
                },
            ).status_code,
            400,
        )
        with patch("api.routes.ingest_repo", side_effect=RuntimeError("secret")):
            self.assertEqual(
                self.ingest(), {"status": "failed", "error": "RuntimeError"}
            )
        with patch.object(
            type(self.search), "_search", side_effect=ValueError("secret")
        ):
            response = self.ask("error")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("secret", response.text)

    def test_stream_and_history(self):
        (self.root / "sample.py").write_text("def acquire(): return 1")
        self.ingest()
        for query, expected in [
            ("Where is acquire defined?", "sample.py"),
            ("explain acquire", "first\nsecond"),
        ]:
            r = self.client.get(
                "/api/chat/stream", params={"query": query, "session_id": self.session}
            )
            self.assertIn("text/event-stream", r.headers["content-type"])
            self.assertTrue(r.text.endswith("data: [DONE]\n\n"))
            parts = [
                "\n".join(line[6:] for line in event.splitlines())
                for event in r.text.split("\n\n")
                if event and event != "data: [DONE]"
            ]
            self.assertIn(expected, "".join(parts))
            history = self.client.get(f"/api/sessions/{self.session}/history").json()[
                "history"
            ]
            self.assertEqual(history[-1]["content"], "".join(parts))

    def test_real_app_lifespan_and_langserve(self):
        from api.main import app

        with (
            patch("api.main.Settings", return_value=self.settings),
            patch("api.main.ChatOpenAI", return_value=self.model),
            patch("api.main.get_vectorstore", return_value=self.store),
            TestClient(app) as client,
        ):
            self.assertEqual(client.get("/openapi.json").status_code, 200)
            self.assertEqual(client.get("/api/health").status_code, 200)
            self.assertIn("/static/handbook/index.html", client.get("/").text)
            reader = client.get("/static/handbook/")
            self.assertEqual(reader.status_code, 200)
            self.assertIn('id="ch-10"', reader.text)
            self.assertIn('class="rrf"', reader.text)
            response = client.post("/rag/invoke", json={"input": {"question": "test"}})
            self.assertEqual(response.status_code, 200)
            self.assertIn("证据", response.json()["output"])
