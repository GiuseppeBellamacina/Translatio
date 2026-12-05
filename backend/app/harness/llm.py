"""The chat model of a ``harness`` provider: every call is answered by the MCP harness."""

from typing import Any

from langchain_core.callbacks import (
    AsyncCallbackManagerForLLMRun,
    CallbackManagerForLLMRun,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda

from app.harness.bridge import bridge


def _messages(prompt_value: Any) -> list[BaseMessage]:
    if hasattr(prompt_value, "to_messages"):
        return prompt_value.to_messages()
    if isinstance(prompt_value, list):
        return prompt_value
    return [HumanMessage(content=str(prompt_value))]


class HarnessChatModel(BaseChatModel):
    """Asks the bridge and waits: the harness behind it is the model."""

    model_name: str = "harness"

    @property
    def _llm_type(self) -> str:
        return "harness"

    def with_structured_output(self, schema: Any, **kwargs: Any) -> Runnable:  # type: ignore[override]
        def _invoke(prompt_value: Any) -> Any:
            raise NotImplementedError("The harness model is async only")

        async def _ainvoke(prompt_value: Any) -> Any:
            return await bridge.ask(_messages(prompt_value), schema, self.model_name)

        return RunnableLambda(_invoke, afunc=_ainvoke)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise NotImplementedError("The harness model is async only")

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        text = await bridge.ask(messages, None, self.model_name)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])
