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

"""The bundled Poppy OAuth flow and conversation boundary."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from src.merchant.protocols.poppy import demo
from src.merchant.protocols.poppy.auth import MEMBER_SCOPE, ORDER_SCOPE, credentials
from src.merchant.protocols.poppy.demo import (
    SHOPPER_COOKIE,
    DirectoryEntry,
    RetailerChoice,
    ShopperDecision,
    activity,
    shoppers,
)
from src.merchant.protocols.poppy.routes import MERCHANT_NAME
from tests.conftest import TEST_API_KEY
from tests.merchant.api.merchant_stub import (
    GENERATED_REPLY,
    agent_turn,
    merchant_agent,
)

GATEWAY = {"Authorization": f"Bearer {TEST_API_KEY}"}


RETAILER = MERCHANT_NAME
POPPY_ACK = "I'll ask Larkfield Supply Co. about that."
POPPY_REPLY = "Here's what Larkfield Supply Co. told me."


def generated_reply(facts: object) -> str:
    assert isinstance(facts, dict)
    return json.dumps({"reply": f"Situation: {facts['situation']}"})


ANSWERED = agent_turn("How can I help?", "question", "answered")


AgentStub = Callable[..., Awaitable[str]]


def with_poppy(agent: AgentStub) -> AgentStub:
    """Answer Poppy's interpret and notify stages, delegating everything else."""

    async def stages(
        role: str, message: str, history: object, *, facts: object = None
    ) -> str:
        if role == "shopper_route":
            # Each request names the bundled retailer unless a test says otherwise.
            assert isinstance(facts, dict) and facts["retailers"] == [RETAILER]
            return RetailerChoice(
                asks_retailer=True, retailer=RETAILER, mentioned_as="Larkfield"
            ).model_dump_json()
        if role == "shopper_present":
            assert isinstance(facts, dict)
            assert facts["retailer"] == "Larkfield Supply Co."
            assert facts["retailer_message"]
            assert isinstance(facts["signed_in"], bool)
            # Order proposals and changes only reach a shopper who has signed in.
            if "proposal" in facts or "order_change" in facts:
                assert facts["signed_in"] is True
            return json.dumps({"reply": POPPY_REPLY})
        if role == "shopper_notify":
            assert isinstance(facts, dict)
            return json.dumps({"message": f"Update: {facts['event']}"})
        return await agent(role, message, history, facts=facts)

    return stages


def stub_agents(monkeypatch: pytest.MonkeyPatch) -> AgentStub:
    """Fake every model stage: Poppy's (see with_poppy) and the merchant agent's
    (see merchant_stub), which uses the real mock backoffice."""

    async def agent(role: str, message: str, history: Any, *, facts: Any = None) -> str:
        if role == "shopper":
            return ShopperDecision(message=message, ack=POPPY_ACK).model_dump_json()
        if role == "merchant_reply":
            return generated_reply(facts)
        assert role == "merchant"
        return await merchant_agent(message, history, facts)

    monkeypatch.setattr(
        "src.merchant.protocols.poppy.demo.call_agent", with_poppy(agent)
    )
    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", agent)
    return agent


def choose_retailer(client: TestClient) -> None:
    """Stand in for an earlier turn in which the user named the bundled retailer."""
    assert client.get("/poppy/demo/session", headers=GATEWAY).status_code == 200
    shopper = shoppers.get(client.cookies.get(SHOPPER_COOKIE) or "")
    assert shopper is not None
    if shopper.retailer_entry is None:
        shopper.retailer_entry = DirectoryEntry(
            RETAILER, urlsplit(credentials().issuer).netloc
        )


def start_login(client: TestClient, scope: str | None = None) -> tuple[str, str]:
    choose_retailer(client)
    start = client.get(
        "/poppy/demo/sign-in",
        params={"scope": scope} if scope else None,
        headers=GATEWAY,
        follow_redirects=False,
    )
    assert start.status_code == 303
    target = urlsplit(start.headers["location"])
    page = client.get(f"{target.path}?{target.query}")
    assert page.status_code == 200
    assert page.headers["Referrer-Policy"] == "strict-origin"
    nonce = re.search(r'name="nonce" value="([^"]+)"', page.text)
    assert nonce is not None
    return nonce.group(1), start.headers["location"]


def callback_path(url: str) -> str:
    return f"/poppy/demo/callback?{urlsplit(url).query}"


