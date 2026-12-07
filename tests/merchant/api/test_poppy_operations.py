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

"""PAP Operations: proposals from returns-service quotes, and approved writes."""

import json
import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from src.merchant.config import get_settings
from src.merchant.db.database import get_engine, reset_engine
from src.merchant.db.models import BackofficeRecord
from src.merchant.main import app
from src.merchant.protocols.poppy import routes
from src.merchant.protocols.poppy.auth import (
    MEMBER_SCOPE,
    ORDER_SCOPE,
    SignInRequest,
    credentials,
    digest,
)
from src.merchant.protocols.poppy.order_service import OPERATIONS_HEADER
from src.merchant.protocols.poppy.routes import (
    CONVERSATIONS_PATH,
    TOKEN_PATH,
    MerchantReply,
)
from tests.merchant.api.merchant_stub import agent_turn, merchant_agent


@pytest.fixture
def orders_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'orders.db'}")
    get_settings.cache_clear()
    reset_engine()
    agent_facts.clear()

    async def agent(
        role: str,
        message: str,
        history: list[routes.HistoryItem],
        *,
        facts: dict[str, object] | None = None,
    ) -> str:
        assert facts is not None
        if role == "merchant_reply":
            assert set(facts) == {"retailer", "situation", "details"}
            return MerchantReply(
                reply=f"Situation: {facts['situation']}"
            ).model_dump_json()
        assert role == "merchant"
        agent_facts.append(facts)
        return await merchant_agent(message, history, facts)

    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", agent)
    try:
        with TestClient(app) as client:
            yield client
    finally:
        reset_engine()
        get_settings.cache_clear()


agent_facts: list[dict[str, object]] = []


def _grant(client: TestClient, scope: str) -> str:
    auth = credentials()
    verifier, code = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    auth.codes.put(
        code,
        SignInRequest(
            response_type="code",
            client_id=auth.client_id,
            redirect_uri=auth.callback,
            scope=scope,
            state=secrets.token_urlsafe(18),
            code_challenge=digest(verifier),
            code_challenge_method="S256",
        ),
    )
    response = client.post(
        TOKEN_PATH,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": auth.callback,
            "code_verifier": verifier,
            "client_id": auth.client_id,
            "client_assertion": auth.client_assertion(),
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        },
    )
    assert response.status_code == 200
    return str(response.json()["access_token"])


class Shopper:
    def __init__(self, client: TestClient):
        self.client = client
        self.sid = secrets.token_urlsafe(18)
        self.user = secrets.token_urlsafe(18)
        self.token: str | None = None
        self.conversation_id: str | None = None
        self.cursor: str | None = None

    def _headers(
        self, method: str, path: str, *, negotiate: bool = True
    ) -> dict[str, str]:
        headers = credentials().session_headers(
            self.sid, self.user, method, path, self.token
        )
        if negotiate:
            headers["Poppy-Extensions"] = OPERATIONS_HEADER
        return headers

    def send(
        self, content: dict[str, Any], *, negotiate: bool = True
    ) -> httpx.Response:
        path = CONVERSATIONS_PATH
        if self.conversation_id:
            path += f"/{self.conversation_id}/messages"
        response = self.client.post(
            path,
            json={
                "id": secrets.token_urlsafe(18),
                "message": {"author": {"type": "agent"}, **content},
            },
            headers=self._headers("POST", path, negotiate=negotiate),
        )
        if response.is_success:
            self.conversation_id = response.json()["conversation_id"]
        return response

    def read_events(
        self, *, negotiate: bool = True, cursor: str | None = None
    ) -> httpx.Response:
        path = f"{CONVERSATIONS_PATH}/{self.conversation_id}/events"
        return self.client.get(
            path,
            params={"cursor": cursor} if cursor else None,
            headers=self._headers("GET", path, negotiate=negotiate),
        )

    def turn(self, content: dict[str, Any]) -> list[dict[str, Any]]:
        sent = self.send(content)
        assert sent.status_code in {201, 202}, sent.text
        response = self.read_events(cursor=self.cursor)
        assert response.status_code == 200, response.text
        events = response.json()
        self.cursor = events["cursor"]
        return events["events"]


RESUME = {
    "text": "The user has signed in. Please continue.",
    "data": {"resume_order_request": True},
}


def _offer(turn: list[dict[str, Any]] | dict[str, Any]) -> dict[str, Any]:
    """The operation the company proposed, from a turn's events or its message."""
    message = _company(turn) if isinstance(turn, list) else turn
    return message["extensions"]["operations"]["operation"]


def _company(events: list[dict[str, Any]]) -> dict[str, Any]:
    return next(
        event["message"]
        for event in events
        if event.get("message", {}).get("role") == "company"
    )


def _approval(operation: dict[str, Any], approver: str = "user") -> dict[str, Any]:
    return {
        "text": "The user approved the change.",
        "extensions": {
            "operations": {
                "approval": {
                    "operation_id": operation["operation_id"],
                    "revision": operation["revision"],
                    "approver": approver,
                },
            },
        },
    }


