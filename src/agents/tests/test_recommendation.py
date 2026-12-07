# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The recommendation pipeline fails loudly and recommends only real candidates."""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from commerce_agents import models
from commerce_agents.recommendation import RecommendationOutputError, recommend
from commerce_agents.server import workflow_error

CART = json.dumps({"cart_items": [{"product_id": "prod_1", "name": "Classic Tee"}]})


def document(product_id: str, name: str, category: str = "tops") -> dict[str, Any]:
    return {
        "page_content": f"{name} description",
        "metadata": {"id": product_id, "name": name, "category": category},
        "document_id": product_id,
    }


CATALOG = [
    document("prod_1", "Classic Tee"),
    document("prod_5", "Classic Denim Jeans", "bottoms"),
    document("prod_3", "Graphic Tee"),
]


def ranked(*items: tuple[str, str]) -> str:
    return json.dumps(
        {
            "recommendations": [
                {
                    "product_id": pid,
                    "product_name": name,
                    "rank": i,
                    "reasoning": "Fits.",
                }
                for i, (pid, name) in enumerate(items, start=1)
            ],
            "user_intent": "Casual outfit",
            "pipeline_trace": {"candidates_received": 2, "after_alignment_filter": 2},
        }
    )


def stages(rank_output: str, **overrides: AsyncMock) -> dict[str, AsyncMock]:
    stage_mocks = {
        "understand_user": AsyncMock(return_value='{"user_intent": "Casual outfit"}'),
        "score_alignment": AsyncMock(return_value='{"scored_candidates": []}'),
        "summarize_context": AsyncMock(return_value='{"filtered_candidates": []}'),
        "rank_items": AsyncMock(return_value=rank_output),
    }
    stage_mocks.update(overrides)
    return stage_mocks


@pytest.mark.asyncio
async def test_recommends_only_retrieved_non_cart_products_with_catalog_names() -> None:
    mocks = stages(
        ranked(
            ("prod_5", "Denim Jeans (misspelled)"),
            ("prod_1", "Classic Tee"),  # already in the cart
            ("prod_99", "Invented Jacket"),  # never retrieved
            ("prod_3", "Graphic Tee"),
        )
    )

    result = json.loads(
        await recommend(CART, retrieve=AsyncMock(return_value=CATALOG), **mocks)
    )

    assert [
        (r["product_id"], r["product_name"], r["rank"])
        for r in result["recommendations"]
    ] == [
        ("prod_5", "Classic Denim Jeans", 1),
        ("prod_3", "Graphic Tee", 2),
    ]
    # Cart items never reach the models as candidates.
    call = mocks["score_alignment"].await_args
    assert call is not None
    sent = json.loads(call.args[0])
    assert [c["product_id"] for c in sent["candidates"]] == ["prod_5", "prod_3"]


@pytest.mark.parametrize(
    "rank_output",
    [
        "Agent could not generate a response.",
        '{"user_intent": "no list"}',
        ranked(("prod_99", "Invented Jacket")),
    ],
)
@pytest.mark.asyncio
async def test_unusable_ranking_is_an_error_not_an_empty_list(rank_output: str) -> None:
    with pytest.raises(RecommendationOutputError):
        await recommend(
            CART, retrieve=AsyncMock(return_value=CATALOG), **stages(rank_output)
        )


@pytest.mark.parametrize(
    "failing", ["score_alignment", "summarize_context", "rank_items"]
)
@pytest.mark.asyncio
async def test_a_failed_required_stage_raises(failing: str) -> None:
    error = RuntimeError("[429] Too Many Requests")
    mocks = stages(ranked(("prod_5", "Classic Denim Jeans")))
    mocks[failing] = AsyncMock(side_effect=error)

    with pytest.raises(RuntimeError, match="429"):
        await recommend(CART, retrieve=AsyncMock(return_value=CATALOG), **mocks)


@pytest.mark.asyncio
async def test_missing_shopper_intent_still_ranks() -> None:
    mocks = stages(
        ranked(("prod_5", "Classic Denim Jeans")),
        understand_user=AsyncMock(side_effect=TimeoutError()),
    )

    result = json.loads(
        await recommend(CART, retrieve=AsyncMock(return_value=CATALOG), **mocks)
    )

    assert result["recommendations"][0]["product_id"] == "prod_5"
    call = mocks["summarize_context"].await_args
    assert call is not None
    summary_input = call.args[0]
    assert "user_understanding_agent:\nERROR: TimeoutError" in summary_input


@pytest.mark.asyncio
async def test_no_candidates_returns_an_empty_answer_without_model_calls() -> None:
    mocks = stages(ranked())

    result = json.loads(
        await recommend(CART, retrieve=AsyncMock(return_value=[CATALOG[0]]), **mocks)
    )

    assert result["recommendations"] == []
    assert result["message"]
    for mock in mocks.values():
        mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_timeouts_are_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "RETRY_DELAYS", (0, 0))
    call = AsyncMock(side_effect=[TimeoutError(), "ok"])

    assert await models.retry_nim(call) == "ok"
    assert call.await_count == 2


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (TimeoutError(), "No response received from agent (Timeout)"),
        (
            RecommendationOutputError("bad"),
            "No response received from agent (Invalid Output)",
        ),
    ],
)
def test_transient_failures_map_to_retryable_errors(
    error: Exception, message: str
) -> None:
    assert workflow_error(error)["message"] == message


@pytest.mark.asyncio
async def test_a_slow_attempt_gets_a_second_request_and_the_faster_wins() -> None:
    calls: list[int] = []

    async def call() -> str:
        calls.append(len(calls))
        if len(calls) == 1:
            await asyncio.sleep(10)  # queued at the endpoint
            return "first"
        return "second"

    assert await models.hedged(call, 0.05) == "second"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_a_fast_attempt_is_not_hedged() -> None:
    call = AsyncMock(return_value="only")

    assert await models.hedged(call, 5) == "only"
    call.assert_awaited_once()


@pytest.mark.asyncio
async def test_hedging_waits_for_the_other_request_when_one_fails() -> None:
    calls: list[int] = []

    async def call() -> str:
        calls.append(len(calls))
        if len(calls) == 1:
            await asyncio.sleep(0.1)
            return "first"
        raise RuntimeError("[503] busy")

    assert await models.hedged(call, 0.01) == "first"
