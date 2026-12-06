from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    query: str
    route: str
    route_reason: str
    chunks: list[dict[str, Any]]  # set by the retriever: path, start_line, end_line, content
    issues: list[dict[str, Any]]  # set by the tool agent: title, url, state, body
    answer: str
