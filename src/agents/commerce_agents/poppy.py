# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Single-call model stages for the PAP demo, and dispatch to the merchant agent.

The Poppy service hosts the shopper's personal agent (routing, briefing the
retailer, notifying it, and presenting its replies) and the Apps SDK host
assistant. The merchant service hosts the retailer's reply stage and dispatches
"merchant" requests to its ReAct agent (see merchant_agent.py).
"""

import asyncio
import difflib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

type Completion = Callable[[str], Awaitable[str]]
# One merchant agent turn: the message, recent turns, and verified facts.
type MerchantAgent = Callable[
    [str, list[dict[str, Any]], dict[str, object]], Awaitable[str]
]
type MessageText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1)
]
# Per-stage budget, every retry included. It stays under the caller's wait for the
# agent service, and can be raised for slower inference endpoints.
MODEL_TIMEOUT = float(os.getenv("POPPY_STAGE_TIMEOUT_SECONDS", "20"))
logger = logging.getLogger(__name__)


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    text: Annotated[MessageText, Field(max_length=1500)]


type Role = Literal[
    "shopper_route",
    "shopper",
    "apps_assistant",
    "shopper_chat",
    "shopper_notify",
    "shopper_present",
    "merchant",
    "merchant_reply",
]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role
    message: Annotated[MessageText, Field(max_length=1500)]
    history: list[Turn] = Field(default_factory=list, max_length=20)
    facts: dict[str, object] | None = None

    @model_validator(mode="after")
    def require_facts(self) -> "Request":
        if self.facts is None and self.role in {*TEXT_STAGES, "merchant"}:
            raise ValueError(f"The {self.role} stage requires verified facts")
        return self


class RetailerChoice(BaseModel):
    """Whether the newest message is for a retailer, which one, and the user's words."""

    model_config = ConfigDict(extra="forbid")

    # Thanks and small talk ask nothing of a retailer. Poppy replies to them itself, so
    # the retailer isn't sent its last request again. Required, so the model decides.
    asks_retailer: bool
    retailer: Annotated[MessageText, Field(max_length=150)] | None = None
    mentioned_as: Annotated[MessageText, Field(max_length=150)] | None = None
    # A store the user named that Poppy can't reach; it rules out any choice.
    unreachable_store: Annotated[MessageText, Field(max_length=150)] | None = None
    # Whether the user takes the retailer's open bundle offer, passed on as data.
    offer_accepted: bool | None = None


class ShopperRequest(BaseModel):
    """Poppy's message to the chosen retailer and its note to the user."""

    model_config = ConfigDict(extra="forbid")

    message: Annotated[MessageText, Field(max_length=1500)]
    ack: Annotated[MessageText, Field(max_length=300)]


class ShopperNotice(BaseModel):
    """Poppy's follow-up to the retailer agent after a user-side event."""

    model_config = ConfigDict(extra="forbid")

    message: Annotated[MessageText, Field(max_length=600)]


class PoppyReply(BaseModel):
    """Poppy's interpretation of the retailer agent's reply for the user."""

    model_config = ConfigDict(extra="forbid")

    reply: Annotated[MessageText, Field(max_length=700)]


class MerchantReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reply: Annotated[MessageText, Field(max_length=600)]


class AssistantTurn(BaseModel):
    """The Apps SDK host assistant's reply, and a catalog search when one is needed."""

    model_config = ConfigDict(extra="forbid")

    reply: Annotated[MessageText, Field(max_length=500)]
    search: Annotated[MessageText, Field(max_length=120)] | None = None


TEXT_STAGES: dict[str, type[BaseModel]] = {
    "shopper_route": RetailerChoice,
    "shopper": ShopperRequest,
    "apps_assistant": AssistantTurn,
    "shopper_chat": PoppyReply,
    "shopper_notify": ShopperNotice,
    "shopper_present": PoppyReply,
    "merchant_reply": MerchantReply,
}
# The merchant's reply words an outcome its code already decided. A stray key there,
# such as "approved", means the model misread the outcome, so the stage fails.
STRICT_STAGES = frozenset({"merchant_reply"})


def without_stray_keys(schema: type[BaseModel], output: str, role: str) -> BaseModel:
    """Validate a stage's JSON, dropping top-level keys the schema doesn't define.

    Anything else wrong, such as broken JSON or a missing or overlong reply, still
    fails validation.
    """
    try:
        return schema.model_validate_json(output)
    except ValidationError as error:
        if any(problem["type"] != "extra_forbidden" for problem in error.errors()):
            raise
    data = json.loads(output)
    kept = {key: value for key, value in data.items() if key in schema.model_fields}
    logger.warning("Dropped %s from the %s output", sorted(data.keys() - kept), role)
    return schema.model_validate_json(json.dumps(kept))


