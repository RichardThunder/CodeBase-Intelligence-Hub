"""Split in stable source order and preserve original source positions."""

import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from langchain_core.documents import Document
from langchain_text_splitters import Language, RecursiveCharacterTextSplitter


def get_doc_splitter(chund_size: int = 800, chunk_overlap: int = 150):
    return RecursiveCharacterTextSplitter(
        chunk_size=chund_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", " ", ""],
        add_start_index=True,
    )


def get_python_splitter(chunk_size: int = 1000, chunk_overlap: int = 200):
    return RecursiveCharacterTextSplitter.from_language(
        language=Language.PYTHON,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        add_start_index=True,
    )


def _split_single_document(
    doc: Document,
    py_splitter: RecursiveCharacterTextSplitter,
    doc_splitter: RecursiveCharacterTextSplitter,
    use_python_for_py: bool = True,
) -> list[Document]:
    python = use_python_for_py and doc.metadata.get("language") == "python"
    splitter = py_splitter if python else doc_splitter
    chunks = splitter.split_documents([doc])
    symbols = json.loads(doc.metadata["symbols"]) if "symbols" in doc.metadata else None
    # Count newlines between successive offsets, not from the beginning each time.
    start_line = doc.metadata.get("start_line", 1)
    offset = 0
    for chunk in chunks:
        meta = chunk.metadata
        pos = meta.pop("start_index")
        if symbols is not None:
            meta["symbols"] = "{}"
        if pos < offset:
            # A repeated or unlocatable substring must not acquire bogus citations.
            meta.pop("start_line", None)
            continue
        start_line += doc.page_content.count("\n", offset, pos)
        offset = pos
        meta["start_line"] = start_line
        if not symbols:
            continue
        # A long declaration can be split in the middle of a line. Only
        # advertise the symbol on a chunk containing its actual declaration.
        first = start_line + int(pos > 0 and doc.page_content[pos - 1] != "\n")
        end_line = start_line + chunk.page_content.count("\n")
        last = chunk.page_content.rsplit("\n", 1)[-1]
        here = {
            name: line
            for name, line in symbols.items()
            if first <= line <= end_line and (line < end_line or name in last)
        }
        if here:
            meta["symbols"] = json.dumps(here)
    return chunks


def split_document(
    docs: list[Document],
    use_python_for_py: bool = True,
    num_threads: int = 4,
) -> list[Document]:
    """Return chunks ordered by input and propagate any worker exception."""
    if num_threads < 1:
        raise ValueError("num_threads must be positive")
    if not docs:
        return []
    split = partial(
        _split_single_document,
        py_splitter=get_python_splitter(),
        doc_splitter=get_doc_splitter(),
        use_python_for_py=use_python_for_py,
    )
    if len(docs) == 1 or num_threads == 1:
        return [chunk for doc in docs for chunk in split(doc)]
    with ThreadPoolExecutor(max_workers=min(num_threads, len(docs))) as pool:
        return [chunk for chunks in pool.map(split, docs) for chunk in chunks]
