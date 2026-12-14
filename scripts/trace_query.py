"""A disposable, keyless lab for the handbook. Never touches the configured DB."""

from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_chroma import Chroma
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from api.routes import create_routes
from config.settings import Settings
from retrieval.runtime import build_runtime_retriever


def main():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        repo = root / "src"
        repo.mkdir()
        source = repo / "numbers.py"
        source.write_text("# demo\ndef twice(x):\n    return x * 2\n", encoding="utf-8")
        (repo / "main.py").write_text(
            "from numbers import twice\nprint(twice(5))\n", encoding="utf-8"
        )
        cfg = Settings(
            _env_file=None,
            embedding_model="lab",
            chroma_collection="lab-demo",
            retrieval_mode="adaptive",
            retrieval_cache_size=8,
            retrieval_k=5,
        )
        store = Chroma(
            collection_name=cfg.chroma_collection,
            persist_directory=str(root / "db"),
            embedding_function=DeterministicFakeEmbedding(size=16),
        )
        retriever = build_runtime_retriever(store, cfg)
        model = FakeListChatModel(
            responses=["[教学替身] numbers.py 的 twice 将参数乘以 2。"]
        )
        app = FastAPI()
        app.include_router(create_routes(retriever, model, cfg))
        with TestClient(app) as client:

            def sync():
                result = client.post("/api/ingest", json={"repo_path": str(repo)})
                result.raise_for_status()
                job = client.get("/api/ingest/" + result.json()["job_id"]).json()
                print("同步", job)
                assert job["status"] == "complete"
                return job["chunks_created"]

            def ask(text):
                response = client.post(
                    "/api/chat", json={"query": text, "session_id": "lab"}
                )
                response.raise_for_status()
                data = response.json()
                meta = data["metadata"]
                print(text, "→", meta["answer_mode"], data["answer"])
                print("  工具记录", meta["tool_trace"], "检索计数", retriever.stats())
                return data

            assert sync() == 2
            assert sync() == 0
            question = "twice 在哪里定义？"
            assert ask(question)["sources"][0]["line"] == 2
            ask(question)
            assert retriever.stats()["hit"] == 1
            assert (
                ask("如何解释 twice 的实现？")["metadata"]["answer_mode"]
                == "generation"
            )
            source.write_text("\n" + source.read_text(), encoding="utf-8")
            assert sync() == 1
            assert ask(question)["sources"][0]["line"] == 3
            source.unlink()
            assert sync() == 0
            assert ask(question)["metadata"]["answer_mode"] == "abstain"


if __name__ == "__main__":
    main()
