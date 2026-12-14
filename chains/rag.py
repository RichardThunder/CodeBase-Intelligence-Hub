"""Shared read-only retrieval and generation for the graph and LangServe."""

import ast
import json
import re
from itertools import islice
from pathlib import Path
from typing import Any

from langchain_core.documents import Document
from langchain_core.language_models import BaseLanguageModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import (
    Runnable,
    RunnableBranch,
    RunnableLambda,
    RunnablePassthrough,
)
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from chains.citations import filter_locations
from config.prompts import SYNTHESIZER_SYSTEM_PROMPT
from retrieval.lexical import tokens

MAX_CHUNKS = 5
MAX_CONTENT = 1200
NO_EVIDENCE = "当前索引中没有找到足够的代码证据，无法确认。"
RETRIEVAL_FAILED = "检索服务暂时不可用，无法核实答案，请稍后重试。"


class SearchInput(BaseModel):
    """The model and caller cannot supply a path, a collection or arbitrary kwargs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=4096)


def _source(doc: Document) -> str:
    return str(
        doc.metadata.get("relative_path")
        or doc.metadata.get("file_path")
        or doc.metadata.get("source")
        or "unknown"
    )


def build_search_tool(retriever: BaseRetriever) -> StructuredTool:
    """Bind the configured read-only collection once, without a tool-selection loop."""

    def search_code(query: str) -> list[dict]:
        """Retrieve bounded evidence from the configured repository index."""
        chunks = []
        roots = {}
        docs = list(islice(retriever.invoke(query), MAX_CHUNKS))
        for doc in docs:
            root = doc.metadata.get("repo_root")
            roots.setdefault(root, len(roots) + 1)
        for rank, doc in enumerate(docs):
            content = doc.page_content[:MAX_CONTENT]
            if not content.strip():
                continue
            path = _source(doc)[:1024]
            metadata = {
                key: value
                for key in (
                    "language",
                    "start_line",
                    "end_line",
                    "symbols",
                    "parse_error",
                    "preceding_symbol",
                )
                if isinstance((value := doc.metadata.get(key)), (int, str))
                and (not isinstance(value, str) or len(value) <= 4096)
            }
            # Neighbor text is for explanations, never for exact definition checks.
            if rank < 3 and path.endswith(".py"):
                before, after = doc.metadata.get("before"), doc.metadata.get("after")
                if isinstance(before, str) or isinstance(after, str):
                    window = "\n…\n".join(
                        part
                        for part in (before, content, after)
                        if isinstance(part, str) and part
                    )
                    metadata["excerpt"] = _excerpt(
                        {"content": window}, set(tokens(query)), (840, 720, 510)[rank]
                    )[:MAX_CONTENT]
            if len(roots) > 1:
                # Never collapse e.g. two distinct repositories' src/main.py.
                root = doc.metadata.get("repo_root")
                name = Path(str(root)).name[:80] if root else "unknown"
                metadata["repository"] = f"{roots[root]} ({name})"
            chunks.append({"file_path": path, "content": content, "metadata": metadata})
        return chunks

    return StructuredTool.from_function(search_code, args_schema=SearchInput)


# Match the whole question. A request to also explain a symbol needs generation.
_NAME = r"`?([a-zA-Z_][a-zA-Z0-9_]*)(?:\(\))?`?"
_KIND = r"(?:(?:the\s+)?(?:function|class|method)\s+)?"
_ZH_WHERE = r"在哪(?:里|儿|个(?:文件|模块)(?:里|中)?)?"
_ZH_ACTION = r"(?:定义|实现|声明)"
_DEFINITION_PATTERNS = (
    re.compile(
        rf"where\s+is\s+{_KIND}{_NAME}\s+(?:defined|implemented|declared)[?？]?",
        re.IGNORECASE,
    ),
    re.compile(
        rf"which\s+(?:file|module)\s+(?:defines|implements|declares)\s+{_KIND}{_NAME}[?？]?",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:where|in\s+which\s+(?:file|module))\s+is\s+(?:the\s+)?{_NAME}"
        rf"\s+(?:function|class|method)\s+(?:defined|implemented|declared)[?？]?",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:where\s+can\s+(?:i|we)\s+find|(?:which|what)\s+(?:file|module)\s+(?:contains|has))"
        rf"\s+(?:the\s+)?(?:definition|implementation)"
        rf"\s+of\s+{_KIND}{_NAME}[?？]?",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:我)?(?:想看|想找|要看|查看|查找)?\s*{_NAME}\s*(?:类|函数|方法)?的?{_ZH_ACTION}"
        rf"[，,]?\s*(?:应该|该|要)?(?:打开|查看|看|去)?哪个(?:源文件|文件|模块)[?？]?"
    ),
    re.compile(
        rf"(?:(?:模块)?顶层的?\s*)?{_NAME}\s*(?:这个|该)?(?:顶层)?(?:类|函数|方法)?\s*(?:是)?"
        rf"(?:{_ZH_WHERE}(?:{_ZH_ACTION})?|(?:的)?{_ZH_ACTION}{_ZH_WHERE})(?:的)?[?？]?"
    ),
    re.compile(rf"{_ZH_WHERE}(?:能|可以)?找到\s*{_NAME}\s*(?:的)?{_ZH_ACTION}[?？]?"),
)


def lookup_symbol(question: str) -> str | None:
    for pattern in _DEFINITION_PATTERNS:
        if match := pattern.fullmatch(question.strip()):
            return match.group(1)
    return None


def _definition_line(chunk: dict, symbol: str) -> int | None:
    """Return an indexed line, zero for a legacy match without a line, or None."""
    metadata = chunk["metadata"]
    if not chunk["file_path"].endswith(".py") or metadata.get("parse_error"):
        return None
    symbols = metadata.get("symbols")
    if symbols is not None:
        try:
            table = json.loads(symbols)
        except (TypeError, ValueError, RecursionError):
            return None
        line = table.get(symbol) if isinstance(table, dict) else None
        if type(line) is int and line > 0:
            return line
        return None
    # In legacy collections require a parsable snippet, not a text mention.
    try:
        body = ast.parse(chunk["content"]).body
    except (SyntaxError, ValueError, RecursionError):
        return None
    for node in body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == symbol
        ):
            return 0  # The chunk's offset within the file is unknown.
    return None


def retrieve_evidence(
    tool: StructuredTool, question: str
) -> tuple[str | None, list[dict]]:
    symbol = lookup_symbol(question)
    chunks = tool.invoke({"query": symbol or question})
    if symbol:
        chunks = [
            {**chunk, "definition_line": line}
            for chunk in chunks
            if (line := _definition_line(chunk, symbol)) is not None
        ]
    return symbol, chunks


def _citation(chunk: dict) -> str:
    repository = chunk["metadata"].get("repository")
    prefix = f"仓库 {repository} " if repository else ""
    line = chunk.get("definition_line")
    suffix = f" 第 {line} 行" if line else ""
    return f"{prefix}`{chunk['file_path']}`{suffix}"


def local_answer(symbol: str | None, chunks: list[dict]) -> str | None:
    if not chunks:
        return NO_EVIDENCE
    if not symbol:
        return None
    paths = dict.fromkeys(_citation(chunk) for chunk in chunks)
    return f"`{symbol}` 的定义位于 " + "、".join(paths) + "。"


def format_docs(docs: list[Document]) -> str:
    """Format documents for callers of the original LCEL utility."""
    return (
        "\n\n".join(
            f"【文档 {i}】来自: {_source(doc)}\n{doc.page_content}"
            for i, doc in enumerate(docs, 1)
        )
        or "(未检索到相关文档)"
    )


ANSWER_PROMPT = ChatPromptTemplate.from_messages(
    [
        ("system", SYNTHESIZER_SYSTEM_PROMPT),
        (
            "human",
            "Question: {question}\nTask: {intent}\nRetrieved evidence:\n{context}",
        ),
    ]
)


def _excerpt(chunk: dict, terms: set[str], budget: int) -> str:
    """Retain matching lines and their neighbors, with explicit gaps in source order."""
    content = chunk["content"]
    if len(content) <= budget:
        return content
    lines = content.splitlines()
    scores = []
    for i, line in enumerate(lines):
        overlap = terms.intersection(tokens(line))
        score = sum(min(len(t), 15) for t in overlap)
        if re.match(r"\s*(?:async )?(?:def|class) ", line):
            score += 4
        stripped = line.lstrip()
        if stripped.startswith(("@", "if ", "else:", "elif ", "with ", "return ")):
            score += 6
        if "(" in line or "=" in line or "." in line and ":" in line:
            score += 3
        if stripped.startswith(("#", '"""', "print(", "from ", "import ")):
            score *= 0.25
        if score:
            scores.append((score, i))
    if not scores:
        return content[:budget] + "…"
    chosen = set()
    remaining = budget
    anchors = [i for _, i in sorted(scores, key=lambda row: -row[0])]
    for delta in (0, 1, -1, 2, -2):
        for anchor in anchors:
            i = anchor + delta
            if i in chosen or not 0 <= i < len(lines) or not lines[i].strip():
                continue
            cost = len(lines[i]) + 1
            if cost <= remaining:
                remaining -= cost
                chosen.add(i)
    if not chosen:
        return lines[anchors[0]][:budget] + "…"
    output, previous = [], -1
    for i in sorted(chosen):
        if i > previous + 1:
            output.append("…")
        output.append(lines[i].rstrip())
        previous = i
    if previous < len(lines) - 1:
        output.append("…")
    return "\n".join(output)