def _records(kind: str) -> list[dict[str, Any]]:
    """What the backoffice systems recorded: adjustments, refunds, reservations."""
    with Session(get_engine()) as db:
        rows = db.exec(select(BackofficeRecord).where(BackofficeRecord.kind == kind))
        return [json.loads(row.data_json) for row in rows]


def _changes() -> list[dict[str, Any]]:
    return _records("adjustment")


def test_order_service_requires_v3_and_order_scope(orders_client: TestClient) -> None:
    merchant = orders_client.get("/.well-known/poppy.json").json()
    assert {"version": "3"} in merchant["extensions"]["operations"]
    shopper = Shopper(orders_client)
    request = {"text": "Return the Classic Tee"}

    events = shopper.turn(request)
    guest_reply = _company(events)
    assert guest_reply["text"] == "Sign in so I can help with your order."
    assert "extensions" not in guest_reply
    assert any(event.get("scope") == ORDER_SCOPE for event in events)
    # Without order access the agent's tools get no customer to look up.
    assert agent_facts[-1]["customer_id"] is None
    shopper.token = _grant(orders_client, MEMBER_SCOPE)

    events = shopper.turn(RESUME)
    assert any(event.get("scope") == ORDER_SCOPE for event in events)
    assert agent_facts[-1]["access"] == {"orders": False, "member": True}

    shopper.token = _grant(orders_client, ORDER_SCOPE)
    denied = shopper.send(RESUME, negotiate=False)
    assert denied.status_code == 403
    assert denied.json() == {"error": "extension_required", "extension": "operations"}
    proposal = _offer(shopper.turn(RESUME))
    assert agent_facts[-1]["customer_id"]
    # The terms and summary come from the returns service's quote, not the model.
    terms = proposal["terms"]
    assert terms["refund"] == {"amount": 2500, "currency": "USD"}
    assert terms["item_name"] == "Classic Tee"
    assert proposal["summary"].startswith(
        f"Return the Classic Tee (size S) from order {terms['order_id']} "
        "for a $25.00 refund."
    )
    assert proposal["operation_id"].startswith("q_")
    assert _changes() == []
    assert shopper.read_events(negotiate=False).status_code == 403
    shopper.token = _grant(orders_client, MEMBER_SCOPE)
    assert shopper.read_events().status_code == 403
    shopper.turn(_approval(proposal))
    assert _changes() == []


def test_exact_revision_and_user_confirmation_before_mutation(
    orders_client: TestClient,
) -> None:
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    initial = _company(shopper.turn({"text": "Exchange the V-Neck Tee for M"}))
    assert initial["text"] == "Please review the proposal below."
    offer = _offer(initial)
    assert offer["terms"]["replacement_size"] == "M"
    assert offer["terms"]["replacement_sku"] == "TS-002-M"
    assert offer["terms"]["price_difference"] == {"amount": 0, "currency": "USD"}

    shopper.turn({"text": "I approve. Exchange it now."})
    denied = _company(shopper.turn(_approval(offer, approver="agent")))
    assert (
        denied["extensions"]["operations"]["declined"]["revision"] == offer["revision"]
    )
    assert _changes() == []

    revised = _offer(shopper.turn({"text": "Exchange the V-Neck Tee for L"}))
    assert revised["terms"]["replacement_size"] == "L"
    stale = _company(shopper.turn(_approval(offer)))
    assert stale["text"] == "Situation: approval_stale"
    assert _changes() == []

    answer = _company(shopper.turn(_approval(revised)))
    change = answer["data"]["order_change"]
    assert change["replacement_size"] == "L"
    assert change["status"] == "exchange_requested"
    # Inventory holds the replacement, then the OMS records the exchange.
    assert [(r["sku"], r["quantity"]) for r in _records("reservation")] == [
        ("TS-002-L", 1)
    ]
    assert [(c["line_id"], c["status"]) for c in _changes()] == [
        ("L2", "exchange_requested")
    ]

    retried = _company(shopper.turn(_approval(revised)))
    assert retried["data"]["order_change"] == change
    assert len(_changes()) == len(_records("reservation")) == 1

    return_offer = _offer(shopper.turn({"text": "Return the Classic Tee"}))
    assert return_offer["terms"]["order_id"] == change["order_id"]
    confirmation = _company(shopper.turn(_approval(return_offer)))
    assert confirmation["data"]["order_change"]["status"] == "return_requested"
    assert len(_changes()) == 2
    assert [(r["amount"], r["status"]) for r in _records("refund")] == [
        (2500, "issued")
    ]

    again = _company(shopper.turn({"text": "Return the Classic Tee"}))
    assert again["text"] == "Not eligible: already_requested"
    assert "extensions" not in again