def connect(client: TestClient, scope: str | None = None) -> httpx.Response:
    """Sign in with the demo account and return the redirect back to the UI."""
    nonce, _ = start_login(client, scope)
    return client.get(
        callback_path(submit_consent(client, nonce, "allow")),
        headers=GATEWAY,
        follow_redirects=False,
    )


def submit_consent(client: TestClient, nonce: str, choice: str) -> str:
    decision = client.post(
        "/poppy/oauth/authorize",
        headers={"Origin": credentials().issuer},
        data={"nonce": nonce, "choice": choice},
        follow_redirects=False,
    )
    assert decision.status_code == 303
    return decision.headers["location"]


def test_consent_restores_member_prices_in_same_session(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = stub_agents(monkeypatch)

    async def invents_a_product(
        role: str, message: str, history: Any, *, facts: Any = None
    ) -> str:
        if role != "merchant":
            return await agent(role, message, history, facts=facts)
        found = json.loads(await merchant_agent(message, history, facts))
        return json.dumps({**found, "products": [*found["products"], "invented-id"]})

    monkeypatch.setattr(
        "src.merchant.protocols.poppy.routes.call_agent", invents_a_product
    )
    reply = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Member price for a tee?"}
    )
    assert reply.status_code == 200
    assert reply.json()["needs_sign_in"] is True
    assert reply.json()["signed_in"] is False
    assert [card["id"] for card in reply.json()["products"]] == ["prod_1"]
    assert reply.json()["products"][0]["member_price"] is None

    nonce, start = start_login(client)
    assert parse_qs(urlsplit(start).query)["scope"] == [MEMBER_SCOPE]
    denied = submit_consent(client, nonce, "deny")
    cancelled = client.get(
        callback_path(denied), headers=GATEWAY, follow_redirects=False
    )
    assert cancelled.headers["location"].endswith("?poppy=declined")
    assert (
        client.get("/poppy/demo/session", headers=GATEWAY).json()["signed_in"] is False
    )

    nonce, _ = start_login(client)
    allowed = submit_consent(client, nonce, "allow")
    invalid_issuer = client.get(
        callback_path(allowed.replace("iss=", "other=", 1)),
        headers=GATEWAY,
        follow_redirects=False,
    )
    assert invalid_issuer.headers["location"].endswith("?poppy=error")
    connected = client.get(
        callback_path(allowed), headers=GATEWAY, follow_redirects=False
    )
    assert connected.headers["location"].endswith("?poppy=connected")
    signed_in = client.get("/poppy/demo/session", headers=GATEWAY)
    assert signed_in.json()["signed_in"] is True
    assert signed_in.json()["products"][0]["member_price"] == 2250

    repeat = client.get(callback_path(allowed), headers=GATEWAY, follow_redirects=False)
    assert repeat.headers["location"].endswith("?poppy=error")
    followup = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Show me another tee."}
    )
    assert followup.status_code == 200
    assert followup.json()["needs_sign_in"] is False
    assert followup.json()["products"][0]["member_price"] == 2250


