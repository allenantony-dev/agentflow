from typing import TypedDict


class AgentState(TypedDict, total=False):
    query: str
    route: str
    route_reason: str
    answer: str