def _needs_walkthrough(question: str, intent: str) -> bool:
    """Separate requests for diagnosis from questions about the error path."""
    if re.search(
        r"详细|逐步|逐行|举例|排查|给(?:出|个|一个)?示例|原理|分析一下|怎么(?:修|解决)"
        r"|(?:给出|写出|展示|提供|解释|分析)完整|完整(?:说明|解释|分析|展示)"
        r"|\b(?:in detail|detailed|debug|step[ -]by[ -]step|walkthrough|diagnose|troubleshoot|fix)\b"
        r"|\b(?:give|show|provide|with)\b.{0,30}\bexamples?\b",
        question,
        re.IGNORECASE,
    ):
        return True
    # A bare incident report can imply a request for help. A question about
    # the error branch (including a yes/no question) asks for repository facts.
    incident = re.search(
        r"\b(?:I|we|my|our)\b|我(?:的|们)?|遇到|一直|无法|崩溃|怎么办",
        question,
        re.IGNORECASE,
    )
    return intent == "bug_analysis" and bool(
        incident
        or not re.search(
            r"[?？]|\b(?:what|which|when|where|how)\b|什么|多少|多久|几次|哪[个里些]|是否|吗",
            question,
            re.IGNORECASE,
        )
    )


def generation_input(
    question: str, chunks: list[dict], intent: str = "general_qa"
) -> dict:
    """Pack short fact questions separately from debugging and detailed walkthroughs."""
    # Long questions and requests for a reason benefit from more evidence.
    # They need not trigger a tutorial unless the user asks for one.
    walkthrough = _needs_walkthrough(question, intent)
    full_context = (
        walkthrough
        or len(question) > 180
        or bool(re.search(r"为什么|\bwhy\b", question, re.IGNORECASE))
    )
    if walkthrough:
        style = "Explain the reasoning, distinguish observations from hypotheses and give a verification step."
    elif full_context:
        style = (
            "Answer directly in up to three short sentences (under 50 words or 80 Chinese characters plus paths). "
            "Give the reason and each requested fact, preserving exact values, conditions and identifiers. "
            "No restatement, headings or preamble."
        )
    else:
        style = (
            "One direct sentence only (under 24 words or 40 Chinese characters plus paths). "
            "Cover each part with exact identifiers, conditions or routes. No examples or preamble."
        )
    terms = set(tokens(question))
    evidence = []
    for i, chunk in enumerate(chunks[:MAX_CHUNKS]):
        previous = chunk["metadata"].get("preceding_symbol")
        hint = f" (preceding definition: {previous})" if previous else ""
        text = (
            chunk["content"]
            if full_context
            else chunk["metadata"].get("excerpt")
            or _excerpt(chunk, terms, (560, 400, 300, 260, 260)[i])
        )
        evidence.append(f"{_citation(chunk)}{hint}\n{text}")
    return {
        "question": question,
        "context": "\n\n".join(evidence),
        "intent": intent,
        "style": style,
    }