@pytest.mark.asyncio
async def test_activity_stream_pushes_each_merchant_state_and_closes_on_reset(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    release_agent = asyncio.Event()
    merchant_request = "Which black tees do you have for a member?"

    async def agent(role: str, message: str, history: Any, *, facts: Any = None) -> str:
        if role == "shopper":
            return ShopperDecision(
                message=merchant_request, ack=POPPY_ACK
            ).model_dump_json()
        assert role == "merchant" and message == merchant_request
        await release_agent.wait()
        return await merchant_agent(message, history, facts)

    monkeypatch.setattr(
        "src.merchant.protocols.poppy.demo.call_agent", with_poppy(agent)
    )
    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", agent)
    transport = httpx.ASGITransport(app=client.app)
    activity_path = "/poppy/demo/activity"
    sse_headers = {**GATEWAY, "Accept": "text/event-stream"}
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as shopper,
        httpx.AsyncClient(transport=transport, base_url="http://testserver") as other,
    ):
        assert (await shopper.get("/poppy/demo/session", headers=GATEWAY)).is_success
        assert (await other.get("/poppy/demo/session", headers=GATEWAY)).is_success
        assert (
            await shopper.get(activity_path, headers={"Accept": "text/event-stream"})
        ).status_code == 401
        previous_cookie = shopper.cookies.get(SHOPPER_COOKIE)
        assert previous_cookie
        stream = await activity(
            Request(
                {
                    "type": "http",
                    "headers": [
                        (b"accept", b"text/event-stream"),
                        (b"cookie", f"{SHOPPER_COOKIE}={previous_cookie}".encode()),
                    ],
                }
            )
        )
        assert isinstance(stream, StreamingResponse)
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert stream.headers["cache-control"] == "no-store, no-transform"
        assert stream.headers["vary"] == "Accept"
        assert stream.headers["x-accel-buffering"] == "no"
        frames = aiter(stream.body_iterator)

        async def next_snapshot():
            frame = await asyncio.wait_for(anext(frames), timeout=5)
            assert isinstance(frame, str) and frame.startswith("data: ")
            return json.loads(frame.removeprefix("data: "))

        assert await next_snapshot() == {"exchanges": []}
        task = asyncio.create_task(
            shopper.post(
                "/poppy/demo/turn", headers=GATEWAY, json={"message": "Find me a shirt"}
            )
        )
        try:
            (pending,) = (await next_snapshot())["exchanges"]
            assert pending["request"] == merchant_request
            assert pending["status"] == "working"
            assert pending["reply"] is pending["replied_at"] is None
            isolated = await other.get(activity_path, headers=GATEWAY)
            assert isolated.json() == {"exchanges": []}

        finally:
            release_agent.set()
            response = await asyncio.wait_for(task, timeout=5)

        assert response.status_code == 200, response.text
        finished = await shopper.get(activity_path, headers=GATEWAY)
        assert finished.headers["cache-control"] == "no-store"
        assert finished.headers["vary"] == "Accept"
        (replied,) = (await next_snapshot())["exchanges"]
        assert finished.json()["exchanges"] == [replied]
        assert replied["id"] == pending["id"]
        assert replied["request"] == pending["request"]
        assert replied["started_at"] == pending["started_at"]
        assert replied["status"] == "replied"
        assert replied["steps"] == ["search_products: 1 found"]
        assert replied["reply"] == response.json()["merchant_reply"] == GENERATED_REPLY
        assert response.json()["reply"] == POPPY_REPLY
        assert response.json()["ack"] == POPPY_ACK
        assert replied["replied_at"] is not None

        assert (await shopper.post("/poppy/demo/reset", headers=GATEWAY)).is_success
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(frames), timeout=5)
        assert shopper.cookies.get(SHOPPER_COOKIE) != previous_cookie
        assert (await shopper.get(activity_path, headers=GATEWAY)).json() == {
            "exchanges": []
        }
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as stale:
            invalidated = await stale.get(
                activity_path,
                headers={
                    **sse_headers,
                    "Cookie": f"{SHOPPER_COOKIE}={previous_cookie}",
                },
            )
        assert invalidated.headers["content-type"].startswith("text/event-stream")
        assert invalidated.text == 'data: {"exchanges":[]}\n\n'


def test_activity_marks_invalid_merchant_reply_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def agent(role: str, message: str, *_args: object, **_kwargs: object) -> str:
        if role == "shopper":
            return ShopperDecision(message=message, ack=POPPY_ACK).model_dump_json()
        return "Invalid agent output"

    monkeypatch.setattr(
        "src.merchant.protocols.poppy.demo.call_agent", with_poppy(agent)
    )
    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", agent)
    assert client.get("/poppy/demo/session", headers=GATEWAY).is_success
    response = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Show black tees"}
    )
    assert response.status_code == 502
    activity = client.get("/poppy/demo/activity", headers=GATEWAY)
    entry = activity.json()["exchanges"][0]
    assert entry["request"] == "Show black tees"
    assert entry["status"] == "failed"
    assert entry["reply"] is entry["replied_at"] is None


