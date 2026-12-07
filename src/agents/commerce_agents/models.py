# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""NVIDIA inference settings and transport behavior shared by agent workflows."""

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_nvidia_ai_endpoints import ChatNVIDIA, Model, NVIDIAEmbeddings
from langchain_nvidia_ai_endpoints._statics import MODEL_TABLE
from opentelemetry.trace import StatusCode, Tracer
from pydantic import BaseModel, ConfigDict

logger = logging.getLogger(__name__)
TEMPORARY_STATUSES = {429, 500, 502, 503, 504}
RETRY_DELAYS = (0.25, 0.5, 1.0, 2.0)
# Bound each model call so one stalled request can't use up the caller's deadline.
CALL_TIMEOUT_SECONDS = float(os.getenv("NIM_CALL_TIMEOUT_SECONDS", "30"))


class ModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    temperature: float
    max_tokens: int
    chat_template_kwargs: dict[str, Any]
    response_format: dict[str, Any] | None = None
    guided_json: dict[str, Any] | None = None


def create_chat_model(settings: ModelSettings) -> ChatNVIDIA:
    model = os.getenv("NIM_LLM_MODEL_NAME", "nvidia/nemotron-3.5-lightning-30b-a3b")
    # The pinned adapter performs synchronous model discovery for unknown hosted
    # IDs. NAT also supplied model metadata to bypass this extra startup request.
    MODEL_TABLE.setdefault(
        model, Model(id=model, model_type="chat", client="ChatNVIDIA")
    )
    return ChatNVIDIA(
        model=model,
        base_url=os.getenv("NIM_LLM_BASE_URL") or None,
        temperature=settings.temperature,
        max_completion_tokens=settings.max_tokens,
        model_kwargs=settings.model_dump(
            exclude={"temperature", "max_tokens"}, exclude_none=True
        ),
    )


def create_embedder() -> NVIDIAEmbeddings:
    return NVIDIAEmbeddings(
        model=os.getenv("NIM_EMBED_MODEL_NAME", "nvidia/nemotron-3.5-embed-1b"),
        base_url=os.getenv("NIM_EMBED_BASE_URL") or None,
        truncate="END",
    )


def inference_status(error: Exception) -> int | None:
    for status in (
        getattr(error, "status", None),
        getattr(error, "status_code", None),
        getattr(getattr(error, "response", None), "status_code", None),
    ):
        if isinstance(status, int):
            return status
    # The pinned adapter formats HTTP errors as "[status] title\n…".
    message = str(error)
    match = re.match(r"^\[(\d{3})\]", message)
    if match:
        return int(match[1])
    if "too many requests" in message.casefold():
        return 429
    return None


def is_timeout(error: BaseException) -> bool:
    """Whether a call timed out, across asyncio, aiohttp, and httpx transports."""
    return isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower()


async def retry_nim[T](call: Callable[[], Awaitable[T]]) -> T:
    for delay in RETRY_DELAYS:
        try:
            return await call()
        except Exception as exc:
            status = inference_status(exc)
            if status in TEMPORARY_STATUSES:
                reason = f"HTTP {status}"
            elif is_timeout(exc):
                reason = "a timeout"
            else:
                raise
            logger.warning("Retrying NIM inference after %s in %.2fs", reason, delay)
            await asyncio.sleep(delay)
    return await call()


async def hedged[T](call: Callable[[], Awaitable[T]], hedge_after: float) -> T:
    """Run ``call``; if it hasn't finished after ``hedge_after`` seconds, run a second
    copy alongside it and return whichever succeeds first.

    The first request keeps running, so work already queued at the endpoint isn't
    thrown away; the second only shortens the slow tail.
    """
    pending: set[asyncio.Future[T]] = {asyncio.ensure_future(call())}
    wait_for: float | None = hedge_after
    error: BaseException | None = None
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending, timeout=wait_for, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                pending.add(asyncio.ensure_future(call()))
                wait_for = None
            for task in done:
                if task.exception() is None:
                    return task.result()
                error = task.exception()
        assert error is not None
        raise error
    finally:
        for task in pending:
            task.cancel()


def completion(
    name: str,
    model: ChatNVIDIA,
    system_prompt: str,
    tracer: Tracer,
    hedge_after: float | None = None,
) -> Callable[[str], Awaitable[str]]:
    """A model call with retries, each attempt limited to NIM_CALL_TIMEOUT_SECONDS.

    With ``hedge_after``, a slow attempt gets a second request alongside it, for
    callers that wait only briefly.
    """

    def attempt(messages: list[SystemMessage | HumanMessage]) -> Awaitable[AIMessage]:
        call = lambda: model.ainvoke(messages)  # noqa: E731
        return asyncio.wait_for(
            hedged(call, hedge_after) if hedge_after else call(), CALL_TIMEOUT_SECONDS
        )

    async def complete(input_message: str) -> str:
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=input_message),
        ]
        # A stage span; the instrumented model call inside it is the LLM span with
        # the messages and token counts.
        with tracer.start_as_current_span(
            name,
            attributes={
                "openinference.span.kind": "CHAIN",
                "input.value": input_message,
            },
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            try:
                response = await retry_nim(lambda: attempt(messages))
                span.set_attribute("output.value", str(response.text))
                return str(response.text)
            except Exception:
                span.set_status(StatusCode.ERROR)
                raise

    return complete
