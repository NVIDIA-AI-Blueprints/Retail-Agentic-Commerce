# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import json
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from commerce_agents.poppy import TEXT_STAGES, Completion, build_stage_workflow


def workflow(
    *, merchant_agent: AsyncMock | None = None, **stages: Completion
) -> Completion:
    """Build the workflow with mocks for every stage a test does not exercise."""
    models: dict[str, Completion] = {name: AsyncMock() for name in TEXT_STAGES}
    models.update(stages)
    return build_stage_workflow(models, merchant_agent or AsyncMock())


@pytest.mark.asyncio
async def test_shopper_briefs_retailer_and_acknowledges_user() -> None:
    shopper = AsyncMock(
        return_value=json.dumps(
            {
                "message": "The user would like a cheaper cotton tee.",
                "ack": "I'll ask Larkfield Supply Co. for something cheaper.",
            }
        )
    )
    run = workflow(shopper=shopper)
    history = [{"role": "user", "text": "I'm looking for a cotton tee at Larkfield."}]
    facts = {"retailer": "Larkfield Supply Co."}

    result = await run(
        json.dumps(
            {
                "role": "shopper",
                "message": "Something cheaper?",
                "history": history,
                "facts": facts,
            }
        )
    )

    assert json.loads(result) == {
        "message": "The user would like a cheaper cotton tee.",
        "ack": "I'll ask Larkfield Supply Co. for something cheaper.",
    }
    assert shopper.await_args is not None
    assert json.loads(shopper.await_args.args[0]) == {
        "message": "Something cheaper?",
        "history": history,
        "facts": facts,
    }


@pytest.mark.asyncio
async def test_shopper_writes_to_a_retailer_only_once_one_is_chosen() -> None:
    shopper = AsyncMock(return_value='{"message":"Return a jacket.","ack":"OK."}')
    run = workflow(shopper=shopper)

    with pytest.raises(ValueError, match="needs a chosen retailer"):
        await run(
            json.dumps(
                {
                    "role": "shopper",
                    "message": "Return my jacket",
                    "facts": {"retailer": None},
                }
            )
        )
    shopper.assert_not_awaited()


@pytest.mark.asyncio
async def test_chat_asks_again_when_the_reply_repeats_the_last_one() -> None:
    last = "I can help at Larkfield Supply Co. What do you need?"
    chat = AsyncMock(
        side_effect=[
            json.dumps(
                {"reply": "I can help at Larkfield Supply Co.! What do you need?"}
            ),
            json.dumps({"reply": "Try: find a black tee at Larkfield Supply Co."}),
        ]
    )
    run = workflow(shopper_chat=chat)

    result = await run(
        json.dumps(
            {
                "role": "shopper_chat",
                "message": "how can you help",
                "facts": {
                    "retailers": ["Larkfield Supply Co."],
                    "previous_reply": last,
                },
            }
        )
    )

    assert json.loads(result) == {
        "reply": "Try: find a black tee at Larkfield Supply Co."
    }
    assert chat.await_count == 2
    retry = json.loads(chat.await_args_list[1].args[0])
    assert retry["facts"]["rejected_reply"] == (
        "I can help at Larkfield Supply Co.! What do you need?"
    )


ROUTE_CASES = [
    # The user named the store, in a short form.
    (
        "Return my Larkfield tee",
        [],
        None,
        "Larkfield Supply Co.",
        "larkfield",
        "Larkfield Supply Co.",
    ),
    # The user answered Poppy's question about which store.
    (
        "larkfield",
        [{"role": "user", "text": "Exchange my V-Neck Tee"}],
        None,
        "Larkfield Supply Co.",
        "larkfield",
        "Larkfield Supply Co.",
    ),
    # A follow-up in a conversation that is already with the retailer.
    (
        "Medium, please",
        [],
        "Larkfield Supply Co.",
        "Larkfield Supply Co.",
        None,
        "Larkfield Supply Co.",
    ),
    # The model picked the only listed store though the user never named one.
    ("Exchange my V-Neck Tee for medium", [], None, "Larkfield Supply Co.", None, None),
    (
        "Exchange my V-Neck Tee for medium",
        [],
        None,
        "Larkfield Supply Co.",
        "Larkfield",
        None,
    ),
    # A misspelled store name still counts.
    (
        "Return my Larkfeild tee",
        [],
        None,
        "Larkfield Supply Co.",
        "Larkfeild",
        "Larkfield Supply Co.",
    ),
    # Words from the request that don't name the store don't count.
    (
        "Exchange my V-Neck Tee for medium",
        [],
        None,
        "Larkfield Supply Co.",
        "Tee",
        None,
    ),
    (
        "Exchange my V-Neck Tee for medium",
        [],
        None,
        "Larkfield Supply Co.",
        "medium",
        None,
    ),
    ("Need more supply", [], None, "Larkfield Supply Co.", "supply", None),
    # Words that appear only in Poppy's own turns don't count.
    (
        "Yes",
        [{"role": "assistant", "text": "I can reach Larkfield Supply Co."}],
        None,
        "Larkfield Supply Co.",
        "Larkfield",
        None,
    ),
    # A store Poppy can't reach.
    ("Return my Fernhill jacket", [], None, "Fernhill Outfitters", "Fernhill", None),
]


