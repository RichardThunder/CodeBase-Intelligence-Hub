"""Select a remote OpenAI-compatible model or Chroma's local ONNX encoder."""

from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings

from config.settings import Settings


class MiniLMEmbeddings(Embeddings):
    """Offline after the first checksum-verified model download by Chroma."""

    def __init__(self) -> None:
        from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

        self.encoder = ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [v.tolist() for v in self.encoder(texts)]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


def get_embeddings(settings: Settings) -> Embeddings:
    if settings.embedding_model == "local:all-MiniLM-L6-v2":
        return MiniLMEmbeddings()
    return OpenAIEmbeddings(
        model=settings.embedding_model,
        api_key=settings.openai_api_key.get_secret_value(),
        base_url=settings.openai_api_base or "https://api.openai.com/v1",
        # Compatible endpoints such as GLM expect text, not tiktoken token IDs.
        check_embedding_ctx_length=False,
        request_timeout=settings.model_timeout_seconds,
        max_retries=1,
    )
