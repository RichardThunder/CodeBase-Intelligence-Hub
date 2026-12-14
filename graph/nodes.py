"""Request-local routing, audited retrieval and one grounded generation at most."""

import re
from datetime import UTC, datetime
from time import perf_counter

from langchain_core.language_models import BaseLanguageModel
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.retrievers import BaseRetriever
from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from chains.citations import clean_locations
from chains.rag import (
    ANSWER_PROMPT,
    RETRIEVAL_FAILED,
    SearchInput,
    build_search_tool,
    generation_input,
    local_answer,
    lookup_symbol,
    retrieve_evidence,
)
from config.prompts import CODE_GENERATION_SYSTEM_PROMPT
from graph.state import AgentState


def timestamp_node_entry(state: AgentState, node_name: str) -> dict:
    entry = {"node": node_name, "timestamp": datetime.now(UTC).isoformat()}
    return {"timestamps": [*state.get("timestamps", []), entry]}


def _intent(query: str) -> str:
    """Intent changes the generation instructions, never the evidence requirement."""
    if lookup_symbol(query):
        return "code_lookup"
    location = re.match(r"^\s*(?:which|where)\b|^\s*哪个", query, re.IGNORECASE)
    if not location and re.search(
        r"\b(bug|error|fail(?:s|ed|ure)?|debug|crash|exception|timeout)\b|报错|异常|排查|失败|超时",
        query,
        re.IGNORECASE,
    ):
        return "bug_analysis"
    if re.search(
        r"\b(how|why|explain|describe)\b|为什么|如何|解释|原理", query, re.IGNORECASE
    ):
        return "explanation"
    if location or re.search(
        r"\b(where|locate|which file|what function)\b|哪里|在哪|哪个文件",
        query,
        re.IGNORECASE,
    ):
        return "code_lookup"
    return "general_qa"


def orchestrator_node(state: AgentState, llm: BaseLanguageModel | None = None) -> dict:
    """No classifier round trip or model-chosen tool. Keep llm for old callers."""
    query = state.get("user_query")
    return {
        "intent": _intent(query)
        if isinstance(query, str) and len(query) <= 4096
        else "general_qa",
        "intent_confidence": None,  # A rule match does not yield a calibrated probability.
        "next_agent": "retrieval",
        **timestamp_node_entry(state, "orchestrator"),
    }


def retrieval_node(
    state: AgentState, retriever: BaseRetriever | StructuredTool
) -> dict:
    """Execute the one bound tool. Traces contain no source text or raw exceptions."""
    tool = (
        retriever
        if isinstance(retriever, StructuredTool)
        else build_search_tool(retriever)
    )
    start = perf_counter()
    chunks, symbol, error = [], None, None
    try:
        question = SearchInput(query=state.get("user_query")).query
    except ValidationError:
        status, error = "invalid", "invalid_query"
    else:
        try:
            symbol, chunks = retrieve_evidence(tool, question)
            status = "ok" if chunks else "empty"
        except Exception:  # noqa: BLE001 - expose a typed tool failure only
            status, error = "error", "retrieval_failed"
    return {
        "retrieved_chunks": chunks,
        "lookup_symbol": symbol,
        "error_message": error,
        "tool_trace": {
            "tool": tool.name,
            "status": status,
            "count": len(chunks),
            "latency_ms": round((perf_counter() - start) * 1000, 3),
        },
        "next_agent": "synthesizer",
        **timestamp_node_entry(state, "retrieval"),
    }


def synthesizer_node(state: AgentState, llm: BaseLanguageModel) -> dict:
    """Avoid generating a speculative answer on missing or unavailable evidence."""
    chunks = state.get("retrieved_chunks", [])
    symbol = state.get("lookup_symbol")
    if state.get("error_message"):
        mode = "error"
        answer = (
            "问题不能为空或超过 4096 个字符。"
            if state["error_message"] == "invalid_query"
            else RETRIEVAL_FAILED
        )
    elif (answer := local_answer(symbol, chunks)) is not None:
        mode = "definition" if chunks else "abstain"
    else:
        mode = "generation"
        inputs = generation_input(
            state["user_query"], chunks, state.get("intent", "general_qa")
        )
        answer = clean_locations(
            (ANSWER_PROMPT | llm | StrOutputParser()).invoke(inputs)
        )
    return {
        "final_answer": answer,
        "answer_mode": mode,
        "iteration_count": 1,
        **timestamp_node_entry(state, "synthesizer"),
    }


# Compatibility helpers for the experimental builder. None is registered as a
# production tool. The graph above combines analysis and synthesis in one call.
def analysis_node(state: AgentState, llm: BaseLanguageModel) -> dict:
    result = synthesizer_node(state, llm)
    return {
        "analysis_results": [
            {
                "analysis": result["final_answer"],
                "chunks_analyzed": len(state.get("retrieved_chunks", [])),
            }
        ],
        "next_agent": "synthesizer",
        **timestamp_node_entry(state, "analysis"),
    }


def code_node(state: AgentState, llm: BaseLanguageModel) -> dict:
    """Produce a draft only. No code execution or write tools are available."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", CODE_GENERATION_SYSTEM_PROMPT),
            ("human", "{query}"),
        ]
    )
    draft = (prompt | llm | StrOutputParser()).invoke({"query": state["user_query"]})
    return {
        "code_outputs": [{"generated_code": draft, "requires_approval": True}],
        "requires_human_approval": True,
        "next_agent": "human_approval",
        **timestamp_node_entry(state, "code"),
    }


def search_node(state: AgentState) -> dict:
    return {
        "search_results": [
            {"query": state["user_query"], "results": "Search not configured"}
        ],
        "next_agent": "synthesizer",
        **timestamp_node_entry(state, "search"),
    }


def human_approval_node(state: AgentState) -> dict:
    return {
        "requires_human_approval": True,
        "human_approval_given": state.get("human_approval_given", False),
    }
