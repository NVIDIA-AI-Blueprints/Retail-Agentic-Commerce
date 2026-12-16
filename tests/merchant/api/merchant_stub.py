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

"""A scripted stand-in for the merchant agent in the agents service.

It does what the ReAct agent's tools do, against the real mock backoffice: it looks
up the shopper's orders and asks the returns service for quotes, then returns the
reply and tool findings the agents service would.
"""

import json
import re
from collections.abc import Sequence
from typing import Any

from src.merchant.main import app
from src.merchant.protocols.poppy.order_service import backoffice

GENERATED_REPLY = "The Classic Tee is one of the available options."
_SIZES = {"small": "S", "medium": "M", "large": "L"}


def agent_turn(reply: str, intent: str, situation: str, **found: object) -> str:
    """The JSON the agents service returns for one merchant agent turn."""
    return json.dumps(
        {"reply": reply, "intent": intent, "situation": situation, **found}
    )


def _order_request(message: str, history: Sequence[Any]) -> re.Match[str] | None:
    pattern = re.compile(r"\b(return|exchange)\b.*?(?:\bfor\s+(\w+))?$", re.I)
    if match := pattern.search(message):
        return match
    if message.startswith(("Update: signed_in", "The user has signed in")):
        # After sign-in, the agent continues the request it found in the history.
        for item in reversed(history):
            if item.role == "user" and (match := pattern.search(item.text)):
                return match
    return None


async def quote(
    customer_id: str, item: str, action: str, size: str | None = None
) -> dict[str, Any]:
    """Ask the mock returns service for a quote, as the check tools do."""
    async with backoffice(app) as client:
        orders = await client.get(f"/oms/customers/{customer_id}/orders")
        order = orders.json()["orders"][0]
        line = next(line for line in order["lines"] if line["name"] == item)
        response = await client.post(
            "/returns/quotes",
            json={
                "customer_id": customer_id,
                "order_id": order["order_id"],
                "line_id": line["line_id"],
                "action": action,
                "replacement_size": size,
            },
        )
    return response.json()


async def merchant_agent(
    message: str, history: Sequence[Any], facts: dict[str, Any]
) -> str:
    if chosen := facts.get("chosen_product"):
        member = str(facts["access"]["member"]).lower()
        async with backoffice(app) as client:
            found = await client.get(f"/pricing/bundles/{chosen}?member={member}")
        if pairing := found.json()["pairing"]:
            return agent_turn(
                f"Pair it with the {pairing['name']}.",
                "purchase",
                "bundle_offered",
                bundle=pairing["product_id"],
                steps=[{"tool": "offer_bundle", "outcome": pairing["name"]}],
            )
        return agent_turn("Your choice is ready to buy.", "purchase", "answered")
    request = _order_request(message, history)
    if request is None:
        if re.search(r"\b(tee|shirt|tees)\b", message, re.I):
            return agent_turn(
                GENERATED_REPLY,
                "search",
                "products_found",
                products=["prod_1"],
                sign_in=None if facts["access"]["member"] else "member",
                steps=[{"tool": "search_products", "outcome": "1 found"}],
            )
        return agent_turn("How can I help?", "question", "answered")

    action = request.group(1).lower()
    tool = "check_exchange" if action == "exchange" else "check_refund"
    if not facts["customer_id"]:
        return agent_turn(
            "Sign in so I can help with your order.",
            action,
            "sign_in_required",
            sign_in="orders",
            steps=[{"tool": tool, "outcome": "sign-in required"}],
        )
    item = "V-Neck Tee" if "v-neck" in request.group(0).lower() else "Classic Tee"
    size = request.group(2) and _SIZES.get(request.group(2).lower(), request.group(2))
    found = await quote(facts["customer_id"], item, action, size)
    if not found["eligible"]:
        return agent_turn(
            f"Not eligible: {found['reason']}",
            action,
            "not_eligible",
            steps=[{"tool": tool, "outcome": found["reason"]}],
        )
    return agent_turn(
        "Please review the proposal below.",
        action,
        "proposal_ready",
        proposal=found["quote_id"],
        steps=[{"tool": tool, "outcome": "eligible, proposal attached"}],
    )
