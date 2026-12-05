from typing import Literal

from pydantic import BaseModel, Field

from agents.llm import get_llm
from agents.state import AgentState

PROMPT = """Pick the route that best answers the user's query.
- retrieve: questions about the indexed code and docs (how something is implemented, where it lives).
- tool: questions about GitHub issues (open bugs, reported problems, issue status).
- direct: anything else: general knowledge, definitions, small talk."""


class RouteDecision(BaseModel):
    route: Literal["retrieve", "tool", "direct"]
    reason: str = Field(description="One short sentence explaining the choice.")


def router(state: AgentState) -> AgentState:
    decision = get_llm().with_structured_output(RouteDecision).invoke(
        [("system", PROMPT), ("human", state["query"])]
    )
    assert isinstance(decision, RouteDecision)
    return {"route": decision.route, "route_reason": decision.reason}
