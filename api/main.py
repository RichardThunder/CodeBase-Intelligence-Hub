"""FastAPI application entry point with LangServe integration."""

from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from langchain_openai import ChatOpenAI
from langserve import add_routes

from api.routes import create_routes
from chains.rag import build_rag_chain
from config.logging_config import LLMRequestLogger, setup_logging
from config.settings import Settings
from retrieval.runtime import build_runtime_retriever
from retrieval.vectorstore import get_vectorstore


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Wire both interfaces once. A broken store must fail startup visibly."""
    if not getattr(app.state, "initialized", False):
        setup_logging()
        load_dotenv()
        settings = Settings()
        llm = ChatOpenAI(
            model=settings.llm_model,
            temperature=0,
            api_key=settings.openai_api_key.get_secret_value(),
            base_url=settings.openai_api_base,
            callbacks=[LLMRequestLogger()],
            timeout=settings.model_timeout_seconds,
            max_retries=1,
        )
        retriever = build_runtime_retriever(get_vectorstore(settings), settings)
        app.include_router(create_routes(retriever, llm, settings))
        add_routes(app, build_rag_chain(retriever, llm), path="/rag")
        app.state.initialized = True
    yield


# Create FastAPI app
app = FastAPI(
    title="CodeBase Intelligence Hub",
    description="RAG-based codebase Q&A system with multi-agent orchestration",
    version="0.1.0",
    lifespan=lifespan,
)

# Add CORS middleware for local development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8000", "http://127.0.0.1:8000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files
static_dir = Path(__file__).parent.parent / "static"
if static_dir.exists():
    app.mount(
        "/static", StaticFiles(directory=str(static_dir), html=True), name="static"
    )


@app.get("/")
async def root():
    """Root endpoint - serve the frontend UI."""
    index_file = Path(__file__).parent.parent / "static" / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))

    # Fallback if index.html doesn't exist
    from fastapi.responses import HTMLResponse

    return HTMLResponse("""
    <html>
        <head>
            <title>CodeBase Intelligence Hub</title>
            <style>
                body { font-family: Arial, sans-serif; margin: 40px; background: #1e1e1e; color: #d4d4d4; }
                h1 { color: #007acc; }
                ul { line-height: 1.8; }
                a { color: #007acc; text-decoration: none; }
                a:hover { text-decoration: underline; }
                code { background: #252526; padding: 2px 5px; border-radius: 3px; }
            </style>
        </head>
        <body>
            <h1>🧠 CodeBase Intelligence Hub</h1>
            <p>RAG-based codebase Q&A system with multi-agent orchestration</p>
            <p><strong>Note:</strong> Frontend UI not found. Please check that static/index.html exists.</p>

            <h2>📚 Documentation</h2>
            <ul>
                <li><a href="/docs">Interactive API docs (Swagger)</a></li>
                <li><a href="/redoc">ReDoc documentation</a></li>
                <li><a href="/rag/playground">LangServe RAG Playground</a></li>
            </ul>
        </body>
    </html>
    """)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "api.main:app",
        host="127.0.0.1",
        port=8000,
        reload=True,
        log_level="info",
    )