def test_poppy_session_proof_is_bound_to_destination_and_single_use(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def agent(*_args: object, **_kwargs: object) -> str:
        return ANSWERED

    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", agent)
    auth = credentials()
    path = "/poppy/conversations"
    headers = auth.session_headers("test-session", "test-user", "POST", path)
    body = {
        "id": "test-request",
        "message": {"author": {"type": "agent"}, "text": "Help"},
    }

    wrong = client.post("/a2a", headers=headers, json=body)
    assert wrong.status_code == 400
    accepted = client.post(path, headers=headers, json=body)
    assert accepted.status_code == 201
    replay = client.post(path, headers=headers, json=body)
    assert replay.status_code == 400

    new_proof = auth.session_headers("test-session", "test-user", "POST", path)
    app_retry = client.post(path, headers=new_proof, json=body)
    assert app_retry.json() == accepted.json()


def test_consent_rejects_cross_origin_form(client: TestClient) -> None:
    nonce, _ = start_login(client)
    bad = client.post(
        "/poppy/oauth/authorize",
        headers={"Origin": "https://different.example"},
        data={"nonce": nonce, "choice": "allow"},
    )
    assert bad.status_code == 400
    assert submit_consent(client, nonce, "allow").startswith(credentials().callback)


def test_order_consent_resumes_and_only_explicit_approval_changes_order(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_agents(monkeypatch)

    def turn(text: str) -> dict[str, object]:
        result = client.post(
            "/poppy/demo/turn", headers=GATEWAY, json={"message": text}
        )
        assert result.status_code == 200, result.text
        return result.json()

    login = connect(client)
    assert login.headers["location"].endswith("?poppy=connected")

    pending = turn("Return my Classic Tee")
    assert pending["signed_in"] is True
    assert pending["sign_in_scope"] == ORDER_SCOPE
    assert pending["operation"] is None
    activity_path = "/poppy/demo/activity"
    exchanges = client.get(activity_path, headers=GATEWAY).json()["exchanges"]
    assert [(entry["request"], entry["reply"]) for entry in exchanges] == [
        ("Return my Classic Tee", pending["merchant_reply"])
    ]
    assert (
        client.post(
            "/poppy/demo/approval",
            headers=GATEWAY,
            json={"operation_id": "fake", "revision": "fake"},
        ).status_code
        == 403
    )

    nonce, start = start_login(client, ORDER_SCOPE)
    assert set(parse_qs(urlsplit(start).query)["scope"][0].split()) == {
        ORDER_SCOPE,
        MEMBER_SCOPE,
    }
    denied = client.get(
        callback_path(submit_consent(client, nonce, "deny")),
        headers=GATEWAY,
        follow_redirects=False,
    )
    assert denied.headers["location"].endswith("?poppy=declined")
    assert (
        client.get("/poppy/demo/session", headers=GATEWAY).json().get("operation")
        is None
    )

    connected = client.post(
        "/poppy/demo/consent", headers=GATEWAY, json={"scope": ORDER_SCOPE}
    )
    assert connected.status_code == 200, connected.text
    assert "Location" not in connected.headers
    session = connected.json()
    assert session["signed_in"] is True
    assert session["operation"]["terms"]["item_name"] == "Classic Tee"
    assert session.get("order_change") is None
    assert turn("I approve")["order_change"] is None

    offer = turn("Return my Classic Tee")["operation"]
    assert isinstance(offer, dict)
    reference = {key: offer[key] for key in ("operation_id", "revision")}
    assert (
        client.post(
            "/poppy/demo/approval",
            headers=GATEWAY,
            json={**reference, "revision": "another_revision"},
        ).status_code
        == 409
    )
    approved = client.post("/poppy/demo/approval", headers=GATEWAY, json=reference)
    assert approved.status_code == 200, approved.text
    result = approved.json()
    assert result["order_change"]["status"] == "return_requested"
    assert result["operation"] is None
    replay = client.post("/poppy/demo/approval", headers=GATEWAY, json=reference)
    assert replay.json() == result
    exchanges = client.get(activity_path, headers=GATEWAY).json()["exchanges"]
    # Poppy's own follow-ups after sign-in and approval are PAP messages too.
    assert [entry["request"] for entry in exchanges] == [
        "Return my Classic Tee",
        "Update: signed_in",
        "I approve",
        "Return my Classic Tee",
        "Update: approved",
    ]


def test_order_only_consent_does_not_grant_member_pricing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_agents(monkeypatch)
    connected = connect(client, ORDER_SCOPE)
    assert connected.headers["location"].endswith("?poppy=connected")
    reply = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Member price for a tee?"}
    )
    assert reply.status_code == 200
    assert reply.json()["sign_in_scope"] == MEMBER_SCOPE
    assert reply.json()["products"][0]["member_price"] is None


def test_inline_member_consent_traces_protocol_and_reset_rotates_session(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_agents(monkeypatch)

    consent_path = "/poppy/demo/consent"
    trace_path = "/poppy/demo/trace"
    assert client.post(consent_path, headers=GATEWAY, json={}).status_code == 409
    turn = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Member price for a tee?"}
    )
    assert turn.status_code == 200
    assert turn.json()["sign_in_scope"] == MEMBER_SCOPE
    assert (
        client.post(
            consent_path, headers=GATEWAY, json={"scope": ORDER_SCOPE}
        ).status_code
        == 409
    )

    signed_in = client.post(consent_path, headers=GATEWAY, json={"scope": MEMBER_SCOPE})
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()["products"][0]["member_price"] == 2250
    assert "Location" not in signed_in.headers

    steps = client.get(trace_path, headers=GATEWAY).json()["steps"]
    assert [(step["kind"], step["title"], step["status"]) for step in steps] == [
        ("discovery", "Poppy discovered Larkfield Supply Co.", "done"),
        ("sign_in", "Product search · 1 product matched; sign-in offered", "done"),
        ("sign_in", "Shopper connected their account", "done"),
    ]
    assert steps[1]["detail"] == (
        "Needs access to: Check out with demo member pricing. "
        "Guest checkout is available."
    )
    assert steps[2]["detail"].startswith("Granted: Check out with demo member pricing")
    requests = [
        [(call["method"], call["path"], call["status"]) for call in step["requests"]]
        for step in steps
    ]
    assert requests[0] == [("GET", "/.well-known/poppy.json", 200)]
    assert requests[1] == [
        ("POST", "/poppy/conversations", 201),
        ("GET", "/poppy/conversations/{id}/events", 200),
    ]
    assert set(requests[2][:2]) == {
        ("GET", "/.well-known/oauth-protected-resource", 200),
        ("GET", "/.well-known/oauth-authorization-server", 200),
    }
    assert requests[2][2:] == [
        ("GET", "/poppy/oauth/authorize", 200),
        ("POST", "/poppy/oauth/authorize", 303),
        ("POST", "/poppy/oauth/token", 200),
    ]
    assert all(step["duration_ms"] >= 0 for step in steps)

    nonce, _ = start_login(client, ORDER_SCOPE)
    pending_callback = callback_path(submit_consent(client, nonce, "allow"))
    old_cookie = client.cookies.get(SHOPPER_COOKIE)
    assert old_cookie is not None
    old_shopper = shoppers.get(old_cookie)
    assert old_shopper is not None
    old_token = old_shopper.token
    restarted = client.post("/poppy/demo/reset", headers=GATEWAY)
    assert restarted.status_code == 200, restarted.text
    assert restarted.json()["signed_in"] is False
    assert client.cookies.get(SHOPPER_COOKIE) != old_cookie
    assert shoppers.get(old_cookie) is None
    assert not credentials().token_scopes(old_token)
    assert client.get(trace_path, headers=GATEWAY).json() == {"steps": []}
    stale = client.get(pending_callback, headers=GATEWAY, follow_redirects=False)
    assert stale.headers["location"].endswith("?poppy=error")


def test_approval_retry_reinterprets_without_resending(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    present_failures = [True]

    poppy = with_poppy(stub_agents(monkeypatch))

    async def flaky_present(
        role: str, message: str, history: object, *, facts: object = None
    ) -> str:
        if (
            role == "shopper_present"
            and isinstance(facts, dict)
            and facts.get("order_change")
            and present_failures
        ):
            present_failures.pop()
            raise HTTPException(503, "The agent is temporarily unavailable.")
        return await poppy(role, message, history, facts=facts)

    monkeypatch.setattr("src.merchant.protocols.poppy.demo.call_agent", flaky_present)
    connect(client, ORDER_SCOPE)
    offer = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Return my tee"}
    ).json()["operation"]
    reference = {key: offer[key] for key in ("operation_id", "revision")}

    failed = client.post("/poppy/demo/approval", headers=GATEWAY, json=reference)
    assert failed.status_code == 503
    retried = client.post("/poppy/demo/approval", headers=GATEWAY, json=reference)
    assert retried.status_code == 200, retried.text
    assert retried.json()["order_change"]["status"] == "return_requested"
    assert retried.json()["reply"] == POPPY_REPLY
    requests = [
        entry["request"]
        for entry in client.get("/poppy/demo/activity", headers=GATEWAY).json()[
            "exchanges"
        ]
    ]
    assert requests.count("Update: approved") == 1
    steps = client.get("/poppy/demo/trace", headers=GATEWAY).json()["steps"]
    by_kind = {step["kind"]: step for step in steps}
    assert by_kind["proposal"]["title"] == (
        "Return request · Terms proposed, awaiting approval"
    )
    assert by_kind["proposal"]["status"] == "waiting"
    assert by_kind["order_change"]["title"] == (
        "Return request · Approval verified, change recorded"
    )
    assert by_kind["order_change"]["detail"].startswith(
        "Classic Tee (S) · refund $25.00"
    )


def test_poppy_asks_which_store_before_contacting_any_retailer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    route_facts: list[dict[str, object]] = []
    shopper_facts: list[dict[str, object]] = []
    question = "Which store did you buy your V-Neck Tee from?"

    async def agent(
        role: str, message: str, history: object, *, facts: object = None
    ) -> str:
        if role == "shopper_chat":
            assert facts == {"retailers": [RETAILER]}
            return json.dumps({"reply": question})
        if role == "shopper":
            assert isinstance(facts, dict)
            shopper_facts.append(dict(facts))
            assert message == "Larkfield"
            assert isinstance(history, list) and history
            return ShopperDecision(
                message="The user would like to exchange their V-Neck Tee for M.",
                ack=POPPY_ACK,
            ).model_dump_json()
        return ANSWERED

    poppy = with_poppy(agent)

    async def stages(
        role: str, message: str, history: object, *, facts: object = None
    ) -> str:
        if role == "shopper_route":
            assert isinstance(facts, dict)
            route_facts.append(dict(facts))
            named = message == "Larkfield"
            return RetailerChoice(
                asks_retailer=True,
                retailer=RETAILER if named else None,
                mentioned_as="Larkfield" if named else None,
            ).model_dump_json()
        return await poppy(role, message, history, facts=facts)

    monkeypatch.setattr("src.merchant.protocols.poppy.demo.call_agent", stages)
    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", agent)

    asked = client.post(
        "/poppy/demo/turn",
        headers=GATEWAY,
        json={"message": "Exchange my V-Neck Tee for medium"},
    )
    assert asked.status_code == 200, asked.text
    assert asked.json()["reply"] == question
    assert asked.json()["ack"] is None
    assert asked.json()["merchant_name"] is None
    assert asked.json()["products"] == []
    assert route_facts[0] == {"retailers": [RETAILER]}
    # Nothing reached the retailer, so its timeline is empty.
    assert client.get("/poppy/demo/trace", headers=GATEWAY).json() == {"steps": []}
    session = client.get("/poppy/demo/session", headers=GATEWAY).json()
    assert "merchant_name" not in session
    assert session["retailers"] == [
        {"name": RETAILER, "domain": urlsplit(credentials().issuer).netloc}
    ]
    signed_out = client.get(
        "/poppy/demo/sign-in", headers=GATEWAY, follow_redirects=False
    )
    assert signed_out.status_code == 409

    named = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Larkfield"}
    )
    assert named.status_code == 200, named.text
    assert named.json()["merchant_name"] == RETAILER
    assert named.json()["ack"] == POPPY_ACK
    assert shopper_facts == [{"retailer": RETAILER}]
    steps = client.get("/poppy/demo/trace", headers=GATEWAY).json()["steps"]
    assert steps[0]["title"] == f"Poppy discovered {RETAILER}"
    session = client.get("/poppy/demo/session", headers=GATEWAY).json()
    assert session["merchant_name"] == RETAILER
    # Poppy had no retailer yet, so the choice came from the user's own words.
    assert route_facts[1] == {"retailers": [RETAILER]}