@pytest.mark.asyncio
async def test_route_drops_the_current_retailer_when_the_user_names_another_store() -> (
    None
):
    route = AsyncMock(
        return_value=json.dumps(
            {
                "asks_retailer": True,
                "retailer": "Larkfield Supply Co.",
                "mentioned_as": None,
                "unreachable_store": "Fernhill",
            }
        )
    )
    run = workflow(shopper_route=route)

    result = await run(
        json.dumps(
            {
                "role": "shopper_route",
                "message": "Also, can you return my Fernhill jacket?",
                "facts": {
                    "retailers": ["Larkfield Supply Co."],
                    "current_retailer": "Larkfield Supply Co.",
                },
            }
        )
    )

    assert json.loads(result) == {
        "asks_retailer": True,
        "unreachable_store": "Fernhill",
    }


@pytest.mark.parametrize(
    ("message", "history", "current", "retailer", "mentioned_as", "expected"),
    ROUTE_CASES,
)
@pytest.mark.asyncio
async def test_route_keeps_only_retailers_the_user_named(
    message: str,
    history: list[dict[str, str]],
    current: str | None,
    retailer: str,
    mentioned_as: str | None,
    expected: str | None,
) -> None:
    route = AsyncMock(
        return_value=json.dumps(
            {"asks_retailer": True, "retailer": retailer, "mentioned_as": mentioned_as}
        )
    )
    run = workflow(shopper_route=route)
    facts: dict[str, object] = {"retailers": ["Larkfield Supply Co."]}
    if current:
        facts["current_retailer"] = current

    result = await run(
        json.dumps(
            {
                "role": "shopper_route",
                "message": message,
                "history": history,
                "facts": facts,
            }
        )
    )

    assert json.loads(result).get("retailer") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "valid"), [(True, True), (False, True), ("the jeans", False)]
)
async def test_route_answers_an_open_offer_only_with_yes_or_no(
    answer: object, valid: bool
) -> None:
    choice = {
        "asks_retailer": True,
        "retailer": "Larkfield Supply Co.",
        "offer_accepted": answer,
    }
    route = AsyncMock(return_value=json.dumps(choice))
    run = workflow(shopper_route=route)
    request = json.dumps(
        {
            "role": "shopper_route",
            "message": "Just the tee, please",
            "history": [],
            "facts": {
                "retailers": ["Larkfield Supply Co."],
                "current_retailer": "Larkfield Supply Co.",
                "open_offer": "Khaki Chinos for $21.50 instead of $45.00",
            },
        }
    )

    if valid:
        assert json.loads(await run(request))["offer_accepted"] is answer
    else:
        with pytest.raises(ValidationError, match="offer_accepted"):
            await run(request)


@pytest.mark.asyncio
async def test_route_keeps_the_call_that_thanks_ask_nothing_of_the_retailer() -> None:
    # During a conversation with the retailer, a thank-you keeps the retailer but asks
    # it nothing, so the merchant demo has Poppy reply instead of re-sending a request.
    route = AsyncMock(
        return_value=json.dumps(
            {"asks_retailer": False, "retailer": "Larkfield Supply Co."}
        )
    )
    run = workflow(shopper_route=route)

    result = await run(
        json.dumps(
            {
                "role": "shopper_route",
                "message": "Thank you",
                "history": [
                    {"role": "user", "text": "Exchange my Larkfield V-Neck Tee"},
                    {"role": "assistant", "text": "Your exchange is recorded."},
                ],
                "facts": {
                    "retailers": ["Larkfield Supply Co."],
                    "current_retailer": "Larkfield Supply Co.",
                },
            }
        )
    )

    assert json.loads(result) == {
        "asks_retailer": False,
        "retailer": "Larkfield Supply Co.",
    }


