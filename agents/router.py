from typing import Literal

from pydantic import BaseModel, Field

from agents.llm import cached_llm_call, get_llm
from agents.state import AgentState
from store.tracking import tracked

PROMPT = """Pick the route that best answers the user's query.
- retrieve: questions about the AgentFlow project's own code and docs (how it works, where something is implemented).
- tool: questions about GitHub issues (open bugs, reported problems, issue status).
- direct: anything else: general knowledge, definitions, small talk."""


class RouteDecision(BaseModel):
    route: Literal["retrieve", "tool", "direct"]
    reason: str = Field(description="One short sentence explaining the choice.")


@tracked("router")
def router(state: AgentState) -> AgentState:
    def ask() -> dict[str, str]:
        decision = get_llm().with_structured_output(RouteDecision).invoke([("system", PROMPT), ("human", state["query"])])
        assert isinstance(decision, RouteDecision)
        return decision.model_dump()

    decision = RouteDecision.model_validate(cached_llm_call(ask))
    return {"route": decision.route, "route_reason": decision.reason}
