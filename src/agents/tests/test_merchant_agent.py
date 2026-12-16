# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The merchant ReAct agent: tools bound to the shopper, findings from tools only."""

import json
from collections.abc import AsyncIterator, Sequence
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from pydantic import Field

from commerce_agents.backoffice import Backoffice
from commerce_agents.merchant_agent import (
    build_merchant_agent,
    find_line,
    find_products,
)

CUSTOMER = "cust-7f3a"
ORDER = {
    "order_id": "L1001-7F3A",
    "delivered_at": "2026-11-20T10:00:00+00:00",
    "lines": [
        {"line_id": "L1", "name": "Classic Tee", "size": "S", "paid_cents": 2500},
        {"line_id": "L2", "name": "V-Neck Tee", "size": "S", "paid_cents": 2800},
    ],
}
QUOTE = {
    "quote_id": "q_exchange",
    "eligible": True,
    "customer_id": CUSTOMER,
    "terms": {
        "action": "exchange",
        "order_id": ORDER["order_id"],
        "item_id": "L2",
        "item_name": "V-Neck Tee",
        "original_size": "S",
        "replacement_size": "M",
        "price_difference": {"amount": 0, "currency": "USD"},
        "condition": "Send the original back first.",
    },
}
PRICES = [
    {
        "product_id": "prod_1",
        "name": "Classic Tee",
        "list_price": 2500,
        "member_price": 2250,
        "in_stock": True,
    },
    {
        "product_id": "prod_4",
        "name": "Premium Tee",
        "list_price": 4500,
        "member_price": 4050,
        "in_stock": True,
    },
    {
        "product_id": "prod_14",
        "name": "Baseball Cap",
        "list_price": 1500,
        "member_price": 1350,
        "in_stock": True,
    },
]


class ScriptedModel(BaseChatModel):
    """A tool-calling model that plays back one scripted turn per call."""

    turns: list[list[AIMessageChunk]]
    requests: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> BaseChatModel:
        return self

    def _generate(self, messages: list[BaseMessage], **kwargs: Any) -> ChatResult:
        raise AssertionError("The agent streams model turns")

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        self.requests.append(messages)
        for chunk in self.turns.pop(0):
            yield ChatGenerationChunk(message=chunk)


def call(name: str, call_id: str = "1", **args: object) -> list[AIMessageChunk]:
    chunk = {"name": name, "args": json.dumps(args), "id": call_id, "index": 0}
    return [AIMessageChunk(content="", tool_call_chunks=[chunk])]


def answer(text: str) -> list[AIMessageChunk]:
    return [AIMessageChunk(content=text)]


class FakeSystems:
    """The backoffice HTTP API, recording every request the agent's tools make."""

    def __init__(
        self, quote: dict[str, Any] = QUOTE, failing: str | None = None
    ) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.quote = quote
        self.failing = failing

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        path = request.url.path.removeprefix("/backoffice")
        if self.failing and path.startswith(self.failing):
            return httpx.Response(500)
        if path == f"/oms/customers/{CUSTOMER}/orders":
            return httpx.Response(200, json={"orders": [ORDER]})
        if path == "/returns/quotes":
            return httpx.Response(200, json=self.quote)
        if path == "/support/cases":
            return httpx.Response(201, json={"case_id": "case_1", "status": "open"})
        if path == "/returns/policy":
            faq = {"refund_timing": "Refunds arrive within 5 business days."}
            return httpx.Response(200, json={"return_window_days": 30, "faq": faq})
        if path == "/pricing":
            wanted = request.url.params.get_list("product_id")
            return httpx.Response(
                200, json={"prices": [p for p in PRICES if p["product_id"] in wanted]}
            )
        if path.startswith("/pricing/bundles/"):
            member = request.url.params["member"] == "true"
            pairing = {
                "product_id": "prod_5",
                "name": "Classic Denim Jeans",
                "list_price": 5900,
                "bundle_price": 3130 if member else 4130,
                "discount_percent": 30,
                "loyalty_points": 1000 if member else 0,
            }
            found = pairing if path.endswith("/prod_1") else None
            return httpx.Response(200, json={"pairing": found})
        return httpx.Response(404)