@pytest.mark.asyncio
async def test_route_must_decide_whether_the_message_asks_the_retailer() -> None:
    route = AsyncMock(return_value='{"retailer":"Larkfield Supply Co."}')
    run = workflow(shopper_route=route)

    with pytest.raises(ValidationError, match="asks_retailer"):
        await run(
            json.dumps(
                {
                    "role": "shopper_route",
                    "message": "Thank you",
                    "facts": {"retailers": ["Larkfield Supply Co."]},
                }
            )
        )
    assert route.await_count == 2


@pytest.mark.asyncio
async def test_shopper_must_acknowledge_the_user() -> None:
    run = workflow(shopper=AsyncMock(return_value='{"message":"Hi Larkfield."}'))

    with pytest.raises(ValidationError, match="ack"):
        await run(
            json.dumps(
                {
                    "role": "shopper",
                    "message": "Hi",
                    "facts": {"retailer": "Larkfield Supply Co."},
                }
            )
        )


@pytest.mark.parametrize("role", sorted(TEXT_STAGES))
@pytest.mark.asyncio
async def test_text_stages_require_verified_facts(role: str) -> None:
    run = workflow()

    with pytest.raises(ValidationError, match="requires verified facts"):
        await run(json.dumps({"role": role, "message": "Hello"}))


@pytest.mark.asyncio
async def test_poppy_interprets_retailer_reply_for_the_user() -> None:
    present = AsyncMock(
        return_value=json.dumps(
            {"reply": "Larkfield needs you to sign in so they can find your order."}
        )
    )
    run = workflow(shopper_present=present)
    facts = {
        "retailer": "Larkfield Supply Co.",
        "retailer_message": "Please sign in so I can find the order.",
        "sign_in": {"purpose": "Find your demo order"},
        "products": [],
    }

    result = await run(
        json.dumps(
            {
                "role": "shopper_present",
                "message": "Exchange my V-Neck Tee for medium",
                "facts": facts,
            }
        )
    )

    assert json.loads(result) == {
        "reply": "Larkfield needs you to sign in so they can find your order."
    }
    assert present.await_args is not None
    assert json.loads(present.await_args.args[0])["facts"] == facts


@pytest.mark.asyncio
async def test_merchant_composes_reply_from_verified_facts() -> None:
    reply_model = AsyncMock(return_value='{"reply":"Your exchange is recorded."}')
    shopper, merchant = AsyncMock(), AsyncMock()
    run = workflow(shopper=shopper, merchant_reply=reply_model, merchant_agent=merchant)
    prompt = {
        "message": "The user approved the exchange.",
        "history": [],
        "facts": {
            "situation": "change_recorded",
            "details": {"order_change": {"item_name": "V-Neck Tee"}},
        },
    }

    actual = await run(json.dumps({"role": "merchant_reply", **prompt}))

    assert json.loads(actual) == {"reply": "Your exchange is recorded."}
    assert reply_model.await_args is not None
    assert json.loads(reply_model.await_args.args[0]) == prompt
    shopper.assert_not_awaited()
    merchant.assert_not_awaited()


@pytest.mark.asyncio
async def test_merchant_reply_rejects_extraneous_approval() -> None:
    reply_model = AsyncMock(return_value='{"reply":"Done.","approved":true}')
    run = workflow(
        merchant_reply=reply_model,
    )

    with pytest.raises(ValidationError, match="approved"):
        await run(
            '{"role":"merchant_reply","message":"Return the tee",'
            '"facts":{"intent":"return"}}'
        )


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        # Small talk: a reply and no catalog search.
        (
            {
                "reply": "Hi! I can find apparel at Larkfield Supply Co.",
                "search": None,
            },
            None,
        ),
        # A shopping request: a reply and a search query for the merchant tool.
        (
            {
                "reply": "Here's what Larkfield Supply Co. has.",
                "search": "rain jackets",
            },
            "rain jackets",
        ),
    ],
)
@pytest.mark.asyncio
async def test_apps_assistant_searches_only_for_shopping_requests(
    output: dict[str, object], expected: str | None
) -> None:
    assistant = AsyncMock(return_value=json.dumps(output))
    run = workflow(apps_assistant=assistant)

    result = json.loads(
        await run(
            json.dumps(
                {
                    "role": "apps_assistant",
                    "message": "hi",
                    "facts": {"store": "Larkfield Supply Co."},
                }
            )
        )
    )

    assert result.get("search") == expected
    assert result["reply"] == output["reply"]