def confirmed_choice(choice: RetailerChoice, request: Request) -> RetailerChoice:
    """Keep a retailer choice only when it is reachable and grounded in the chat.

    The current retailer can continue a conversation. Any other choice needs the
    user's own words for it, so Poppy never picks a store the user didn't name.
    """
    facts = request.facts or {}
    reachable = facts.get("retailers")
    # The model's call on whether the message asks a retailer anything always stands.
    no_retailer = choice.model_copy(update={"retailer": None, "mentioned_as": None})
    if choice.unreachable_store:
        # The user named another store, so this is not for any retailer in reach.
        return no_retailer
    if (
        choice.retailer is None
        or not isinstance(reachable, list)
        or choice.retailer not in reachable
    ):
        return no_retailer
    if choice.retailer == facts.get("current_retailer"):
        return choice
    said = " ".join(
        [request.message]
        + [turn.text for turn in request.history if turn.role == "user"]
    ).casefold()
    words = (choice.mentioned_as or "").strip().casefold()
    if not words or words not in said or not names_retailer(words, choice.retailer):
        return no_retailer
    return choice


def names_retailer(words: str, retailer: str) -> bool:
    """Whether the user's words name the retailer, allowing short forms and typos.

    "larkfield", "Larkfield Supply Co.", and "larkfeild" name Larkfield Supply Co.;
    "tee", "medium", and a generic word from the name such as "supply" don't. Only
    the full name or its brand, the first word, counts.
    """
    name = retailer.casefold()
    candidates = [name, *re.findall(r"[\w']+", name)[:1]]
    spoken = [words, *re.findall(r"[\w']+", words)]
    return any(
        len(said) >= 3
        and len(candidate) >= 3
        and difflib.SequenceMatcher(None, said, candidate).ratio() >= 0.8
        for said in spoken
        for candidate in candidates
    )


def same_words(first: str, second: str) -> bool:
    """Whether two replies say the same words, ignoring case and punctuation."""

    def words(text: str) -> list[str]:
        return re.findall(r"[\w']+", text.casefold())

    return words(first) == words(second)


def build_stage_workflow(
    stages: Mapping[str, Completion], merchant_agent: MerchantAgent | None = None
) -> Completion:
    """Serve the PAP stages one agent service hosts, over facts its caller verified.

    The Poppy service hosts the personal agent's stages; the merchant service hosts
    the retailer's agent and its reply stage. A role the service doesn't host fails.
    """

    async def text_stage(request: Request) -> str:
        if request.role not in stages:
            raise ValueError(
                f"This agent service doesn't host the {request.role} stage"
            )
        if request.role == "shopper" and not (request.facts or {}).get("retailer"):
            # Poppy writes to a retailer only once the user has chosen one.
            raise ValueError("The shopper stage needs a chosen retailer")
        include = {"message", "history"} | ({"facts"} if request.facts else set())
        schema, stage = TEXT_STAGES[request.role], stages[request.role]

        async def ask(prompt: str) -> BaseModel:
            # Small models now and then add a field or break the JSON. The schema
            # stays strict, and one more try usually fixes it. When that try only
            # adds fields, they are dropped rather than failing the user's turn.
            try:
                return schema.model_validate_json(await stage(prompt))
            except ValidationError:
                logger.warning("Retrying %s after invalid output", request.role)
            output = await stage(prompt)
            if request.role in STRICT_STAGES:
                return schema.model_validate_json(output)
            return without_stray_keys(schema, output, request.role)

        async with asyncio.timeout(MODEL_TIMEOUT):
            return await answer(request, include, ask)

    async def answer(
        request: Request,
        include: set[str],
        ask: Callable[[str], Awaitable[BaseModel]],
    ) -> str:
        output = await ask(request.model_dump_json(include=include))
        if isinstance(output, RetailerChoice):
            output = confirmed_choice(output, request)
        previous = (request.facts or {}).get("previous_reply")
        if (
            isinstance(output, PoppyReply)
            and isinstance(previous, str)
            and same_words(output.reply, previous)
        ):
            # Small models copy their last answer; ask once more, showing the repeat.
            retry = request.model_copy(
                update={
                    "facts": {**(request.facts or {}), "rejected_reply": output.reply}
                }
            )
            output = await ask(retry.model_dump_json(include=include))
        return output.model_dump_json(exclude_none=True)

    async def run(input_message: str) -> str:
        request = Request.model_validate_json(input_message)
        if request.role == "merchant":
            if merchant_agent is None:
                raise ValueError("This agent service doesn't host the merchant agent")
            history = [turn.model_dump() for turn in request.history]
            return await merchant_agent(request.message, history, request.facts or {})
        return await text_stage(request)

    return run