async def run_turn(
    turns: list[list[AIMessageChunk]],
    *,
    customer: str | None = CUSTOMER,
    member: bool = False,
    retrieve: AsyncMock | None = None,
    max_iterations: int = 5,
    systems: FakeSystems | None = None,
    message: str = "Exchange my vneck tee for medium",
    chosen: str | None = None,
) -> tuple[dict[str, Any], FakeSystems, ScriptedModel]:
    systems = systems or FakeSystems()
    model = ScriptedModel(turns=turns)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(systems.handle),
        base_url="http://backoffice.test/backoffice",
    ) as client:
        agent = build_merchant_agent(
            model,
            "You are the merchant agent.",
            Backoffice(client),
            retrieve or AsyncMock(return_value=[]),
            AsyncMock(return_value=[]),
            max_iterations=max_iterations,
        )
        facts = {
            "retailer": "Larkfield Supply Co.",
            "customer_id": customer,
            "access": {"orders": customer is not None, "member": member},
            "chosen_product": chosen,
        }
        output = await agent(message, [], facts)
    return json.loads(output), systems, model


@pytest.mark.asyncio
async def test_exchange_quotes_and_proposes_for_the_signed_in_customer() -> None:
    turn, systems, model = await run_turn(
        [
            call("find_orders"),
            call("check_exchange", item="vneck tee", new_size="m"),
            answer("You can swap it for a medium. Please approve the proposal."),
        ]
    )

    assert turn["proposal"] == "q_exchange"
    assert turn["intent"] == "exchange"
    assert turn["situation"] == "proposal_ready"
    assert turn["reply"].startswith("You can swap it")
    assert [step["tool"] for step in turn["steps"]] == ["find_orders", "check_exchange"]
    quote_request = next(body for _, path, body in systems.requests if body)
    # The customer comes from the verified session, never from the model.
    assert quote_request == {
        "customer_id": CUSTOMER,
        "order_id": ORDER["order_id"],
        "line_id": "L2",
        "action": "exchange",
        "replacement_size": "M",
    }
    assert CUSTOMER not in model.requests[0][-1].content


@pytest.mark.asyncio
async def test_a_reply_carries_one_proposal_and_the_model_cannot_pick_it() -> None:
    turn, systems, _ = await run_turn(
        [
            call("check_exchange", "1", item="V-Neck Tee", new_size="M"),
            call("check_refund", "2", item="Classic Tee"),
            answer("Approve the exchange first; then we can do the return."),
        ]
    )
    assert turn["proposal"] == "q_exchange"
    assert [step["outcome"] for step in turn["steps"]] == [
        "V-Neck Tee: eligible, proposal attached",
        "Classic Tee: eligible",
    ]
    assert len([path for _, path, _ in systems.requests if "quotes" in path]) == 2
    # The policy is read once per turn and sent with every check result.
    assert len([path for _, path, _ in systems.requests if "policy" in path]) == 1


@pytest.mark.asyncio
async def test_order_tools_ask_for_sign_in_without_calling_any_system() -> None:
    turn, systems, _ = await run_turn(
        [
            call("check_exchange", item="V-Neck Tee", new_size="M"),
            answer("Please sign in."),
        ],
        customer=None,
    )
    assert systems.requests == []
    assert turn["sign_in"] == "orders"
    assert turn["situation"] == "sign_in_required"


