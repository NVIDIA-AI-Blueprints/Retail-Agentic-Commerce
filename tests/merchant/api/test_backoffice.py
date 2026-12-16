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

"""Mock backoffice systems: return policy, idempotent writes, and reset."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from src.merchant.config import get_settings
from src.merchant.db.database import reset_engine
from src.merchant.main import app

KEY = {"X-Backoffice-Key": "backoffice-demo-key"}


@pytest.fixture
def backoffice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'backoffice.db'}")
    get_settings.cache_clear()
    reset_engine()
    try:
        with TestClient(app, headers=KEY) as client:
            yield client
    finally:
        reset_engine()
        get_settings.cache_clear()


def _orders(client: TestClient, customer: str = "cust-1") -> list[dict[str, Any]]:
    response = client.get(f"/backoffice/oms/customers/{customer}/orders")
    assert response.status_code == 200
    return response.json()["orders"]


def _quote(
    client: TestClient,
    order: dict[str, Any],
    line_id: str,
    action: str,
    size: str | None = None,
    customer: str = "cust-1",
) -> dict[str, Any]:
    body = {
        "customer_id": customer,
        "order_id": order["order_id"],
        "line_id": line_id,
        "action": action,
        "replacement_size": size,
    }
    return client.post("/backoffice/returns/quotes", json=body).json()


@pytest.mark.parametrize("key", ["", "wrong-key"])
def _adjust(
    client: TestClient,
    order: dict[str, Any],
    line_id: str,
    quote_id: str,
    key: str,
    action: str = "return",
) -> httpx.Response:
    return client.post(
        f"/backoffice/oms/orders/{order['order_id']}/adjustments",
        json={"action": action, "line_id": line_id, "quote_id": quote_id},
        headers={"Idempotency-Key": key},
    )


class _SameDigest:
    def hexdigest(self) -> str:
        return "0" * 64


@pytest.mark.parametrize("key", ["", "wrong-key"])
def test_requires_the_backoffice_key(backoffice: TestClient, key: str) -> None:
    response = backoffice.get(
        "/backoffice/returns/policy", headers={"X-Backoffice-Key": key}
    )
    assert response.status_code == 401


def test_an_unconfigured_key_rejects_every_request(
    backoffice: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BACKOFFICE_API_KEY", "")
    get_settings.cache_clear()
    response = backoffice.get(
        "/backoffice/returns/policy", headers={"X-Backoffice-Key": ""}
    )
    assert response.status_code == 401


def test_each_customer_gets_their_own_copy_of_the_fixture_orders(
    backoffice: TestClient,
) -> None:
    first, second = _orders(backoffice), _orders(backoffice, "cust-2")
    assert [o["order_id"].split("-")[0] for o in first] == ["L1001", "L0937"]
    assert {o["order_id"] for o in first}.isdisjoint(o["order_id"] for o in second)
    assert _orders(backoffice) == first


def test_customers_with_the_same_order_ids_stay_separate(
    backoffice: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Force identical order IDs for two customers; their records must not collide.
    monkeypatch.setattr("hashlib.sha256", lambda _data: _SameDigest())
    first, second = _orders(backoffice, "cust-a"), _orders(backoffice, "cust-b")
    assert [o["order_id"] for o in first] == [o["order_id"] for o in second]

    quote = _quote(backoffice, first[0], "L1", "return", customer="cust-a")
    _adjust(backoffice, first[0], "L1", quote["quote_id"], "approval-a")
    assert _quote(backoffice, second[0], "L1", "return", customer="cust-b")["eligible"]


@pytest.mark.parametrize(
    ("order_index", "line_id", "action", "size", "reason"),
    [
        (0, "L3", "return", None, "final_sale"),
        (1, "L1", "return", None, "outside_return_window"),
        (0, "L2", "exchange", "XL", "replacement_out_of_stock"),
        (0, "L2", "exchange", "S", "same_size"),
        (0, "L2", "exchange", "XXL", "size_not_offered"),
        (0, "L9", "return", None, "item_not_in_order"),
    ],
)
def test_return_policy_refusals(
    backoffice: TestClient,
    order_index: int,
    line_id: str,
    action: str,
    size: str | None,
    reason: str,
) -> None:
    order = _orders(backoffice)[order_index]
    quote = _quote(backoffice, order, line_id, action, size)
    assert quote["eligible"] is False
    assert quote["reason"] == reason


def test_quotes_are_only_for_the_customers_own_orders(backoffice: TestClient) -> None:
    order = _orders(backoffice)[0]
    _orders(backoffice, "cust-2")
    quote = _quote(backoffice, order, "L1", "return", customer="cust-2")
    assert quote == {"eligible": False, "reason": "order_not_found"}


def test_an_eligible_quote_is_stored_with_its_terms(backoffice: TestClient) -> None:
    order = _orders(backoffice)[0]
    quote = _quote(backoffice, order, "L1", "return")
    assert quote["eligible"] is True
    assert quote["terms"]["refund"] == {"amount": 2500, "currency": "USD"}
    stored = backoffice.get(f"/backoffice/returns/quotes/{quote['quote_id']}")
    assert stored.json() == quote


def test_writes_are_idempotent_and_one_per_order_line(backoffice: TestClient) -> None:
    order = _orders(backoffice)[0]
    quote_id = _quote(backoffice, order, "L1", "return")["quote_id"]
    first = _adjust(backoffice, order, "L1", quote_id, "approval-1")
    replay = _adjust(backoffice, order, "L1", quote_id, "approval-1")
    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    other = _adjust(backoffice, order, "L1", quote_id, "approval-2")
    assert other.status_code == 409
    quote = _quote(backoffice, order, "L1", "return")
    assert quote["reason"] == "already_requested"

    refund = {"order_id": order["order_id"], "amount": 2500, "reference": quote_id}
    issued = backoffice.post(
        "/backoffice/payments/refunds",
        json=refund,
        headers={"Idempotency-Key": "refund-1"},
    )
    again = backoffice.post(
        "/backoffice/payments/refunds",
        json=refund,
        headers={"Idempotency-Key": "refund-1"},
    )
    assert issued.json() == again.json()


def test_an_adjustment_must_match_its_quote(backoffice: TestClient) -> None:
    order = _orders(backoffice)[0]
    quote_id = _quote(backoffice, order, "L1", "return")["quote_id"]
    assert _adjust(backoffice, order, "L2", quote_id, "approval-1").status_code == 409
    assert (
        _adjust(backoffice, order, "L1", "q_unknown", "approval-1").status_code == 409
    )


def test_reservations_hold_stock_once(backoffice: TestClient) -> None:
    hold = {"sku": "OW-001-XL", "reference": "A1"}
    for key in ("hold-key-1", "hold-key-1"):
        response = backoffice.post(
            "/backoffice/inventory/reservations",
            json=hold,
            headers={"Idempotency-Key": key},
        )
        assert response.status_code == 200
    assert backoffice.get("/backoffice/inventory/OW-001-XL").json()["available"] == 0
    sold_out = backoffice.post(
        "/backoffice/inventory/reservations",
        json=hold,
        headers={"Idempotency-Key": "hold-key-2"},
    )
    assert sold_out.status_code == 409


def test_reset_restores_the_fixtures(backoffice: TestClient) -> None:
    order = _orders(backoffice)[0]
    quote_id = _quote(backoffice, order, "L1", "return")["quote_id"]
    assert _adjust(backoffice, order, "L1", quote_id, "approval-1").status_code == 200
    assert backoffice.post("/backoffice/admin/reset").json() == {"status": "reset"}
    fresh = _orders(backoffice)[0]
    assert all(line["request"] is None for line in fresh["lines"])
    assert _quote(backoffice, fresh, "L1", "return")["eligible"] is True


def test_pricing_quotes_list_and_member_prices(backoffice: TestClient) -> None:
    response = backoffice.get(
        "/backoffice/pricing", params={"product_id": ["prod_1", "nope"]}
    )
    (price,) = response.json()["prices"]
    assert price["product_id"] == "prod_1"
    assert price["member_price"] < price["list_price"]


@pytest.mark.parametrize(
    ("member", "bundle_price", "points"), [(False, 4130, 0), (True, 3130, 1000)]
)
def test_pricing_offers_the_pairing_at_its_bundle_price(
    backoffice: TestClient, member: bool, bundle_price: int, points: int
) -> None:
    response = backoffice.get(
        "/backoffice/pricing/bundles/prod_1", params={"member": member}
    )

    assert response.json()["pairing"] == {
        "product_id": "prod_5",
        "name": "Classic Denim Jeans",
        "list_price": 5900,
        "bundle_price": bundle_price,
        "discount_percent": 30,
        "loyalty_points": points,
    }


def test_pricing_offers_no_bundle_for_a_product_without_a_pairing(
    backoffice: TestClient,
) -> None:
    response = backoffice.get("/backoffice/pricing/bundles/prod_5")

    assert response.json() == {"pairing": None}
