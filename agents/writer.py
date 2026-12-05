from agents.llm import get_llm
from agents.state import AgentState

PROMPT = "Answer the user's question correctly and briefly, in at most a few sentences."


def writer(state: AgentState) -> AgentState:
    message = get_llm().invoke([("system", PROMPT), ("human", state["query"])])
    return {"answer": message.text}