def test_poppy_never_contacts_a_retailer_outside_its_directory(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def agent(
        role: str, _message: str, _history: object, *, facts: object = None
    ) -> str:
        if role == "shopper_route":
            return RetailerChoice(
                asks_retailer=True, unreachable_store="Fernhill"
            ).model_dump_json()
        assert role == "shopper_chat"
        assert facts == {"retailers": [RETAILER], "unreachable_store": "Fernhill"}
        return json.dumps({"reply": "I can't reach Fernhill Outfitters."})

    monkeypatch.setattr("src.merchant.protocols.poppy.demo.call_agent", agent)
    reply = client.post(
        "/poppy/demo/turn",
        headers=GATEWAY,
        json={"message": "Return my Fernhill jacket"},
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["reply"] == "I can't reach Fernhill Outfitters."
    assert client.get("/poppy/demo/trace", headers=GATEWAY).json() == {"steps": []}


def test_poppy_chat_sees_the_user_side_and_only_its_last_reply(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []
    replies = iter(
        ["Hi! What can I help you with?", "I can find products at Larkfield."]
    )

    async def agent(
        role: str, _message: str, history: object, *, facts: object = None
    ) -> str:
        if role == "shopper_route":
            return RetailerChoice(asks_retailer=False).model_dump_json()
        assert role == "shopper_chat"
        assert isinstance(history, list) and isinstance(facts, dict)
        calls.append(([f"{item.role}:{item.text}" for item in history], dict(facts)))
        return json.dumps({"reply": next(replies)})

    monkeypatch.setattr("src.merchant.protocols.poppy.demo.call_agent", agent)
    for message in ("hi", "how can you help"):
        reply = client.post(
            "/poppy/demo/turn", headers=GATEWAY, json={"message": message}
        )
        assert reply.status_code == 200, reply.text

    assert calls[0] == ([], {"retailers": [RETAILER]})
    assert calls[1] == (
        ["user:hi"],
        {"retailers": [RETAILER], "previous_reply": "Hi! What can I help you with?"},
    )
    assert client.get("/poppy/demo/trace", headers=GATEWAY).json() == {"steps": []}


def test_thanks_get_poppys_reply_and_never_resend_the_last_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # After the retailer handled a request, "Thank you" asks it nothing new. Sending it
    # on made the retailer's agent re-run its last request, so Poppy replies itself.
    briefs: list[str] = []

    async def agent(
        role: str, message: str, _history: object, *, facts: object = None
    ) -> str:
        if role == "shopper":
            assert facts == {"retailer": RETAILER}
            briefs.append(message)
            return ShopperDecision(message=message, ack=POPPY_ACK).model_dump_json()
        if role == "shopper_chat":
            # Poppy knows which retailer the chat is with, so it doesn't ask.
            assert isinstance(facts, dict)
            assert facts["current_retailer"] == RETAILER
            return json.dumps({"reply": "You're welcome!"})
        return ANSWERED

    poppy = with_poppy(agent)

    async def stages(
        role: str, message: str, history: object, *, facts: object = None
    ) -> str:
        if role == "shopper_route":
            # The routing model decides; this stands in for its call on each message.
            return RetailerChoice(
                asks_retailer=message != "Thank you", retailer=RETAILER
            ).model_dump_json()
        return await poppy(role, message, history, facts=facts)

    monkeypatch.setattr("src.merchant.protocols.poppy.demo.call_agent", stages)
    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", agent)

    def say(message: str) -> dict[str, Any]:
        reply = client.post(
            "/poppy/demo/turn", headers=GATEWAY, json={"message": message}
        )
        assert reply.status_code == 200, reply.text
        return reply.json()

    say("Exchange my Larkfield V-Neck Tee for a medium")
    steps = client.get("/poppy/demo/trace", headers=GATEWAY).json()["steps"]

    thanks = say("Thank you")
    assert thanks["reply"] == "You're welcome!"
    assert thanks["intent"] == "poppy_chat"
    assert briefs == ["Exchange my Larkfield V-Neck Tee for a medium"]
    assert client.get("/poppy/demo/trace", headers=GATEWAY).json()["steps"] == steps
    # The chat keeps its retailer, so the next request goes straight to it.
    assert say("When will the medium ship?")["merchant_name"] == RETAILER
    assert briefs[-1] == "When will the medium ship?"


def test_choosing_a_product_brings_the_retailers_bundle_offer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_agents(monkeypatch)
    poppy = demo.call_agent
    presented: list[dict[str, Any]] = []

    async def capture(
        role: str, message: str, history: Any, *, facts: Any = None
    ) -> str:
        if role == "shopper_present":
            presented.append(facts)
        return await poppy(role, message, history, facts=facts)

    monkeypatch.setattr("src.merchant.protocols.poppy.demo.call_agent", capture)
    search = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Find a tee"}
    )
    assert [card["id"] for card in search.json()["products"]] == ["prod_1"]

    unseen = client.post(
        "/poppy/demo/choose", headers=GATEWAY, json={"product_id": "prod_9"}
    )
    assert unseen.status_code == 409

    chosen = client.post(
        "/poppy/demo/choose", headers=GATEWAY, json={"product_id": "prod_1"}
    )
    assert chosen.status_code == 200
    assert chosen.json()["bundle"] == {
        "product_id": "prod_1",
        "paired_id": "prod_5",
        "bundle_price": 4130,
        "discount_percent": 30,
        "loyalty_points": 0,
        "summary": "Classic Denim Jeans for $41.30 instead of $59.00 when bought "
        "with the Classic Tee (30% off)",
    }
    assert [card["id"] for card in chosen.json()["products"]] == ["prod_1", "prod_5"]
    assert presented[-1]["chosen_product"] == "Classic Tee"
    assert presented[-1]["bundle"] == (
        "Classic Denim Jeans for $41.30 instead of $59.00 when bought with the "
        "Classic Tee (30% off)"
    )


def test_a_bundle_outside_the_pairing_rule_never_reaches_poppy(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = stub_agents(monkeypatch)

    async def offers_another_pair(
        role: str, message: str, history: Any, *, facts: Any = None
    ) -> str:
        if role == "merchant" and facts.get("chosen_product"):
            return agent_turn(
                "Try this.", "purchase", "bundle_offered", bundle="prod_6"
            )
        return await agent(role, message, history, facts=facts)

    monkeypatch.setattr(
        "src.merchant.protocols.poppy.routes.call_agent", offers_another_pair
    )
    client.post("/poppy/demo/turn", headers=GATEWAY, json={"message": "Find a tee"})

    response = client.post(
        "/poppy/demo/choose", headers=GATEWAY, json={"product_id": "prod_1"}
    )

    assert response.status_code == 502


STREAMED = {**GATEWAY, "Accept": "application/x-ndjson"}


def test_a_streamed_turn_sends_poppys_note_before_the_retailer_replies(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_agents(monkeypatch)

    response = client.post(
        "/poppy/demo/turn", headers=STREAMED, json={"message": "Find a tee"}
    )

    assert response.headers["content-type"].startswith("application/x-ndjson")
    note, reply = map(json.loads, response.text.splitlines())
    assert note == {"ack": POPPY_ACK}
    assert reply["reply"] == POPPY_REPLY
    assert [card["id"] for card in reply["products"]] == ["prod_1"]


def test_a_streamed_turn_ends_with_an_error_line_when_the_retailer_fails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = stub_agents(monkeypatch)

    async def unavailable(
        role: str, message: str, history: Any, *, facts: Any = None
    ) -> str:
        if role == "merchant":
            raise HTTPException(503, "The agent is temporarily unavailable.")
        return await agent(role, message, history, facts=facts)

    monkeypatch.setattr("src.merchant.protocols.poppy.routes.call_agent", unavailable)
    response = client.post(
        "/poppy/demo/turn", headers=STREAMED, json={"message": "Find a tee"}
    )

    assert list(map(json.loads, response.text.splitlines())) == [
        {"ack": POPPY_ACK},
        {
            "error": "The merchant is temporarily unavailable. Please try again.",
            "status": 503,
        },
    ]


@pytest.mark.parametrize(
    ("accepted", "items"), [(False, ["prod_1"]), (True, ["prod_1", "prod_5"])]
)
def test_an_answer_to_a_bundle_offer_hands_poppy_the_checkout(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    accepted: bool,
    items: list[str],
) -> None:
    stub_agents(monkeypatch)
    poppy = demo.call_agent
    notices: list[dict[str, Any]] = []

    async def answers_the_offer(
        role: str, message: str, history: Any, *, facts: Any = None
    ) -> str:
        if role == "shopper_route" and facts.get("open_offer"):
            return RetailerChoice(
                asks_retailer=True, retailer=RETAILER, offer_accepted=accepted
            ).model_dump_json()
        if role == "shopper_notify":
            notices.append(facts)
        return await poppy(role, message, history, facts=facts)

    monkeypatch.setattr(
        "src.merchant.protocols.poppy.demo.call_agent", answers_the_offer
    )
    client.post("/poppy/demo/turn", headers=GATEWAY, json={"message": "Find a tee"})
    client.post("/poppy/demo/choose", headers=GATEWAY, json={"product_id": "prod_1"})
    shopper = shoppers.get(client.cookies.get(SHOPPER_COOKIE) or "")
    assert shopper is not None and shopper.offer is not None
    offer = shopper.offer

    reply = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Just the tee"}
    ).json()

    assert notices[-1]["offer"] == offer.summary
    assert notices[-1]["accepted"] is accepted
    # Merchant code chose the items; the reply stage only words the outcome.
    assert reply["merchant_reply"] == "Situation: checkout_ready"
    assert reply["checkout"] == items
    assert [card["id"] for card in reply["products"]] == items
    assert shopper.offer is None

    # An offer the merchant already closed starts no second checkout.
    shopper.offer = offer
    again = client.post(
        "/poppy/demo/turn", headers=GATEWAY, json={"message": "Just the tee"}
    ).json()
    assert again["merchant_reply"] == "Situation: offer_closed"
    assert again["checkout"] == []
