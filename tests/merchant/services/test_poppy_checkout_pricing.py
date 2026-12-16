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

"""Poppy checkouts get the promotion agent's decision, a member's quote, or a bundle."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine

from src.merchant.db.database import seed_data
from src.merchant.db.models import Product
from src.merchant.domain.checkout.models import (
    CreateCheckoutRequest,
    ItemInput,
    UpdateCheckoutRequest,
)
from src.merchant.domain.checkout.service import (
    CheckoutPrincipal,
    _price_line_item,
    create_checkout_session,
    update_checkout_session,
)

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


def jeans(min_margin: float = 0.15) -> Product:
    return Product(
        id="prod_5",
        sku="TEST-005",
        name="Classic Denim Jeans",
        base_price=5900,
        stock_count=75,
        min_margin=min_margin,
        image_url="https://example.com/jeans.png",
        lifecycle="mature",
        demand_velocity="flat",
    )


@pytest.mark.parametrize(
    ("member", "min_margin", "expected_discount"),
    [
        # A guest gets 30% off the paired item.
        (False, 0.15, 1770),
        # A member also puts 1,000 loyalty points ($10) toward it.
        (True, 0.15, 2770),
        # The discount stops at the margin floor.
        (True, 0.80, 1180),
    ],
)
@pytest.mark.asyncio
async def test_poppy_checkout_prices_a_paired_item_at_its_bundle_price(
    monkeypatch: pytest.MonkeyPatch,
    member: bool,
    min_margin: float,
    expected_discount: int,
) -> None:
    agent = AsyncMock(return_value=promotion(590, "DISCOUNT_10_PCT"))
    monkeypatch.setattr(
        "src.merchant.domain.checkout.calculations.get_promotion_for_product", agent
    )

    line_item = await _price_line_item(
        MagicMock(),
        jeans(min_margin),
        1,
        CheckoutPrincipal("shopper", member),
        bundled=True,
    )

    assert line_item["discount"] == expected_discount
    assert line_item["bundle_pricing"] is True
    assert line_item["member_pricing"] is False


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Session]:
    engine = create_engine(f"sqlite:///{tmp_path / 'checkout.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_data(session)
        yield session


def basket(*product_ids: str) -> list[ItemInput]:
    return [ItemInput(id=product_id, quantity=1) for product_id in product_ids]


@pytest.mark.asyncio
async def test_a_poppy_basket_keeps_the_bundle_price_only_while_it_holds_the_pair(
    db: Session,
) -> None:
    member = CheckoutPrincipal("shopper", member_eligible=True)
    created = await create_checkout_session(
        db,
        CreateCheckoutRequest(items=basket("prod_1", "prod_5")),
        "ucp",
        principal=member,
    )
    tee, pair = created.line_items
    assert (tee.discount, pair.discount) == (250, 2770)
    assert created.discounts is not None
    titles = [applied.coupon.name for applied in created.discounts.applied]
    assert titles == ["Member pricing", "Bundle offer"]

    updated = await update_checkout_session(
        db,
        created.id,
        UpdateCheckoutRequest(items=basket("prod_5")),
        principal=member,
    )
    (alone,) = updated.line_items
    assert alone.discount == 590


@pytest.mark.asyncio
async def test_only_poppy_checkouts_apply_the_bundle_price(db: Session) -> None:
    created = await create_checkout_session(
        db, CreateCheckoutRequest(items=basket("prod_1", "prod_5"))
    )

    assert [line.discount for line in created.line_items] == [0, 0]
