from typing import Any

from agents.llm import cached_llm_call, get_llm
from agents.state import AgentState
from store.tracking import tracked

IDK = "I don't know based on the available sources."

DIRECT_PROMPT = "Answer the user's question correctly and briefly, in at most a few sentences."
GROUNDED_PROMPT = f"""Answer the question using only the sources below, never your own knowledge.
Cite every claim with the label of its source in square brackets, e.g. [app/api.py:1-50] or [https://github.com/o/r/issues/1].
If the sources do not contain the answer, reply exactly: {IDK}"""


def format_chunks(chunks: list[dict[str, Any]]) -> str:
    return "\n\n".join(f"[{c['path']}:{c['start_line']}-{c['end_line']}]\n{c['content']}" for c in chunks)


def format_issues(issues: list[dict[str, Any]]) -> str:
    return "\n\n".join(f"[{i['url']}] ({i['state']}) {i['title']}\n{i['body']}" for i in issues)


@tracked("writer")
def writer(state: AgentState) -> AgentState:
    query = state["query"]
    if state["route"] == "direct":
        messages = [("system", DIRECT_PROMPT), ("human", query)]
    else:
        sources = format_chunks(state["chunks"]) if state["route"] == "retrieve" else format_issues(state["issues"])
        messages = [("system", GROUNDED_PROMPT), ("human", f"Sources:\n{sources or '(none)'}\n\nQuestion: {query}")]
    answer: str = cached_llm_call(lambda: get_llm().invoke(messages).text)
    # Models sometimes wrap the refusal in extra words; the contract is the exact sentence.
    return {"answer": IDK if IDK in answer else answer}
