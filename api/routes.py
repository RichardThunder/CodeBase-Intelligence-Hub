"""HTTP and SSE adapters for the same request-scoped graph."""

import logging
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.responses import StreamingResponse
from langchain_core.language_models import BaseLanguageModel
from langchain_core.retrievers import BaseRetriever

from api.schemas import (
    ChatRequest,
    ChatResponse,
    HealthResponse,
    IngestRequest,
    IngestResponse,
)
from chains.citations import CitationStream
from config.settings import Settings
from graph.builder import build_graph
from memory import get_session_history, update_session_history
from retrieval.ingestion import ingest_repo
from retrieval.runtime import RuntimeRetriever

logger = logging.getLogger(__name__)


def _sse(text: str) -> str:
    """Each line in a multiline SSE event must have its own data field."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "".join(f"data: {line}\n" for line in lines) + "\n"


def create_routes(
    retriever: BaseRetriever,
    llm: BaseLanguageModel,
    settings: Settings,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["chat"])
    graph = build_graph(retriever, llm, settings)
    jobs = OrderedDict()
    job_lock = Lock()

    def remember(session: str, query: str, answer: str) -> None:
        update_session_history(session, "user", query)
        update_session_history(session, "assistant", answer)

    @router.post("/chat", response_model=ChatResponse)
    async def chat(request: ChatRequest) -> ChatResponse:
        try:
            result = await graph.ainvoke(
                {"user_query": request.query, "session_id": request.session_id}
            )
        except Exception as exc:
            logger.error("Chat failed (%s)", type(exc).__name__)
            raise HTTPException(502, "Answer generation failed") from exc
        if result.get("error_message"):
            raise HTTPException(503, result["final_answer"])
        answer = result["final_answer"]
        remember(request.session_id, request.query, answer)
        return ChatResponse(
            answer=answer,
            session_id=request.session_id,
            sources=[
                {
                    "file_path": chunk["file_path"],
                    "preview": chunk["content"][:200],
                    "line": chunk.get("definition_line")
                    or chunk["metadata"].get("start_line"),
                    "repository": chunk["metadata"].get("repository"),
                }
                for chunk in result["retrieved_chunks"]
            ]
            if request.include_sources
            else [],
            metadata={
                "intent": result["intent"],
                "confidence": result.get("intent_confidence"),
                "iterations": result["iteration_count"],
                "answer_mode": result["answer_mode"],
                "tool_trace": result["tool_trace"],
            },
        )

    @router.get("/chat/stream")
    async def stream_chat(
        query: str = Query(..., min_length=1, max_length=4096, pattern=r"\S"),
        session_id: str = Query(default="default", min_length=1, max_length=128),
    ) -> StreamingResponse:
        async def events():
            locations = CitationStream()
            emitted = False
            answer = ""
            failed = False
            try:
                async for mode, event in graph.astream(
                    {"user_query": query.strip(), "session_id": session_id},
                    stream_mode=["messages", "updates"],
                ):
                    if mode == "messages":
                        chunk, meta = event
                        if meta.get("langgraph_node") == "synthesizer" and chunk.text:
                            emitted = True
                            if text := locations.feed(chunk.text):
                                yield _sse(text)
                    elif "synthesizer" in event:
                        final = event["synthesizer"]
                        answer = final["final_answer"]
                        failed = final["answer_mode"] == "error"
                if tail := locations.finish():
                    yield _sse(tail)
                if not emitted:
                    yield _sse(answer)
                if not failed:
                    remember(session_id, query.strip(), answer)
            except Exception as exc:  # noqa: BLE001 - sanitize errors at the service boundary
                logger.error("Stream failed (%s)", type(exc).__name__)
                yield _sse("Error: Answer generation failed")
            yield _sse("[DONE]")

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def run_ingest(job_id: str, path: str, use_parser: bool) -> None:
        runtime = retriever if isinstance(retriever, RuntimeRetriever) else None
        try:
            count = ingest_repo(
                path,
                settings,
                use_parser,
                vectorstore=runtime.vectorstore if runtime else None,
            )
            if runtime:
                runtime.refresh()  # Deletion-only changes also invalidate cached hits.
            result = {"status": "complete", "chunks_created": count}
        except Exception as exc:  # noqa: BLE001 - sanitize errors at the service boundary
            logger.error("Ingestion %s failed (%s)", job_id, type(exc).__name__)
            result = {"status": "failed", "error": type(exc).__name__}
        with job_lock:
            jobs[job_id] = result

    @router.post("/ingest", response_model=IngestResponse, status_code=202)
    async def ingest(
        request: IngestRequest, background_tasks: BackgroundTasks
    ) -> IngestResponse:
        if (
            request.collection is not None
            and request.collection != settings.chroma_collection
        ):
            raise HTTPException(400, "Collection must match the active retriever")
        if not Path(request.repo_path).is_dir():
            raise HTTPException(400, "Repository directory does not exist")
        job_id = uuid4().hex
        with job_lock:
            if any(job["status"] == "running" for job in jobs.values()):
                raise HTTPException(409, "An ingestion is already running")
            if len(jobs) >= 100:
                jobs.popitem(last=False)
            jobs[job_id] = {"status": "running"}
        background_tasks.add_task(
            run_ingest, job_id, request.repo_path, request.use_parser
        )
        return IngestResponse(
            success=True,
            collection=settings.chroma_collection,
            job_id=job_id,
            message="Ingestion accepted",
        )

    @router.get("/ingest/{job_id}")
    async def ingest_status(job_id: str) -> dict:
        with job_lock:
            if job_id not in jobs:
                raise HTTPException(404, "Unknown or expired ingestion job")
            return dict(jobs[job_id])

    @router.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            timestamp=datetime.now(UTC).isoformat(),
            services={
                "graph": "ready",
                "retriever": "ready",
                "llm": "configured",
                "memory": "ready",
            },
            retrieval=retriever.stats()
            if isinstance(retriever, RuntimeRetriever)
            else {},
        )

    @router.get("/sessions/{session_id}/history")
    async def get_history(session_id: str) -> dict:
        return {"session_id": session_id, "history": get_session_history(session_id)}

    return router
