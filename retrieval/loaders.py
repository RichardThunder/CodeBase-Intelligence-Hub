"""Read repository files without descending into dependencies or following links."""

import ast
import json
import os
import tokenize
from collections.abc import Iterator
from pathlib import Path

from langchain_core.documents import Document

_EXCLUDED_DIRS = {
    "venv",
    "env",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "chroma_db",
}
_PYTHON_SEGMENT_THRESHOLD = 500


def _sources(root: Path) -> Iterator[Path]:
    # Filter directories before descent. Do not silently turn an I/O failure into
    # a successful partial scan: ingestion would remove the missing files.
    with os.scandir(root) as entries:
        children = sorted(entries, key=lambda item: item.name)
    for entry in children:
        name = entry.name
        if name.startswith("."):
            continue
        if entry.is_dir(follow_symlinks=False):
            if name not in _EXCLUDED_DIRS and not name.endswith(".egg-info"):
                yield from _sources(Path(entry.path))
        elif name.endswith((".py", ".md")) and entry.is_file(follow_symlinks=False):
            yield Path(entry.path)


def _python_documents(code: str, metadata: dict) -> Iterator[Document]:
    """Parse once and keep original lines, including decorators and module code."""
    try:
        tree = ast.parse(code, filename=metadata["source"])
    except SyntaxError:
        # Even incomplete Python in an editor is useful for text retrieval.
        yield Document(page_content=code, metadata={**metadata, "parse_error": True})
        return

    definitions = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    # An empty mapping distinguishes parsed code without definitions from
    # old unstructured documents that have not been checked by the parser.
    metadata = {**metadata, "symbols": "{}"}
    lines = code.split("\n")
    if len(lines) - int(code.endswith("\n")) <= _PYTHON_SEGMENT_THRESHOLD:
        if definitions:
            metadata["symbols"] = json.dumps(
                {node.name: node.lineno for node in definitions}
            )
        yield Document(page_content=code, metadata=metadata)
        return

    # Keep gaps separate instead of synthesizing a summary with invalid line numbers.
    cursor = 0
    for node in definitions:
        first = node.decorator_list[0] if node.decorator_list else node
        start = first.lineno - 1
        end = node.end_lineno
        gap = "\n".join(lines[cursor:start])
        if gap.strip():
            yield Document(
                page_content=gap, metadata={**metadata, "start_line": cursor + 1}
            )
        yield Document(
            page_content="\n".join(lines[start:end]),
            metadata={
                **metadata,
                "start_line": start + 1,
                "content_type": "functions_classes",
                "symbols": json.dumps({node.name: node.lineno}),
            },
        )
        cursor = end
    tail = "\n".join(lines[cursor:])
    if tail.strip():
        yield Document(
            page_content=tail, metadata={**metadata, "start_line": cursor + 1}
        )


def load_docs_simple(dir_path: str) -> list[Document]:
    """Read Python and Markdown as text using the same inclusion rules."""
    documents = []
    for path in _sources(Path(dir_path).resolve(strict=True)):
        python = path.suffix == ".py"
        metadata = {
            "source": str(path),
            "file_path": str(path),
            "language": "python" if python else "markdown",
            "start_line": 1,
        }
        try:
            if python:
                with tokenize.open(path) as stream:
                    text = stream.read()
            else:
                text = path.read_text(encoding="utf-8-sig")
        except (UnicodeError, SyntaxError) as error:
            raise ValueError(f"Cannot decode {path}") from error
        documents.append(Document(page_content=text, metadata=metadata))
    return documents


def parse_documents(docs: list[Document]) -> list[Document]:
    """Parse loaded sources so an incremental scan can omit unchanged files."""
    result = []
    for doc in docs:
        if doc.metadata.get("language") == "python":
            result.extend(_python_documents(doc.page_content, doc.metadata))
        else:
            result.append(doc)
    return result


def load_codebase_with_parser(repo_path: str) -> list[Document]:
    """Extract top-level definitions and split Python files over 500 lines."""
    return parse_documents(load_docs_simple(repo_path))