@pytest.mark.asyncio
async def test_apps_assistant_must_reply() -> None:
    run = workflow(apps_assistant=AsyncMock(return_value='{"search": "jackets"}'))

    with pytest.raises(ValidationError, match="reply"):
        await run(
            json.dumps(
                {
                    "role": "apps_assistant",
                    "message": "jackets",
                    "facts": {"store": "Larkfield Supply Co."},
                }
            )
        )


@pytest.mark.asyncio
async def test_merchant_role_runs_the_merchant_agent_with_verified_facts() -> None:
    agent = AsyncMock(return_value='{"reply":"Hi"}')
    run = workflow(merchant_agent=agent)
    facts = {"retailer": "Larkfield Supply Co.", "customer_id": None}
    history = [{"role": "user", "text": "Hello"}]

    result = await run(
        json.dumps(
            {
                "role": "merchant",
                "message": "Any tees?",
                "history": history,
                "facts": facts,
            }
        )
    )

    assert result == '{"reply":"Hi"}'
    agent.assert_awaited_once_with("Any tees?", history, facts)
    with pytest.raises(ValidationError, match="verified facts"):
        await run('{"role":"merchant","message":"Any tees?"}')


@pytest.mark.asyncio
async def test_each_service_serves_only_the_stages_it_hosts() -> None:
    poppy = build_stage_workflow({"shopper_chat": AsyncMock(return_value="{}")})
    merchant = build_stage_workflow(
        {"merchant_reply": AsyncMock(return_value='{"reply":"Done."}')},
        AsyncMock(return_value='{"reply":"Hi"}'),
    )
    facts = {"retailers": ["Larkfield Supply Co."]}

    with pytest.raises(ValueError, match="merchant agent"):
        await poppy(json.dumps({"role": "merchant", "message": "Hi", "facts": facts}))
    with pytest.raises(ValueError, match="shopper_chat"):
        await merchant(
            json.dumps({"role": "shopper_chat", "message": "Hi", "facts": facts})
        )
    reply = await merchant(
        json.dumps({"role": "merchant_reply", "message": "Hi", "facts": facts})
    )
    assert json.loads(reply) == {"reply": "Done."}


@pytest.mark.asyncio
async def test_a_stage_retries_once_when_the_model_adds_a_field() -> None:
    present = AsyncMock(
        side_effect=[
            '{"reply":"Larkfield can exchange it.","is_task_complete":false}',
            '{"reply":"Larkfield can exchange it."}',
        ]
    )
    run = workflow(shopper_present=present)
    request = {
        "role": "shopper_present",
        "message": "Exchange my tee",
        "facts": {"retailer": "Larkfield Supply Co."},
    }

    assert json.loads(await run(json.dumps(request))) == {
        "reply": "Larkfield can exchange it."
    }
    assert present.await_count == 2


@pytest.mark.asyncio
async def test_a_retry_that_still_adds_fields_keeps_the_reply_without_them() -> None:
    present = AsyncMock(
        side_effect=[
            '{"reply":"Larkfield has three tees.","":""}',
            '{"reply":"Larkfield has three tees.","is_task_complete":true}',
        ]
    )
    run = workflow(shopper_present=present)
    request = {
        "role": "shopper_present",
        "message": "Find a tee",
        "facts": {"retailer": "Larkfield Supply Co."},
    }

    assert json.loads(await run(json.dumps(request))) == {
        "reply": "Larkfield has three tees."
    }
    assert present.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output",
    [
        '{"is_task_complete":true}',
        '{"reply":"' + "x" * 701 + '","is_user":false}',
        '{"reply":"Larkfield has three tees."',
    ],
    ids=["missing-reply", "overlong-reply", "broken-json"],
)
async def test_a_retry_with_more_wrong_than_added_fields_still_fails(
    output: str,
) -> None:
    run = workflow(shopper_present=AsyncMock(return_value=output))
    request = {
        "role": "shopper_present",
        "message": "Find a tee",
        "facts": {"retailer": "Larkfield Supply Co."},
    }

    with pytest.raises(ValidationError):
        await run(json.dumps(request))