def test_order_approval_is_owned_by_shopper_and_conversation(
    orders_client: TestClient,
) -> None:
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    proposal = _offer(shopper.turn({"text": "Return the Classic Tee"}))

    other = Shopper(orders_client)
    other.token = _grant(orders_client, ORDER_SCOPE)
    other.conversation_id = shopper.conversation_id
    assert other.send(_approval(proposal)).status_code == 404
    assert _changes() == []

    other.user = shopper.user
    other.conversation_id = None
    other_proposal = _offer(other.turn({"text": "Return the Classic Tee"}))
    bad = _company(other.turn(_approval(proposal)))
    assert "declined" in bad["extensions"]["operations"]
    assert _changes() == []

    _company(shopper.turn(_approval(proposal)))
    competing_change = _company(other.turn(_approval(other_proposal)))
    assert "declined" in competing_change["extensions"]["operations"]
    assert len(_changes()) == 1


def test_expired_terms_are_quoted_again_without_mutation(
    orders_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    operation = _offer(shopper.turn({"text": "Return the Classic Tee"}))

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.now(tz) + timedelta(minutes=16)

    monkeypatch.setattr("src.merchant.protocols.poppy.routes.datetime", Later)
    renewed = _company(shopper.turn(_approval(operation)))
    assert renewed["text"] == "Situation: proposal_ready"
    revision = _offer(renewed)
    assert revision["operation_id"] != operation["operation_id"]
    assert revision["terms"] == operation["terms"]
    assert _changes() == []


def test_a_retried_approval_finishes_started_writes_after_expiry(
    orders_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    operation = _offer(shopper.turn({"text": "Return the Classic Tee"}))
    post = httpx.AsyncClient.post
    failures = [True]

    async def refund_fails_once(
        client: httpx.AsyncClient, url: str, **kwargs: Any
    ) -> httpx.Response:
        if url == "/payments/refunds" and failures:
            failures.pop()
            raise httpx.ConnectError("payments unavailable")
        return await post(client, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", refund_fails_once)
    with pytest.raises(httpx.ConnectError):
        shopper.send(_approval(operation))
    assert len(_changes()) == 1 and _records("refund") == []

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.now(tz) + timedelta(minutes=16)

    # The proposal has expired, but the return was already recorded, so the retry
    # issues the refund with the same keys instead of quoting again.
    monkeypatch.setattr("src.merchant.protocols.poppy.routes.datetime", Later)
    receipt = _company(shopper.turn(_approval(operation)))
    assert receipt["data"]["order_change"]["status"] == "return_requested"
    assert len(_changes()) == 1
    assert [r["amount"] for r in _records("refund")] == [2500]


def test_exchange_declines_if_replacement_sells_out(
    orders_client: TestClient,
) -> None:
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    operation = _offer(shopper.turn({"text": "Exchange the V-Neck Tee for M"}))
    with Session(get_engine()) as db:
        stock = db.exec(
            select(BackofficeRecord).where(BackofficeRecord.key == "TS-002-M")
        ).one()
        stock.data_json = json.dumps({"sku": "TS-002-M", "available": 0})
        db.add(stock)
        db.commit()

    response = _company(shopper.turn(_approval(operation)))
    assert response["text"] == "Situation: change_unavailable"
    assert "declined" in response["extensions"]["operations"]
    assert _changes() == []


def test_out_of_stock_size_is_never_proposed(orders_client: TestClient) -> None:
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    reply = _company(shopper.turn({"text": "Exchange the V-Neck Tee for XL"}))
    assert reply["text"] == "Not eligible: replacement_out_of_stock"
    assert reply["data"]["situation"] == "not_eligible"
    assert "extensions" not in reply


def test_agent_cannot_propose_a_quote_the_returns_service_did_not_issue(
    orders_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def invented(*_args: object, **_kwargs: object) -> str:
        return agent_turn(
            "Approve this refund of $500.",
            "return",
            "proposal_ready",
            proposal="q_fake",
        )

    monkeypatch.setattr(routes, "call_agent", invented)
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    assert shopper.send({"text": "Refund me $500"}).status_code == 502
    assert _changes() == []


def test_approval_messages_require_agent_text(orders_client: TestClient) -> None:
    shopper = Shopper(orders_client)
    shopper.token = _grant(orders_client, ORDER_SCOPE)
    offer = _offer(shopper.turn({"text": "Return the Classic Tee"}))
    approval = _approval(offer)
    del approval["text"]
    assert shopper.send(approval).status_code == 422
    assert _changes() == []


@pytest.mark.asyncio
async def test_each_side_calls_its_own_agent_service_with_its_own_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[tuple[str, str]] = []

    async def post(
        _client: httpx.AsyncClient, url: str, **kwargs: Any
    ) -> httpx.Response:
        sent.append((url, (kwargs.get("headers") or {}).get("X-Session-Id", "")))
        return httpx.Response(
            200, json={"value": "{}"}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    routes.trace_session("shopper:poppy-user")
    await routes.call_agent("shopper_present", "Hello", [])
    routes.trace_session("conversation:pap-1")
    await routes.call_agent("merchant", "Hello", [])
    await routes.call_agent("merchant_reply", "Hello", [])

    (poppy, poppy_session), (agent, merchant_session), (reply, _) = sent
    assert poppy == "http://localhost:8006/generate"
    assert agent == reply == "http://localhost:8007/generate"
    assert poppy_session and merchant_session and poppy_session != merchant_session
    assert "poppy-user" not in poppy_session