def _build_chain(
    retriever: BaseRetriever, llm: BaseLanguageModel, with_sources: bool
) -> Runnable:
    tool = build_search_tool(retriever)

    def prepare(value: str | dict[str, Any]) -> dict:
        question = value.get("question") if isinstance(value, dict) else value
        question = SearchInput(query=question).query
        symbol, chunks = retrieve_evidence(tool, question)
        return {
            **generation_input(question, chunks),
            "local": local_answer(symbol, chunks),
            "sources": [
                {
                    "file_path": chunk["file_path"],
                    "content_preview": chunk["content"][:200],
                    "metadata": {
                        k: v for k, v in chunk["metadata"].items() if k != "excerpt"
                    },
                }
                for chunk in chunks
            ]
            if with_sources
            else [],
        }

    answer = RunnableBranch(
        (lambda data: data["local"] is not None, lambda data: data["local"]),
        ANSWER_PROMPT | llm | StrOutputParser() | filter_locations,
    )
    if not with_sources:
        return RunnableLambda(prepare) | answer
    return (
        RunnableLambda(prepare)
        | RunnablePassthrough.assign(answer=answer)
        | (lambda data: {"answer": data["answer"], "sources": data["sources"]})
    )


def build_rag_chain(retriever: BaseRetriever, llm: BaseLanguageModel) -> Runnable:
    """Accept a question string or {"question": str} and return an answer string."""
    return _build_chain(retriever, llm, with_sources=False)


def build_rag_chain_with_source(
    retriever: BaseRetriever, llm: BaseLanguageModel
) -> Runnable:
    """Retrieve once and return the answer alongside its actual source candidates."""
    return _build_chain(retriever, llm, with_sources=True)
