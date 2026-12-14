"""A read-only, pre-scored BM25 inverted index specialized for source code."""

import json
import re
from bisect import bisect_left
from collections import Counter, defaultdict
from heapq import nlargest
from math import log1p

from langchain_core.documents import Document

_WORDS = re.compile(r"[A-Za-z_][A-Za-z_0-9]*|[\u3400-\u9fff]+|\d+")
_PARTS = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|[A-Z]+|\d+")
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "what",
        "when",
        "where",
        "which",
        "why",
        "with",
    ]
)


def tokens(text: str):
    """Keep exact identifiers and also match their snake/camel parts and CJK bigrams."""
    for word in _WORDS.findall(text):
        if word[0] >= "\u3400":
            for i in range(len(word) - 1):
                yield word[i : i + 2]
            continue
        name = word.lower()
        if name not in _STOP:
            yield name
        for part in _PARTS.findall(word):
            part = part.lower()
            if part != name and part not in _STOP:
                yield part


def _definitions(doc: Document) -> dict:
    try:
        data = json.loads(doc.metadata.get("symbols", "{}"))
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _link_neighbors(docs: list[Document]) -> None:
    """Supply small verbatim windows across split boundaries, never across files."""
    files = defaultdict(list)
    for doc in docs:
        meta = doc.metadata
        path = meta.get("file_path") or meta.get("source")
        if path and path.endswith(".py") and type(meta.get("start_line")) is int:
            files[(meta.get("repo_root"), path)].append(doc)
    for rows in files.values():
        rows.sort(key=lambda doc: doc.metadata["start_line"])
        decorator = ""
        for i, doc in enumerate(rows):
            if i:
                before = rows[i - 1].page_content.splitlines()
                tail = "\n".join(before[-10:])[-340:]
                doc.metadata["before"] = (decorator + "\n" + tail).strip()
            if i + 1 < len(rows):
                after = rows[i + 1].page_content
                overlap = (
                    doc.metadata["start_line"]
                    + doc.page_content.count("\n")
                    - rows[i + 1].metadata["start_line"]
                    + 1
                )
                doc.metadata["after"] = "\n".join(
                    after.splitlines()[max(0, overlap) :]
                )[:480]
            for line in doc.page_content.splitlines():
                if line.lstrip().startswith("@"):
                    decorator = line.strip()[:120]
                elif line.startswith(("class ", "def ", "async def ")) and _definitions(
                    doc
                ):
                    decorator = ""


class CodeIndex:
    """Build sparse postings once per snapshot. A question only touches matching lists."""

    def __init__(self, docs: list[Document]):
        self.docs = docs
        _link_neighbors(docs)
        self.symbols = defaultdict(list)
        definitions = defaultdict(set)
        frequencies = []
        df = Counter()
        for i, doc in enumerate(docs):
            path = (
                doc.metadata.get("relative_path")
                or doc.metadata.get("file_path")
                or doc.metadata.get("source", "")
            )
            freq = Counter(tokens(doc.page_content))
            freq.update(tokens(str(path)))
            for name, line in _definitions(doc).items():
                if type(line) is not int or line < 1:
                    continue
                if path:
                    definitions[(doc.metadata.get("repo_root"), path)].add((line, name))
                self.symbols[name].append(i)
                freq.update(tokens(name))
            frequencies.append(freq)
            df.update(freq.keys())
        # A chunk can start midway through a function. Give the generator a
        # navigation hint without claiming that the previous symbol owns this code.
        locations = {key: sorted(rows) for key, rows in definitions.items()}
        for doc in docs:
            meta = doc.metadata
            start = meta.get("start_line")
            path = (
                meta.get("relative_path") or meta.get("file_path") or meta.get("source")
            )
            rows = locations.get((meta.get("repo_root"), path))
            if rows and type(start) is int and not _definitions(doc):
                pos = bisect_left(rows, (start, ""))
                if pos:
                    meta["preceding_symbol"] = rows[pos - 1][1]
        n = len(docs)
        average = (sum(f.total() for f in frequencies) / max(n, 1)) or 1
        self.postings = defaultdict(list)
        idf = {
            term: log1p((n - count + 0.5) / (count + 0.5)) for term, count in df.items()
        }
        # BM25 with k1=1.2 and b=0.75. Store the document-dependent weights at build time.
        for i, freq in enumerate(frequencies):
            norm = 1.2 * (0.25 + 0.75 * freq.total() / average)
            for term, tf in freq.items():
                weight = idf[term] * tf * 2.2 / (tf + norm)
                self.postings[term].append((i, weight))

    def search(self, query: str, limit: int) -> tuple[list[Document], bool]:
        scores = defaultdict(float)
        exact = False
        for word in dict.fromkeys(_WORDS.findall(query)):
            for i in self.symbols.get(word, ()):
                scores[i] += 12.0
                exact = True
        # Incidental CJK bigrams and short fragments in comments often look rare.
        # Require a selective identifier-like anchor in the winning chunk.
        selective = set()
        for term in dict.fromkeys(tokens(query)):
            postings = self.postings.get(term, ())
            if not postings:
                continue
            if (
                len(term) >= 3
                and term.isascii()
                and len(postings) <= max(1, len(self.docs) * 0.15)
            ):
                selective.update(i for i, _ in postings)
            for i, weight in postings:
                scores[i] += weight
        ranked = nlargest(limit, scores, key=scores.get)
        confident = exact or bool(
            ranked and ranked[0] in selective and scores[ranked[0]] >= 2.0
        )
        return [self.docs[i] for i in ranked], confident
