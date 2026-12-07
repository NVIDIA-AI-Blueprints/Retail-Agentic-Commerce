# SPDX-FileCopyrightText: Copyright (c) 2026, NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bounded model and tool loop for search, ultrafast recommendations, and the
merchant agent."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    convert_to_openai_messages,
)
from langchain_core.tools import BaseTool
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from .models import CALL_TIMEOUT_SECONDS, retry_nim

# What the model sees when a tool fails: True for the error text, or a callable
# that turns the exception into the message.
type ToolErrors = bool | Callable[[Exception], str]


class ToolLoopState(MessagesState):
    model_turns: int


def build_tool_loop(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    prompt: str,
    *,
    max_iterations: int,
    handle_tool_errors: ToolErrors = True,
) -> Callable[[list[AnyMessage]], Awaitable[AIMessage]]:
    """Compile a ReAct loop: the model calls tools until it answers.

    The model gets at most ``max_iterations`` rounds of tool calls. The call after
    the last round has no tools, so it answers; a model that still returns tool
    calls there leaves them on the returned message.
    """
    bound_model = model.bind_tools(list(tools))
    system = SystemMessage(content=prompt)

    async def call_model(
        state: ToolLoopState,
    ) -> dict[str, list[BaseMessage] | int]:
        messages = [system, *state["messages"]]
        caller = bound_model if state["model_turns"] < max_iterations else model

        async def collect_stream() -> AIMessage:
            response: AIMessage | None = None
            try:
                async for chunk in caller.astream(messages):
                    if isinstance(response, AIMessageChunk) and isinstance(
                        chunk, AIMessageChunk
                    ):
                        response = response + chunk
                    elif isinstance(chunk, AIMessage):
                        response = chunk
            except ValueError as error:
                if str(error) == "No generation chunks were returned":
                    raise RuntimeError("No response received from agent") from error
                raise
            if response is None:
                raise RuntimeError("No response received from agent")
            if isinstance(response, AIMessageChunk):
                # ChatNVIDIA needs the OpenAI tool-call wire format in history.
                kwargs = dict(response.additional_kwargs)
                if response.tool_calls and not kwargs.get("tool_calls"):
                    kwargs["tool_calls"] = convert_to_openai_messages(response)[
                        "tool_calls"
                    ]
                response = AIMessage(
                    content=response.content,
                    additional_kwargs=kwargs,
                    response_metadata=response.response_metadata,
                    usage_metadata=response.usage_metadata,
                    id=response.id,
                )
            return response

        # The instrumented model call is traced with its messages, tool calls, and
        # token counts, under this LangGraph node's span.
        response = await retry_nim(
            lambda: asyncio.wait_for(collect_stream(), CALL_TIMEOUT_SECONDS)
        )
        if response.response_metadata.get("finish_reason") == "length":
            raise RuntimeError("LLM output truncated (finish_reason='length').")
        if (
            not response.tool_calls
            and not response.invalid_tool_calls
            and not str(response.content).strip()
        ):
            raise RuntimeError(
                "LLM returned an empty response (no content, no tool calls)."
            )
        return {"messages": [response], "model_turns": state["model_turns"] + 1}

    def next_step(state: ToolLoopState) -> Literal["tools", "__end__"]:
        # A model turn after the last tool round may answer, but cannot call tools.
        response = state["messages"][-1]
        if (
            isinstance(response, AIMessage)
            and response.tool_calls
            and state["model_turns"] <= max_iterations
        ):
            return "tools"
        return "__end__"

    graph = StateGraph(ToolLoopState)
    graph.add_node("agent", call_model)
    graph.add_node(
        "tools", ToolNode(list(tools), handle_tool_errors=handle_tool_errors)
    )
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", next_step)
    graph.add_edge("tools", "agent")
    workflow = graph.compile()

    async def run(messages: list[AnyMessage]) -> AIMessage:
        state = await workflow.ainvoke(
            ToolLoopState(messages=messages, model_turns=0),
            config={"recursion_limit": (max_iterations + 1) * 2},
        )
        response = state["messages"][-1]
        assert isinstance(response, AIMessage)
        return response

    return run


def build_search_workflow(
    model: BaseChatModel,
    product_search: BaseTool,
    prompt: str,
    *,
    max_iterations: int = 2,
) -> Callable[[str], Awaitable[str]]:
    """Compile the two-node tool loop once for a search service."""
    loop = build_tool_loop(
        model, [product_search], prompt, max_iterations=max_iterations
    )

    async def run(input_message: str) -> str:
        response = await loop([HumanMessage(content=input_message)])
        if response.tool_calls:
            return (
                "The tool calling agent could not produce a final answer within "
                f"{max_iterations} iterations. The agent repeatedly called tools "
                "without converging on a response."
            )
        return str(response.content)

    return run
