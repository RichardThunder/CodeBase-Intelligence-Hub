"""Build the request-scoped, evidence-first LangGraph workflow."""

from langchain_core.language_models import BaseLanguageModel
from langchain_core.retrievers import BaseRetriever
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from chains.rag import build_search_tool
from config.settings import Settings
from graph.nodes import orchestrator_node, retrieval_node, synthesizer_node
from graph.state import AgentState, QuestionState


def build_graph(
    retriever: BaseRetriever,
    llm: BaseLanguageModel,
    settings: Settings,
) -> CompiledStateGraph:
    """Compile once. Neither input fields nor a previous turn can bypass retrieval."""
    tool = build_search_tool(retriever)
    workflow = StateGraph(AgentState, input_schema=QuestionState)
    workflow.add_node("orchestrator", orchestrator_node)
    workflow.add_node("retrieval", lambda state: retrieval_node(state, tool))
    workflow.add_node("synthesizer", lambda state: synthesizer_node(state, llm))

    workflow.add_edge(START, "orchestrator")
    workflow.add_edge("orchestrator", "retrieval")
    workflow.add_edge("retrieval", "synthesizer")
    workflow.add_edge("synthesizer", END)
    # The API already tracks bounded history. Checkpointing every retrieved chunk
    # by session here would retain and replay stale evidence across requests.
    return workflow.compile()


def build_graph_from_settings(
    retriever: BaseRetriever,
    llm: BaseLanguageModel,
    settings: Settings | None = None,
) -> CompiledStateGraph:
    return build_graph(retriever, llm, settings or Settings())
