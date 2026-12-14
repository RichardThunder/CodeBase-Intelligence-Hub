"""One explicit collection for reads and writes. Storage errors must propagate."""

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

from config.settings import Settings
from retrieval.embeddings import get_embeddings


def load_vectorstore(embeddings: Embeddings, settings: Settings) -> Chroma:
    location = (
        {"host": settings.chroma_host, "port": settings.chroma_port}
        if settings.chroma_host
        else {"persist_directory": settings.chroma_persist_dir}
    )
    return Chroma(
        collection_name=settings.chroma_collection,
        embedding_function=embeddings,
        **location,
    )


def build_vectorstore(
    docs: list[Document], embeddings: Embeddings, settings: Settings
) -> Chroma:
    store = load_vectorstore(embeddings, settings)
    for start in range(0, len(docs), 32):
        store.add_documents(docs[start : start + 32])
    return store


def get_vectorstore(settings: Settings) -> Chroma:
    return load_vectorstore(get_embeddings(settings), settings)
