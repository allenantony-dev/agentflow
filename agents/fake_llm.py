import time
from collections.abc import Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.utils.function_calling import convert_to_openai_tool


class FakeChatModel(BaseChatModel):
    """Stand-in model for LLM_MODEL=fake, so tests run without an API key, quota or network.

    It answers tool calls with fixed arguments. `route` picks the router's decision (an invalid value
    makes the router fail validation), and `delay_s` makes each call slow enough to kill a worker mid-job.
    """

    delay_s: float = 0.0
    route: str = "direct"
    tool_names: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable[Any, AIMessage]:
        return self.model_copy(update={"tool_names": [convert_to_openai_tool(t)["function"]["name"] for t in tools]})

    def _generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        time.sleep(self.delay_s)
        if not self.tool_names:
            message = AIMessage(content="Fake answer.")
        else:
            name = self.tool_names[0]
            args = {"route": self.route, "reason": "fake"} if name == "RouteDecision" else {"repo": "octo/fake", "query": "fake"}
            message = AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": "fake-call"}])
        return ChatResult(generations=[ChatGeneration(message=message)])