@pytest.mark.asyncio
async def test_search_applies_the_budget_and_offers_member_sign_in() -> None:
    retrieve = AsyncMock(
        return_value=[
            {"document_id": item, "metadata": {"distance": 0.2, "category": "tops"}}
            for item in ("prod_4", "prod_1")
        ]
    )
    turn, _, _ = await run_turn(
        [
            call("search_products", query="tee", category="tops", max_price=30),
            call("get_offers", "2"),
            answer("The Classic Tee fits your budget."),
        ],
        retrieve=retrieve,
    )
    assert turn["products"] == ["prod_1"]
    assert turn["max_price"] == 3000
    assert turn["sign_in"] == "member"
    assert turn["intent"] == "offers"
    assert turn["situation"] == "products_found"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("category", "products"),
    [("any", ["prod_14", "prod_1"]), ("tops", ["prod_1"])],
)
async def test_a_category_keeps_other_kinds_of_product_off_the_cards(
    category: str, products: list[str]
) -> None:
    # Semantic search ranks a cheap cap near "lightweight tee"; only the category
    # keeps it from showing as a card alongside the tee.
    retrieve = AsyncMock(
        return_value=[
            {"document_id": item, "metadata": {"distance": 1.5, "category": kind}}
            for item, kind in (("prod_14", "accessories"), ("prod_1", "tops"))
        ]
    )
    turn, _, _ = await run_turn(
        [
            call(
                "search_products",
                query="lightweight tee",
                category=category,
                max_price=35,
            ),
            answer("Here is a tee under $35."),
        ],
        retrieve=retrieve,
    )
    assert set(turn["products"]) == set(products)


@pytest.mark.asyncio
async def test_the_tool_loop_is_bounded() -> None:
    with pytest.raises(RuntimeError, match="step limit"):
        await run_turn(
            [call("find_orders", str(i)) for i in range(3)], max_iterations=1
        )


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ("vNext T", "V-Neck Tee"),
        ("classic t", "Classic Tee"),
        ("tee", None),
        ("jacket", None),
    ],
)
def test_find_line_allows_misspellings_but_not_guesses(
    item: str, expected: str | None
) -> None:
    match = find_line([ORDER], item, None)
    assert (match[1]["name"] if match else None) == expected


@pytest.mark.asyncio
async def test_semantic_timeout_falls_back_to_exact_catalog_text() -> None:
    rows = [
        {"id": "prod_1", "name": "Classic Tee", "text": "Relaxed cotton tee"},
        {"id": "prod_2", "name": "V-Neck Tee", "text": "Lightweight V-neck t-shirt"},
    ]
    read_products = AsyncMock(return_value=rows)
    ids, mode = await find_products(
        "lightweight tees", "tops", AsyncMock(side_effect=TimeoutError), read_products
    )
    assert (ids, mode) == (["prod_2"], "catalog_text")
    read_products.assert_awaited_once_with("tops")


@pytest.mark.asyncio
async def test_parallel_tool_calls_load_the_orders_once() -> None:
    both = AIMessageChunk(
        content="",
        tool_call_chunks=[
            {
                "name": "check_refund",
                "args": json.dumps({"item": "Classic Tee"}),
                "id": "a",
                "index": 0,
            },
            {
                "name": "check_exchange",
                "args": json.dumps({"item": "V-Neck Tee", "new_size": "M"}),
                "id": "b",
                "index": 1,
            },
        ],
    )
    turn, systems, _ = await run_turn([[both], answer("Approve the proposal.")])

    order_lookups = [path for _, path, _ in systems.requests if "/orders" in path]
    assert len(order_lookups) == 1
    assert all("eligible" in step["outcome"] for step in turn["steps"])


def tool_results(model: ScriptedModel) -> list[str]:
    """What the model was shown as tool results, in order."""
    return [
        str(message.content)
        for message in model.requests[-1]
        if isinstance(message, ToolMessage)
    ]


@pytest.mark.asyncio
async def test_a_refusal_carries_only_allowed_details_and_next_step() -> None:
    refusal = {"eligible": False, "reason": "final_sale", "customer_id": CUSTOMER}
    turn, _, model = await run_turn(
        [call("check_refund", item="Classic Tee"), answer("It's final sale.")],
        systems=FakeSystems(quote=refusal),
    )

    (result,) = map(json.loads, tool_results(model))
    assert turn["situation"] == "not_eligible"
    assert result["reason"] == "final_sale"
    assert "hand-off" in result["you_may_offer"]
    assert "customer_id" not in result


