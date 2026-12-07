# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Poppy checkouts get the promotion agent's decision, and members their quote."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.merchant.db.models import Product
from src.merchant.domain.checkout.service import CheckoutPrincipal, _price_line_item

PRODUCT = Product(
    id="prod_1",
    sku="TEST-001",
    name="Classic Tee",
    base_price=2500,
    stock_count=100,
    min_margin=0.10,
    image_url="https://example.com/tee.png",
    lifecycle="mature",
    demand_velocity="flat",
)


def promotion(discount: int, action: str) -> dict[str, Any]:
    return {
        "discount": discount,
        "action": action,
        "reason_codes": ["HIGH_INVENTORY"],
        "reasoning": "Inventory is high.",
        "signals": None,
    }


@pytest.mark.parametrize(
    ("member", "agent_discount", "action", "expected_discount", "member_pricing"),
    [
        # A guest gets the agent's discount.
        (False, 375, "DISCOUNT_15_PCT", 375, False),
        # A member keeps the quoted 10% member price when it is better.
        (True, 125, "DISCOUNT_5_PCT", 250, True),
        (True, 0, "NO_PROMO", 250, True),
        # A member gets the agent's offer when it beats the member price.
        (True, 375, "DISCOUNT_15_PCT", 375, False),
    ],
)
@pytest.mark.asyncio
async def test_poppy_checkout_asks_the_promotion_agent(
    monkeypatch: pytest.MonkeyPatch,
    member: bool,
    agent_discount: int,
    action: str,
    expected_discount: int,
    member_pricing: bool,
) -> None:
    agent = AsyncMock(return_value=promotion(agent_discount, action))
    monkeypatch.setattr(
        "src.merchant.domain.checkout.calculations.get_promotion_for_product", agent
    )

    line_item = await _price_line_item(
        MagicMock(), PRODUCT, 1, CheckoutPrincipal("shopper", member)
    )

    agent.assert_awaited_once()
    assert line_item["discount"] == expected_discount
    assert line_item["member_pricing"] is member_pricing
    # The agent's decision travels with the line item for the activity panel.
    assert line_item["promotion"]["action"] == action
