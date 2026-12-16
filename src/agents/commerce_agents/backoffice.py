# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""HTTP client for the retailer's backoffice systems, used by the merchant agent.

This is the swap point for real systems: point BACKOFFICE_URL at a gateway that
serves the same contract, or change these methods to call your OMS, returns,
pricing, and support APIs. The agent only reads, asks for quotes, and opens support
cases. It has no method that moves money or changes an order; the merchant runs
those writes after the shopper approves.
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal
from urllib.parse import quote

import httpx

type Json = dict[str, Any]


class Backoffice:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    @classmethod
    @asynccontextmanager
    async def connect(cls) -> AsyncIterator["Backoffice"]:
        async with httpx.AsyncClient(
            base_url=os.getenv("BACKOFFICE_URL") or "http://localhost:8000/backoffice",
            headers={
                "X-Backoffice-Key": os.getenv("BACKOFFICE_API_KEY")
                or "backoffice-demo-key"
            },
            timeout=8,
            trust_env=False,
        ) as client:
            yield cls(client)

    async def _send(self, method: str, path: str, **kwargs: Any) -> Json:
        response = await self._client.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json()

    async def orders(self, customer_id: str) -> list[Json]:
        path = f"/oms/customers/{quote(customer_id, safe='')}/orders"
        return (await self._send("GET", path))["orders"]

    async def quote(
        self,
        customer_id: str,
        order_id: str,
        line_id: str,
        action: Literal["return", "exchange"],
        replacement_size: str | None = None,
    ) -> Json:
        """Ask the returns service whether a line is eligible, and on what terms."""
        body = {
            "customer_id": customer_id,
            "order_id": order_id,
            "line_id": line_id,
            "action": action,
            "replacement_size": replacement_size,
        }
        return await self._send("POST", "/returns/quotes", json=body)

    async def policy(self) -> Json:
        return await self._send("GET", "/returns/policy")

    async def prices(self, product_ids: list[str]) -> list[Json]:
        if not product_ids:
            return []
        params = {"product_id": product_ids}
        return (await self._send("GET", "/pricing", params=params))["prices"]

    async def bundle(self, product_id: str, member: bool) -> Json | None:
        """The item a product pairs with, at its bundle price, or None."""
        path = f"/pricing/bundles/{quote(product_id, safe='')}"
        params = {"member": str(member).lower()}
        return (await self._send("GET", path, params=params))["pairing"]

    async def open_case(self, customer_id: str | None, summary: str) -> Json:
        body = {"customer_id": customer_id, "summary": summary}
        return await self._send("POST", "/support/cases", json=body)