@pytest.mark.asyncio
async def test_unclear_items_and_unknown_orders_are_explained() -> None:
    _, systems, model = await run_turn(
        [
            call("check_refund", "1", item="jacket"),
            call("check_refund", "2", item="Classic Tee", order_id="Z999"),
            answer("Which item do you mean?"),
        ]
    )

    unclear, unknown = map(json.loads, tool_results(model))
    assert unclear["reason"] == "item_unclear"
    assert {"order_id": "L1001-7F3A", "name": "Classic Tee", "size": "S"} in (
        unclear["items"]
    )
    assert unknown["reason"] == "order_not_found"
    assert not [path for _, path, _ in systems.requests if "quotes" in path]


@pytest.mark.asyncio
async def test_a_failing_system_never_shows_the_model_urls_or_customer_ids() -> None:
    turn, _, model = await run_turn(
        [call("find_orders"), answer("Our order system is down right now.")],
        systems=FakeSystems(failing="/oms"),
    )

    (result,) = tool_results(model)
    assert "unavailable" in result
    assert CUSTOMER not in result and "backoffice" not in result
    assert turn["reply"] == "Our order system is down right now."


@pytest.mark.asyncio
async def test_searches_in_one_turn_add_up() -> None:
    def found(product: str) -> list[dict[str, Any]]:
        return [{"document_id": product, "metadata": {"distance": 0.2}}]

    retrieve = AsyncMock(side_effect=[found("prod_1"), found("prod_4")])
    turn, _, _ = await run_turn(
        [
            call("search_products", "1", query="tee", category="any", max_price=30),
            call("search_products", "2", query="premium tee", category="any"),
            answer("Here are two tees."),
        ],
        retrieve=retrieve,
    )

    assert turn["products"] == ["prod_1", "prod_4"]
    # The searches used different budgets, so the merchant applies none.
    assert "max_price" not in turn


@pytest.mark.asyncio
async def test_a_turn_opens_at_most_one_support_case() -> None:
    turn, systems, _ = await run_turn(
        [
            call("hand_off_to_human", "1", summary="Wants a person."),
            call("hand_off_to_human", "2", summary="Still wants a person."),
            answer("A person will follow up."),
        ],
        message="Can I talk to a person?",
    )

    assert turn["case_id"] == "case_1"
    assert turn["situation"] == "handoff_requested"
    assert [path for _, path, _ in systems.requests].count(
        "/backoffice/support/cases"
    ) == 1


@pytest.mark.asyncio
async def test_no_support_case_opens_unless_the_shopper_wants_a_person() -> None:
    turn, systems, _ = await run_turn(
        [
            call("hand_off_to_human", summary="Exchange request."),
            answer("I can check that exchange once you sign in."),
        ]
    )

    assert "case_id" not in turn
    assert not [path for _, path, _ in systems.requests if "support" in path]


@pytest.mark.asyncio
async def test_a_chosen_product_gets_its_pairing_at_the_bundle_price() -> None:
    turn, systems, model = await run_turn(
        [call("get_offers"), call("offer_bundle", "2"), answer("Pair it with jeans.")],
        member=True,
        chosen="prod_1",
        message="The user would like to buy the Classic Tee.",
    )

    assert turn["bundle"] == "prod_5"
    assert turn["intent"] == "purchase"
    assert turn["situation"] == "bundle_offered"
    offer = json.loads(tool_results(model)[-1])
    assert offer["offer"] == (
        "Classic Denim Jeans for $31.30 instead of $59.00 when bought with the "
        "chosen product (30% off, with 1,000 of your loyalty points applied)"
    )
    assert systems.requests[-1][1] == "/backoffice/pricing/bundles/prod_1"


@pytest.mark.asyncio
@pytest.mark.parametrize("chosen", [None, "prod_9"])
async def test_no_bundle_without_a_chosen_product_that_has_a_pairing(
    chosen: str | None,
) -> None:
    turn, _, model = await run_turn(
        [call("offer_bundle"), answer("Your choice is ready to buy.")],
        chosen=chosen,
    )

    assert "bundle" not in turn
    (offer,) = map(json.loads, tool_results(model))
    assert offer["offered"] is False
