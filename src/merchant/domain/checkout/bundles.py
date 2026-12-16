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

"""Bundle offers: a product bought with the item it pairs with takes money off that item.

Pricing quotes these terms to the merchant agent, and checkout applies them, so the
price the agent offers is the price the shopper pays.
"""

from collections.abc import Iterable

from src.merchant.db.models import Product

# Merchandising rule: the item each tee pairs with.
PAIRINGS = {
    "prod_1": "prod_5",
    "prod_2": "prod_6",
    "prod_3": "prod_7",
    "prod_4": "prod_6",
}
BUNDLE_DISCOUNT_PERCENT = 30
# Every member's demo balance, worth one cent a point. Purchases don't change it.
LOYALTY_POINTS = 1000


def paired_items(product_ids: Iterable[str]) -> set[str]:
    """The items in a basket that pair with another item in it."""
    basket = set(product_ids)
    return {
        pair for item, pair in PAIRINGS.items() if item in basket and pair in basket
    }


def bundle_discount(pair: Product, member: bool) -> int:
    """Cents off the paired item, never below its margin floor."""
    discount = pair.base_price * BUNDLE_DISCOUNT_PERCENT // 100
    if member:
        discount += LOYALTY_POINTS
    floor = int(pair.base_price * pair.min_margin)
    return min(discount, pair.base_price - floor)


def bundle_terms(pair: Product, member: bool) -> dict[str, int]:
    """What the shopper pays for the paired item, and why."""
    return {
        "bundle_price": pair.base_price - bundle_discount(pair, member),
        "discount_percent": BUNDLE_DISCOUNT_PERCENT,
        "loyalty_points": LOYALTY_POINTS if member else 0,
    }
