import re
from typing import Any

from agents.llm import cached_llm_call, get_llm
from agents.state import AgentState
from store.tracking import tracked

IDK = "I don't know based on the available sources."

DIRECT_PROMPT = "Answer the user's question correctly and briefly, in at most a few sentences."
GROUNDED_PROMPT = f"""Answer the question using only the sources below, never your own knowledge.
Each source starts with an ID such as [S1]. Cite every claim with the ID of its source, e.g. [S1] or [S2][S3].
Cite only with these IDs.
If the sources do not contain the answer, reply exactly: {IDK}"""

# [S1] or [S1, S3]: the IDs the model was asked to cite with.
SOURCE_IDS = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)*)\]")


def number_sources(state: AgentState) -> list[tuple[str, str]]:
    """(citation label, text shown to the model) for each source, in order: S1, S2, ..."""
    if state["route"] == "retrieve":
        return [(f"{c['path']}:{c['start_line']}-{c['end_line']}", f"file {c['path']}\n{c['content']}")
                for c in state["chunks"]]
    return [(i["url"], f"({i['state']}) {i['title']}\n{i['body']}") for i in state["issues"]]


def resolve_citations(answer: str, labels: list[str]) -> str:
    """Swap each [Sn] for its real label. The model never writes a path or line range itself, so it can't invent
    one (it did, measured by evals/run.py). An ID with no matching source is left as written, so the eval sees it."""
    def swap(match: re.Match[str]) -> str:
        numbers = [int(part.strip()[1:]) for part in match[1].split(",")]
        if not all(1 <= n <= len(labels) for n in numbers):
            return match[0]
        return "".join(f"[{labels[n - 1]}]" for n in numbers)

    return SOURCE_IDS.sub(swap, answer)


@tracked("writer")
def writer(state: AgentState) -> AgentState:
    query = state["query"]
    if state["route"] == "direct":
        messages = [("system", DIRECT_PROMPT), ("human", query)]
        labels: list[str] = []
    else:
        sources = number_sources(state)
        labels = [label for label, _ in sources]
        text = "\n\n".join(f"[S{n}] {body}" for n, (_, body) in enumerate(sources, start=1)) or "(none)"
        messages = [("system", GROUNDED_PROMPT), ("human", f"Sources:\n{text}\n\nQuestion: {query}")]
    answer: str = cached_llm_call(lambda: get_llm().invoke(messages).text)
    # Models sometimes wrap the refusal in extra words; the contract is the exact sentence.
    return {"answer": IDK if IDK in answer else resolve_citations(answer, labels)}
