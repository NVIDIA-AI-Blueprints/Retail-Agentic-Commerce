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


"""Order proposals from returns-service quotes, and the writes after approval.

The merchant agent finds an eligible quote; this module turns it into a PAP
Operations proposal and, once the shopper approves, runs the changes in the
backoffice systems in a fixed order. Swap the HTTP calls here for your OMS,
inventory, and payment APIs.
"""

import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, Field, ValidationError

from src.merchant.config import get_settings

OPERATIONS_HEADER = '"operations";v="3"'
PROPOSAL_LIFETIME = timedelta(minutes=15)
_ID_PATTERN = r"^[A-Za-z0-9_-]{1,256}$"
_EXTENSION_MEMBER = r'"([A-Za-z0-9._-]+)";[ \t]*v="([0-9]+)"'
type OrderAction = Literal["return", "exchange"]


def uses_operations(header: str | None) -> bool:
    """Recognize PAP's structured list of extension names and versions."""
    if header is None:
        return False
    declarations = [
        re.fullmatch(_EXTENSION_MEMBER, entry.strip()) for entry in header.split(",")
    ]
    if any(declaration is None for declaration in declarations):
        return False
    versions = [
        declaration[2]
        for declaration in declarations
        if declaration and declaration[1] == "operations"
    ]
    return versions == ["3"]


class Amount(BaseModel):
    amount: int
    currency: Literal["USD"] = "USD"


class OrderTerms(BaseModel):
    action: OrderAction
    order_id: str
    item_id: str
    item_name: str
    original_size: str
    quantity: Literal[1] = 1
    condition: str
    refund: Amount | None = None
    replacement_size: str | None = None
    replacement_sku: str | None = None
    price_difference: Amount | None = None


class OrderOperation(BaseModel):
    # The returns-service quote this proposal carries.
    operation_id: str
    revision: str
    summary: str
    terms: OrderTerms
    expires_at: datetime


class OrderApproval(BaseModel):
    operation_id: str = Field(pattern=_ID_PATTERN)
    revision: str = Field(pattern=_ID_PATTERN)
    approver: Literal["user", "agent"]
    approved_at: int | None = None
    input_type: str | None = None
    reference: str | None = Field(default=None, pattern=_ID_PATTERN)


class OrderChange(OrderTerms):
    status: Literal["return_requested", "exchange_requested"]


def backoffice(app: FastAPI) -> httpx.AsyncClient:
    """A client for the backoffice systems: this merchant's mock routes by default."""
    settings = get_settings()
    return httpx.AsyncClient(
        base_url=settings.backoffice_url or "http://merchant.internal/backoffice",
        transport=None if settings.backoffice_url else httpx.ASGITransport(app=app),
        headers={"X-Backoffice-Key": settings.backoffice_api_key},
        timeout=10,
        trust_env=False,
    )


def _dollars(amount: Amount) -> str:
    return f"${amount.amount / 100:.2f}"


def describe(terms: OrderTerms) -> str:
    """The proposal summary, written from the quoted terms rather than by a model."""
    item = f"{terms.item_name} (size {terms.original_size}) from order {terms.order_id}"
    if terms.action == "exchange":
        difference = terms.price_difference or Amount(amount=0)
        cost = "no price difference" if not difference.amount else _dollars(difference)
        change = f"Exchange the {item} for size {terms.replacement_size}, {cost}."
    else:
        assert terms.refund is not None, "A return quote always carries a refund"
        change = f"Return the {item} for a {_dollars(terms.refund)} refund."
    return f"{change} {terms.condition}"


def _proposal(quote: dict[str, Any], customer_id: str) -> OrderOperation | None:
    if not quote.get("eligible") or quote.get("customer_id") != customer_id:
        return None
    try:
        terms = OrderTerms.model_validate(quote["terms"])
        expires_at = datetime.fromisoformat(quote["expires_at"])
    except (KeyError, ValueError, ValidationError):
        return None
    if expires_at <= datetime.now(UTC):
        return None
    return OrderOperation(
        operation_id=quote["quote_id"],
        revision=secrets.token_urlsafe(18),
        summary=describe(terms),
        terms=terms,
        expires_at=min(expires_at, datetime.now(UTC) + PROPOSAL_LIFETIME),
    )


async def offer(
    client: httpx.AsyncClient, quote_id: str, customer_id: str
) -> OrderOperation | None:
    """Build the proposal from the returns service's own record of the quote."""
    response = await client.get(f"/returns/quotes/{quote_id}")
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return _proposal(response.json(), customer_id)


async def requote(
    client: httpx.AsyncClient, customer_id: str, terms: OrderTerms
) -> tuple[OrderOperation | None, str]:
    """Quote the same change again, for a proposal that expired or changed."""
    response = await client.post(
        "/returns/quotes",
        json={
            "customer_id": customer_id,
            "order_id": terms.order_id,
            "line_id": terms.item_id,
            "action": terms.action,
            "replacement_size": terms.replacement_size,
        },
    )
    response.raise_for_status()
    quote = response.json()
    return _proposal(quote, customer_id), str(quote.get("reason", "quote_expired"))


async def fulfill(
    client: httpx.AsyncClient, operation: OrderOperation
) -> OrderChange | None:
    """Run an approved change. Each write carries an idempotency key, so retrying an
    approval replays the same calls and nothing happens twice.

    Returns None when a system refuses the change, such as the replacement selling
    out or the order line already having a return or exchange. This demo doesn't
    compensate: a refusal after the reservation leaves the replacement held.
    """
    terms = operation.terms
    key = f"{operation.operation_id}.{operation.revision}"
    adjustment = {
        "action": terms.action,
        "line_id": terms.item_id,
        "quote_id": operation.operation_id,
        "replacement_sku": terms.replacement_sku,
    }
    try:
        if terms.action == "exchange":
            steps = [
                (
                    "/inventory/reservations",
                    {"sku": terms.replacement_sku, "reference": terms.order_id},
                ),
                (f"/oms/orders/{terms.order_id}/adjustments", adjustment),
            ]
        else:
            assert terms.refund is not None
            steps = [
                (f"/oms/orders/{terms.order_id}/adjustments", adjustment),
                (
                    "/payments/refunds",
                    {
                        "order_id": terms.order_id,
                        "amount": terms.refund.amount,
                        "reference": operation.operation_id,
                    },
                ),
            ]
        for step, (path, body) in enumerate(steps):
            response = await client.post(
                path, json=body, headers={"Idempotency-Key": f"{key}.{step}"}
            )
            response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in {404, 409}:
            return None
        raise
    status = "exchange_requested" if terms.action == "exchange" else "return_requested"
    return OrderChange(**terms.model_dump(), status=status)
