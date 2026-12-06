from typing import Any

import httpx
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from agents.llm import cached_llm_call, get_llm
from agents.state import AgentState
from app.config import settings
from store.tracking import tracked

PROMPT = """Call search_github_issues to find GitHub issues relevant to the user's question.
Use the repository the user names, as owner/name. Use a few specific keywords as the query, not the whole question."""


class IssueSearch(BaseModel):
    # The LLM fills these in, so they are validated before they reach the GitHub URL.
    repo: str = Field(pattern=r"^[\w.-]+/[\w.-]+$", description="Repository as owner/name, e.g. fastapi/fastapi")
    query: str = Field(min_length=1, max_length=200, description="A few keywords to search issue titles and bodies")
    limit: int = Field(default=5, ge=1, le=10)


@tool(args_schema=IssueSearch)
def search_github_issues(repo: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Search the issues of a GitHub repository by keywords."""
    headers = {"Accept": "application/vnd.github+json"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    response = httpx.get(
        f"{settings.github_api_url}/search/issues",
        params={"q": f"{query} repo:{repo} is:issue", "per_page": limit},
        headers=headers,
        timeout=10,
    )
    response.raise_for_status()
    return [
        {"title": item["title"], "url": item["html_url"], "state": item["state"], "body": (item["body"] or "")[:500]}
        for item in response.json()["items"]
    ]


@tracked("tool_agent")
def tool_agent(state: AgentState) -> AgentState:
    def choose_args() -> dict[str, Any]:
        llm = get_llm().bind_tools([search_github_issues], tool_choice="search_github_issues")
        message = llm.invoke([("system", PROMPT), ("human", state["query"])])
        return message.tool_calls[0]["args"]  # tool_choice forces exactly this call

    # If GitHub fails, the retry reuses the cached arguments and only repeats the HTTP call.
    return {"issues": search_github_issues.invoke(cached_llm_call(choose_args))}
