"""One invocation owns its evidence. The API owns conversation history."""

from typing import NotRequired

from typing_extensions import TypedDict


class QuestionState(TypedDict):
    user_query: str
    session_id: NotRequired[str]
    history: NotRequired[list[dict]]


class AgentState(QuestionState, total=False):
    intent: str
    intent_confidence: float | None
    next_agent: str
    retrieved_chunks: list[dict]
    analysis_results: list[dict]
    code_outputs: list[dict]
    search_results: list[dict]
    final_answer: str
    answer_mode: str
    tool_trace: dict
    lookup_symbol: str | None
    requires_human_approval: bool
    human_approval_given: bool
    error_message: str | None
    iteration_count: int
    timestamps: list[dict]
