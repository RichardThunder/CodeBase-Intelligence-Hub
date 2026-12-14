"""Incremental, source-scoped ingestion into Chroma."""

import hashlib
import json
from collections import Counter, OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

from langchain_chroma import Chroma
from langchain_core.documents import Document

from config.settings import Settings
from retrieval.loaders import load_docs_simple, parse_documents
from retrieval.splitters import split_document
from retrieval.vectorstore import get_vectorstore

# Prevent overlapping scans and cleanup in one API worker. Deployments with
# multiple processes must coordinate writers to the same collection externally.
_writer = Lock()
_MAX_EMBED_BATCH = 32
_DELETE_BATCH = 512
# Entry and per-file bounds keep the cache independent of repository size.
# Retain only digests and IDs, never document content or embeddings.
_file_ids: OrderedDict[bytes, frozenset[str]] = OrderedDict()
_MAX_CACHED_FILES = 1024
_MAX_CACHED_CHUNKS_PER_FILE = 128


def extract_git_metadata(docs: list[Document], repo_path: str) -> list[Document]:
    """Attach a canonical root and a repository-relative citation path."""
    repo_root = Path(repo_path).resolve()
    for doc in docs:
        source = doc.metadata.get("source")
        if source:
            path = Path(source).resolve()
            if path.is_relative_to(repo_root):
                doc.metadata["repo_root"] = str(repo_root)
                doc.metadata["relative_path"] = path.relative_to(repo_root).as_posix()
    return docs


def _changed_sources(
    files: list[Document],
    existing: set[str],
    scope: str,
    model: str,
    use_parser: bool,
) -> tuple[list[Document], dict[str, bytes]]:
    """Skip parsing only when Chroma still holds every ID for this exact file."""
    changed = []
    fingerprints = {}
    for doc in files:
        source = doc.metadata["source"]
        digest = hashlib.sha256(json.dumps([scope, source, model, use_parser]).encode())
        digest.update(doc.page_content.encode())
        key = digest.digest()
        ids = _file_ids.get(key)
        if ids is not None and ids.issubset(existing):
            _file_ids.move_to_end(key)
            existing.difference_update(ids)
        else:
            changed.append(doc)
            fingerprints[source] = key
    return changed, fingerprints


def _sync(
    files: list[Document],
    settings: Settings,
    scope: str,
    use_parser: bool,
    num_threads: int,
    batch_size: int,
    vectorstore: Chroma | None = None,
) -> int:
    """Upsert missing chunks first, then delete stale IDs owned by this scan."""
    store = get_vectorstore(settings) if vectorstore is None else vectorstore
    existing = set(store.get(where={"ingest_scope": scope}, include=[])["ids"])
    files, fingerprints = _changed_sources(
        files, existing, scope, settings.embedding_model, use_parser
    )
    docs = parse_documents(files) if use_parser else files
    chunks = split_document(docs, use_python_for_py=use_parser, num_threads=num_threads)
    seen: Counter[str] = Counter()
    file_ids = defaultdict(set)
    pending = []
    for chunk in chunks:
        chunk.metadata["ingest_scope"] = scope
        # Metadata includes source and positions. Refresh citations after a move
        # even if the embedded text is identical. Include the model for reindexing.
        payload = json.dumps(
            [settings.embedding_model, chunk.metadata, chunk.page_content],
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(payload.encode()).hexdigest()
        chunk.id = f"{digest}-{seen[digest]}"
        seen[digest] += 1
        file_ids[chunk.metadata["source"]].add(chunk.id)
        if chunk.id in existing:
            existing.remove(chunk.id)
        else:
            pending.append(chunk)

    def write(batch: list[Document]) -> None:
        ids = [doc.id for doc in batch]
        added = store.add_documents(batch, ids=ids)
        if set(added) != set(ids):
            raise RuntimeError("Incomplete vector store upsert, skipped cleanup")

    size = min(batch_size, _MAX_EMBED_BATCH)
    if len(pending) <= size:
        if pending:
            write(pending)
    else:
        batches = (pending[i : i + size] for i in range(0, len(pending), size))
        with ThreadPoolExecutor(max_workers=num_threads) as pool:
            # Consume all results so failed upserts abort before any deletion.
            list(pool.map(write, batches))

    stale = sorted(existing)
    for i in range(0, len(stale), _DELETE_BATCH):
        store.delete(ids=stale[i : i + _DELETE_BATCH])
    for source, ids in file_ids.items():
        if len(ids) <= _MAX_CACHED_CHUNKS_PER_FILE:
            key = fingerprints[source]
            _file_ids[key] = frozenset(ids)
            _file_ids.move_to_end(key)
            if len(_file_ids) > _MAX_CACHED_FILES:
                _file_ids.popitem(last=False)
    return len(pending)


def ingest_repo(
    repo_path: str,
    settings: Settings,
    use_parser: bool = True,
    num_threads: int = 4,
    batch_size: int = 64,
    *,
    vectorstore: Chroma | None = None,
) -> int:
    """Synchronize one repository and return the number of newly written chunks.

    A no-op or deletion-only run returns zero. Previously untagged records and
    records from another root or the single-file API are never removed.
    An injected vectorstore must use the embedding model specified in settings.
    """
    if num_threads < 1 or batch_size < 1:
        raise ValueError("num_threads and batch_size must be positive")
    root = str(Path(repo_path).resolve(strict=True))
    with _writer:
        files = extract_git_metadata(load_docs_simple(root), root)
        return _sync(
            files,
            settings,
            f"repo:{root}",
            use_parser,
            num_threads,
            batch_size,
            vectorstore,
        )


def ingest_single_document(
    doc_path: str,
    settings: Settings,
    collection_name: str | None = None,
) -> int:
    """Synchronize a standalone text file separately from repository snapshots."""
    path = Path(doc_path).resolve(strict=True)
    if collection_name:
        settings = settings.model_copy(update={"chroma_collection": collection_name})
    with _writer:
        doc = Document(
            page_content=path.read_text(encoding="utf-8-sig"),
            metadata={"source": str(path), "file_path": str(path)},
        )
        return _sync([doc], settings, f"file:{path}", False, 1, _MAX_EMBED_BATCH)
