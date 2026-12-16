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

"""Server-side shopper adapter for the bundled Poppy demonstration."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import (
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session

from src.merchant.api.dependencies import verify_api_key
from src.merchant.db.database import get_session
from src.merchant.db.models import Product
from src.merchant.protocols.poppy.auth import (
    ASSERTION_TYPE,
    MEMBER_SCOPE,
    ORDER_SCOPE,
    SUPPORTED_SCOPES,
    VERSION,
    ExpiringRecords,
    credentials,
    digest,
)
from src.merchant.protocols.poppy.order_service import OPERATIONS_HEADER, OrderOperation
from src.merchant.protocols.poppy.routes import (
    AUTHORIZE_PATH,
    CONSENT_COOKIE,
    CONVERSATIONS_PATH,
    BundleOffer,
    DemoTurnObserver,
    HistoryItem,
    MerchantExchange,
    ProductCard,
    Turn,
    call_agent,
    demo_turn_observer,
    merchant_brand,
    money_facts,
    products_for,
    trace_session,
)

# What Poppy's own model stages return.


class RetailerChoice(BaseModel):
    """The retailer Poppy's request is for, grounded in the user's own words."""

    # False for thanks and small talk: Poppy replies itself, and the retailer isn't
    # sent its last request again.
    asks_retailer: bool
    retailer: str | None = Field(default=None, min_length=1, max_length=150)
    mentioned_as: str | None = Field(default=None, max_length=150)
    unreachable_store: str | None = Field(default=None, max_length=150)
    offer_accepted: bool | None = None


class ShopperDecision(BaseModel):
    """Poppy's request to the chosen retailer and its acknowledgement to the user."""

    message: str = Field(min_length=1, max_length=1500)
    ack: str = Field(min_length=1, max_length=300)


class ShopperNotice(BaseModel):
    message: str = Field(min_length=1, max_length=600)


class PoppyReply(BaseModel):
    reply: str = Field(min_length=1, max_length=700)


router = APIRouter(prefix="/poppy/demo", dependencies=[Depends(verify_api_key)])
SHOPPER_COOKIE = "poppy_shopper"
SHOPPER_LIFETIME = 7200
POPPY_EXTENSIONS = f'{OPERATIONS_HEADER}, "ucp";v="1"'
logger = logging.getLogger(__name__)
ActivitySnapshot = tuple[MerchantExchange, ...]
ActivitySubscriber = asyncio.Queue[ActivitySnapshot | None]


class MerchantCall(BaseModel):
    id: str
    method: str
    path: str
    status: int
    timestamp: str
    duration_ms: int


type StepKind = Literal[
    "discovery", "conversation", "sign_in", "proposal", "order_change", "checkout"
]
# done: completed; waiting: needs the shopper; declined: merchant said no; failed: error
type StepStatus = Literal["done", "waiting", "declined", "failed"]


class TraceStep(BaseModel):
    """One merchant-side protocol step, with the HTTP calls that carried it."""

    id: str
    kind: StepKind
    title: str
    detail: str | None = None
    status: StepStatus
    timestamp: str
    duration_ms: int
    requests: list[MerchantCall]
    # The merchant agent's tool calls behind this step.
    tools: list[str] = Field(default_factory=list[str])


_INTENT_LABELS = {
    "search": "Product search",
    "offers": "Pricing question",
    "order_status": "Order lookup",
    "return": "Return request",
    "exchange": "Exchange request",
    "question": "Store question",
    "support": "Support request",
    "order_service": "Order approval",
    "purchase": "Product chosen",
}
# Situation the merchant decided -> (headline, status shown in the timeline)
_SITUATIONS: dict[str, tuple[str, StepStatus]] = {
    "products_found": ("Catalog results returned", "done"),
    "no_products": ("No catalog match", "done"),
    "answered": ("Answered", "done"),
    "sign_in_required": ("Sign-in required", "waiting"),
    "not_eligible": ("Not eligible under the return policy", "declined"),
    "handoff_requested": ("Support case opened", "waiting"),
    "proposal_ready": ("Terms proposed, awaiting approval", "waiting"),
    "bundle_offered": ("Bundle offered", "done"),
    "checkout_ready": ("Checkout handed to Poppy", "done"),
    "change_recorded": ("Approval verified, change recorded", "done"),
    "approval_not_from_user": ("Approval refused: shopper must approve", "declined"),
    "approval_stale": ("Approval no longer valid", "declined"),
    "change_unavailable": ("Change no longer available", "declined"),
}


@dataclass
class DemoShopper:
    sid: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    user: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    token: str | None = None
    refresh_token: str | None = None
    conversation: str | None = None
    cursor: str | None = None
    history: list[HistoryItem] = field(default_factory=list[HistoryItem])
    products: list[str] = field(default_factory=list[str])
    sign_in_scope: str | None = None
    operation: OrderOperation | None = None
    operation_reply: str | None = None
    approval: ApprovalAttempt | None = None
    # The retailer's bundle offer the user hasn't answered.
    offer: BundleOffer | None = None
    # The retailer the user chose for this chat, and what its poppy.json said.
    retailer_entry: DirectoryEntry | None = None
    retailer: Retailer | None = None
    # The latest message Poppy sent to the retailer, for follow-ups after sign-in.
    last_request: str | None = None
    resume_failed: bool = False
    retired: bool = False
    # HTTP calls not yet attributed to a step, and the readable merchant timeline.
    pending_calls: list[MerchantCall] = field(default_factory=list[MerchantCall])
    steps: deque[TraceStep] = field(default_factory=lambda: deque[TraceStep](maxlen=60))
    exchanges: deque[MerchantExchange] = field(
        default_factory=lambda: deque[MerchantExchange](maxlen=30)
    )
    activity_subscribers: set[ActivitySubscriber] = field(
        default_factory=set[ActivitySubscriber]
    )
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def remember(self, *items: HistoryItem) -> None:
        """Keep the most recent turns Poppy uses as conversation context."""
        self.history = [*self.history, *items][-8:]

    def record_step(
        self,
        kind: StepKind,
        title: str,
        detail: str | None = None,
        status: StepStatus = "done",
        tools: Iterable[str] = (),
    ) -> None:
        requests, self.pending_calls = self.pending_calls[-20:], []
        self.steps.append(
            TraceStep(
                id=secrets.token_urlsafe(12),
                kind=kind,
                title=title,
                detail=detail,
                status=status,
                timestamp=datetime.now(UTC).isoformat(),
                duration_ms=sum(call.duration_ms for call in requests),
                requests=requests,
                tools=list(tools),
            )
        )

    def publish_exchange(self, exchange: MerchantExchange) -> None:
        if self.exchanges and self.exchanges[-1].id == exchange.id:
            self.exchanges[-1] = exchange
        else:
            self.exchanges.append(exchange)
        snapshot = tuple(self.exchanges)
        for subscriber in tuple(self.activity_subscribers):
            if subscriber.full():
                self.close_activity(subscriber)
            else:
                subscriber.put_nowait(snapshot)

    def close_activity(self, subscriber: ActivitySubscriber) -> None:
        self.activity_subscribers.discard(subscriber)
        while not subscriber.empty():
            subscriber.get_nowait()
        subscriber.put_nowait(None)


@dataclass(frozen=True)
class LoginAttempt:
    shopper_key: str
    verifier: str
    token_path: str
    scopes: frozenset[str]
    resume_cursor: str | None


shoppers: ExpiringRecords[DemoShopper] = ExpiringRecords(SHOPPER_LIFETIME)
login_states: ExpiringRecords[LoginAttempt] = ExpiringRecords(300)


def _shopper(request: Request) -> tuple[str, DemoShopper]:
    key = request.cookies.get(SHOPPER_COOKIE, "")
    existing = shoppers.get(key)
    if existing:
        return key, existing
    return _new_shopper()


def _new_shopper() -> tuple[str, DemoShopper]:
    key = secrets.token_urlsafe(32)
    shopper = DemoShopper()
    shoppers.put(key, shopper)
    return key, shopper


def _no_store(content: object) -> JSONResponse:
    return JSONResponse(content, headers={"Cache-Control": "no-store"})


def _cookie(response: Response, request: Request, key: str) -> None:
    if request.cookies.get(SHOPPER_COOKIE) == key:
        return
    response.set_cookie(
        SHOPPER_COOKIE,
        key,
        max_age=SHOPPER_LIFETIME,
        httponly=True,
        secure=credentials().ui_origin.startswith("https://"),
        samesite="lax",
    )


def _merchant(request: Request, shopper: DemoShopper) -> httpx.AsyncClient:
    if shopper.retired:
        raise HTTPException(409, "The Poppy session was reset")
    # Poppy's model calls in this request join the shopper's Phoenix session.
    trace_session(f"shopper:{shopper.user}")

    async def start_call(outbound: httpx.Request) -> None:
        outbound.extensions["poppy_started_at"] = time.monotonic()

    async def record_call(response: httpx.Response) -> None:
        path = response.request.url.path
        if path.startswith(f"{CONVERSATIONS_PATH}/"):
            endpoint = "events" if path.endswith("/events") else "messages"
            path = f"{CONVERSATIONS_PATH}/{{id}}/{endpoint}"
        started_at = response.request.extensions["poppy_started_at"]
        shopper.pending_calls.append(
            MerchantCall(
                id=response.headers.get("X-Request-Id") or secrets.token_urlsafe(12),
                method=response.request.method,
                path=path,
                status=response.status_code,
                timestamp=datetime.now(UTC).isoformat(),
                duration_ms=round((time.monotonic() - started_at) * 1000),
            )
        )

    # The bundled retailer is fixed. Dispatch through the HTTP routes and
    # middleware without exposing a second network listener in Docker.
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=request.app, raise_app_exceptions=False),
        base_url=credentials().issuer,
        follow_redirects=False,
        event_hooks={"request": [start_call], "response": [record_call]},
    )


class ProtocolEntry(BaseModel):
    type: str
    endpoint: str


class AgentDiscovery(BaseModel):
    protocols: list[ProtocolEntry]


class ExtensionVersion(BaseModel):
    version: str


class DiscoveryAuth(BaseModel):
    scopes: dict[str, str] = Field(default_factory=dict[str, str])


class MerchantDiscovery(BaseModel):
    protocol_version: str
    organization: dict[str, str]
    auth: DiscoveryAuth = Field(default_factory=DiscoveryAuth)
    agent: AgentDiscovery
    extensions: dict[str, list[ExtensionVersion]]


@dataclass(frozen=True)
class DirectoryEntry:
    """A retailer in Poppy's directory: the name users know it by and its domain."""

    name: str
    domain: str


def _directory() -> tuple[DirectoryEntry, ...]:
    """The retailers Poppy can reach. The demo bundles one, served by this app."""
    brand = merchant_brand()
    return (DirectoryEntry(brand["name"], brand["domain"]),)


@dataclass(frozen=True)
class Retailer:
    """What Poppy learned about the retailer from its poppy.json."""

    name: str
    scopes: dict[str, str]


async def _retailer(merchant: httpx.AsyncClient, shopper: DemoShopper) -> Retailer:
    if shopper.retailer_entry is None:
        # Poppy only contacts a retailer the user chose.
        raise HTTPException(409, "No retailer has been chosen for this chat")
    if shopper.retailer is None:
        shopper.retailer = await _discover_retailer(merchant, shopper.retailer_entry)
        shopper.record_step(
            "discovery",
            f"Poppy discovered {shopper.retailer.name}",
            f"Read poppy.json: PAP {VERSION}, Operations v3 approvals, UCP checkout, "
            f"and {len(shopper.retailer.scopes)} account permissions.",
        )
    return shopper.retailer


async def _discover_retailer(
    merchant: httpx.AsyncClient, entry: DirectoryEntry
) -> Retailer:
    result = await merchant.get("/.well-known/poppy.json")
    result.raise_for_status()
    document = MerchantDiscovery.model_validate_json(result.content)
    auth = credentials()
    expected = f"{auth.issuer}{CONVERSATIONS_PATH}"
    if (
        document.protocol_version != VERSION
        or document.organization.get("domain") != entry.domain
        or urlsplit(auth.issuer).netloc != entry.domain
        or not any(
            entry.version == "3" for entry in document.extensions.get("operations", [])
        )
        or not any(
            entry.type == "poppy" and entry.endpoint == expected
            for entry in document.agent.protocols
        )
    ):
        raise HTTPException(502, "Merchant discovery did not match the demo retailer")
    return Retailer(
        document.organization.get("name") or entry.name,
        document.auth.scopes,
    )


class IssuerMetadata(BaseModel):
    issuer: str
    protected_resources: list[str]
    authorization_endpoint: str
    token_endpoint: str


class ResourceMetadata(BaseModel):
    resource: str
    authorization_servers: list[str]


async def _discover_oauth(merchant: httpx.AsyncClient) -> IssuerMetadata:
    resource_response, issuer_response = await asyncio.gather(
        merchant.get("/.well-known/oauth-protected-resource"),
        merchant.get("/.well-known/oauth-authorization-server"),
    )
    resource_response.raise_for_status()
    issuer_response.raise_for_status()
    resource = ResourceMetadata.model_validate_json(resource_response.content)
    metadata = IssuerMetadata.model_validate_json(issuer_response.content)
    trusted = credentials().issuer
    if (
        resource.resource != trusted
        or resource.authorization_servers != [trusted]
        or metadata.issuer != trusted
        or trusted not in metadata.protected_resources
        or not all(
            url.startswith(trusted + "/")
            for url in (metadata.authorization_endpoint, metadata.token_endpoint)
        )
    ):
        raise HTTPException(
            502, "Merchant sign-in metadata did not match the demo retailer"
        )
    return metadata


class Grant(BaseModel):
    access_token: str
    token_type: str
    scope: str
    refresh_token: str | None = None


async def _request_token(
    merchant: httpx.AsyncClient, path: str, **params: str
) -> Grant:
    auth = credentials()
    result = await merchant.post(
        path,
        data={
            "client_id": auth.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": auth.client_assertion(),
            **params,
        },
    )
    result.raise_for_status()
    grant = Grant.model_validate_json(result.content)
    scopes = frozenset(grant.scope.split())
    if grant.token_type != "Bearer" or not scopes or not scopes <= SUPPORTED_SCOPES:
        raise HTTPException(502, "The merchant did not return a valid account grant")
    return grant


async def _active_token(
    merchant: httpx.AsyncClient, shopper: DemoShopper
) -> str | None:
    if credentials().token_scopes(shopper.token):
        return shopper.token
    shopper.token = None
    if shopper.refresh_token:
        try:
            metadata = await _discover_oauth(merchant)
            grant = await _request_token(
                merchant,
                urlsplit(metadata.token_endpoint).path,
                grant_type="refresh_token",
                refresh_token=shopper.refresh_token,
            )
            shopper.token = grant.access_token
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 400:
                raise
            shopper.refresh_token = None
    return shopper.token


async def _prepare_sign_in(
    merchant: httpx.AsyncClient, key: str, shopper: DemoShopper, scope: str
) -> tuple[str, str, LoginAttempt]:
    auth = credentials()
    metadata = await _discover_oauth(merchant)
    active = await _active_token(merchant, shopper)
    scopes = auth.token_scopes(active) | {scope}
    resume_cursor = (
        shopper.cursor if shopper.sign_in_scope == scope == ORDER_SCOPE else None
    )
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    attempt = LoginAttempt(
        key, verifier, urlsplit(metadata.token_endpoint).path, scopes, resume_cursor
    )
    query = urlencode(
        {
            "response_type": "code",
            "client_id": auth.client_id,
            "redirect_uri": auth.callback,
            "scope": " ".join(sorted(scopes)),
            "state": state,
            "code_challenge": digest(verifier),
            "code_challenge_method": "S256",
            "prompt": "consent",
        }
    )
    return f"{metadata.authorization_endpoint}?{query}", state, attempt


def _revoke_grant(token: str | None, refresh_token: str | None) -> None:
    auth = credentials()
    if token:
        auth.access_tokens.take(digest(token))
    if refresh_token:
        auth.refresh_tokens.take(digest(refresh_token))


async def _finish_sign_in(
    merchant: httpx.AsyncClient, shopper: DemoShopper, attempt: LoginAttempt, code: str
) -> None:
    auth = credentials()
    grant = await _request_token(
        merchant,
        attempt.token_path,
        grant_type="authorization_code",
        code=code,
        code_verifier=attempt.verifier,
        redirect_uri=auth.callback,
    )
    if frozenset(grant.scope.split()) != attempt.scopes:
        _revoke_grant(grant.access_token, grant.refresh_token)
        raise HTTPException(
            502, "The account grant did not match the approved permissions"
        )
    _revoke_grant(shopper.token, shopper.refresh_token)
    shopper.token, shopper.refresh_token = grant.access_token, grant.refresh_token
    scopes = shopper.retailer.scopes if shopper.retailer else {}
    shopper.record_step(
        "sign_in",
        "Shopper connected their account",
        "Granted: "
        + "; ".join(scopes.get(scope, scope) for scope in sorted(attempt.scopes)),
    )
    if shopper.sign_in_scope in attempt.scopes:
        shopper.sign_in_scope = None
    shopper.resume_failed = False
    if attempt.resume_cursor and shopper.cursor == attempt.resume_cursor:
        try:
            pending = shopper.last_request or "the user's order request"
            text = await _notify(
                shopper, pending, {"event": "signed_in", "pending_request": pending}
            )
            sent = await _send_message(
                merchant,
                shopper,
                grant.access_token,
                text,
                data={"resume_order_request": True},
            )
            reply = await _present(shopper, text, sent)
            shopper.operation_reply = reply.reply
            shopper.remember(HistoryItem(role="assistant", text=reply.reply))
        except HTTPException as exc:
            logger.warning(
                "Poppy order request could not resume after sign-in (%d)",
                exc.status_code,
            )
            shopper.operation_reply = None
            shopper.resume_failed = True


@router.get("/sign-in")
async def start_sign_in(
    request: Request, scope: str = MEMBER_SCOPE
) -> RedirectResponse:
    if scope not in SUPPORTED_SCOPES:
        raise HTTPException(400, "Unsupported account scope")
    key, shopper = _shopper(request)
    if shopper.retailer_entry is None:
        # Sign-in happens at the retailer the user chose, once it asks for it.
        raise HTTPException(409, "Choose a retailer before signing in")
    try:
        async with shopper.lock, _merchant(request, shopper) as merchant:
            location, state, attempt = await _prepare_sign_in(
                merchant, key, shopper, scope
            )
            login_states.put(state, attempt)
    except (httpx.HTTPError, ValidationError) as exc:
        raise HTTPException(502, "The merchant sign-in service is unavailable") from exc
    response = RedirectResponse(
        location,
        303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    _cookie(response, request, key)
    return response


@router.get("/callback")
async def callback(
    request: Request,
    state: str = "",
    iss: str = "",
    code: str = "",
    error: str = "",
) -> RedirectResponse:
    async def outcome() -> str:
        auth = credentials()
        if not state or iss != auth.issuer:
            return "error"
        attempt = login_states.get(state)
        key = request.cookies.get(SHOPPER_COOKIE, "")
        shopper = shoppers.get(key)
        if (
            not attempt
            or not shopper
            or not secrets.compare_digest(attempt.shopper_key, key)
        ):
            return "error"
        login_states.take(state)
        if error == "access_denied":
            shopper.record_step("sign_in", "Shopper declined sign-in", None, "declined")
            return "declined"
        if error or not code:
            return "error"
        try:
            async with shopper.lock, _merchant(request, shopper) as merchant:
                await _finish_sign_in(merchant, shopper, attempt, code)
        except (httpx.HTTPError, ValidationError, HTTPException):
            return "error"
        return "connected"

    return RedirectResponse(
        f"{credentials().ui_origin}/?poppy={await outcome()}",
        303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def _session_response(
    request: Request, db: Session, key: str, shopper: DemoShopper
) -> JSONResponse:
    scopes = credentials().token_scopes(shopper.token)
    payload: dict[str, object] = {
        "signed_in": bool(scopes),
        "retailers": [
            {"name": entry.name, "domain": entry.domain} for entry in _directory()
        ],
    }
    if shopper.retailer_entry:
        payload["merchant_name"] = shopper.retailer_entry.name
    if shopper.products:
        payload["products"] = [
            card.model_dump()
            for card in products_for(db, shopper.products, MEMBER_SCOPE in scopes)
        ]
    if shopper.sign_in_scope:
        payload["sign_in_scope"] = shopper.sign_in_scope
        if shopper.retailer:
            payload["sign_in_purpose"] = shopper.retailer.scopes.get(
                shopper.sign_in_scope
            )
    if shopper.resume_failed:
        payload["resume_failed"] = True
    if ORDER_SCOPE in scopes:
        if shopper.operation:
            payload["operation"] = shopper.operation.model_dump(mode="json")
        if shopper.operation_reply:
            payload["operation_reply"] = shopper.operation_reply
    response = _no_store(payload)
    _cookie(response, request, key)
    return response


@router.get("/session")
async def session(
    request: Request, db: Annotated[Session, Depends(get_session)]
) -> JSONResponse:
    key, shopper = _shopper(request)
    async with shopper.lock, _merchant(request, shopper) as merchant:
        await _active_token(merchant, shopper)
        return _session_response(request, db, key, shopper)


class ConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: str | None = None


@router.post("/consent")
async def consent_to_demo_account(
    request: Request, body: ConsentRequest, db: Annotated[Session, Depends(get_session)]
) -> JSONResponse:
    key = request.cookies.get(SHOPPER_COOKIE, "")
    shopper = shoppers.get(key)
    if not shopper:
        raise HTTPException(409, "There is no pending retailer consent request")
    async with shopper.lock, _merchant(request, shopper) as merchant:
        scope = body.scope or shopper.sign_in_scope
        if scope not in SUPPORTED_SCOPES or scope != shopper.sign_in_scope:
            # Permit refreshing the outcome when the original response did not reach the UI.
            if body.scope is not None and body.scope in credentials().token_scopes(
                shopper.token
            ):
                return _session_response(request, db, key, shopper)
            raise HTTPException(409, "There is no matching retailer consent request")
        auth = credentials()
        try:
            assert scope is not None
            location, state, attempt = await _prepare_sign_in(
                merchant, key, shopper, scope
            )
            if (
                urlsplit(location)._replace(query="").geturl()
                != f"{auth.issuer}{AUTHORIZE_PATH}"
            ):
                raise HTTPException(502, "Unexpected retailer authorization endpoint")
            # The user approved this retailer and scope in the inline UI; this completes
            # the standard consent flow for them with the bundled demo identity.
            authorize_result = await merchant.get(location)
            authorize_result.raise_for_status()
            nonce = authorize_result.cookies.get(CONSENT_COOKIE)
            if not nonce:
                raise HTTPException(502, "The retailer did not open a consent session")
            consent_result = await merchant.post(
                AUTHORIZE_PATH,
                headers={"Origin": auth.issuer},
                data={"nonce": nonce, "choice": "allow"},
            )
            target = httpx.URL(consent_result.headers.get("Location", ""))
            code = target.params.get("code")
            if (
                consent_result.status_code != 303
                or str(target.copy_with(query=None)) != auth.callback
                or target.params.get("iss") != auth.issuer
                or target.params.get("state") != state
                or code is None
                or target.params.get("error") is not None
            ):
                raise HTTPException(502, "Unexpected retailer consent response")
            await _finish_sign_in(merchant, shopper, attempt, code)
        except (httpx.HTTPError, ValidationError) as exc:
            raise HTTPException(
                502, "The merchant sign-in service is unavailable"
            ) from exc
        return _session_response(request, db, key, shopper)


@router.post("/reset")
async def reset(
    request: Request, db: Annotated[Session, Depends(get_session)]
) -> JSONResponse:
    key = request.cookies.get(SHOPPER_COOKIE, "")
    previous = shoppers.get(key)
    if previous:
        async with previous.lock:
            previous.retired = True
            shoppers.take(key)
            for subscriber in tuple(previous.activity_subscribers):
                previous.close_activity(subscriber)
            _revoke_grant(previous.token, previous.refresh_token)
            credentials().session_keys.take(previous.user)
    new_key, shopper = _new_shopper()
    return _session_response(request, db, new_key, shopper)


@router.get("/trace")
async def trace(request: Request) -> JSONResponse:
    shopper = shoppers.get(request.cookies.get(SHOPPER_COOKIE, ""))
    return _no_store(
        {"steps": [step.model_dump() for step in shopper.steps] if shopper else []}
    )


def _activity_payload(exchanges: Iterable[MerchantExchange]) -> dict[str, object]:
    return {"exchanges": [item.model_dump(mode="json") for item in exchanges]}


async def _activity_stream(key: str) -> AsyncIterator[str]:
    shopper = shoppers.get(key)
    if not shopper:
        yield 'data: {"exchanges":[]}\n\n'
        return

    subscriber = ActivitySubscriber(maxsize=16)
    shopper.activity_subscribers.add(subscriber)
    subscriber.put_nowait(tuple(shopper.exchanges))
    try:
        while shoppers.get(key) is shopper:
            try:
                snapshot = await asyncio.wait_for(subscriber.get(), timeout=15)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue
            if snapshot is None or shoppers.get(key) is not shopper:
                break
            yield f"data: {json.dumps(_activity_payload(snapshot))}\n\n"
    finally:
        shopper.activity_subscribers.discard(subscriber)


def _accepts(request: Request, media_type: str) -> bool:
    accepted = request.headers.get("Accept", "").split(",")
    return any(value.partition(";")[0].strip() == media_type for value in accepted)


@router.get("/activity", response_model=None)
async def activity(request: Request) -> Response:
    key = request.cookies.get(SHOPPER_COOKIE, "")
    headers = {"Cache-Control": "no-store", "Vary": "Accept"}
    if _accepts(request, "text/event-stream"):
        return StreamingResponse(
            _activity_stream(key),
            media_type="text/event-stream",
            headers={
                **headers,
                "Cache-Control": "no-store, no-transform",
                "X-Accel-Buffering": "no",
            },
        )
    shopper = shoppers.get(key)
    return JSONResponse(
        _activity_payload(shopper.exchanges if shopper else ()), headers=headers
    )


class ConversationCreated(BaseModel):
    conversation_id: str


class OperationReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,256}$")
    revision: str = Field(pattern=r"^[A-Za-z0-9_-]{1,256}$")


class OperationContent(BaseModel):
    operation: OrderOperation | None = None


class CompanyExtensions(BaseModel):
    operations: OperationContent | None = None


class ReplyData(BaseModel):
    products: list[ProductCard] = Field(default_factory=list[ProductCard])
    intent: str
    situation: str | None = None
    retrieval_mode: str | None = None
    order_change: dict[str, object] | None = None
    bundle: BundleOffer | None = None
    checkout: list[str] = Field(default_factory=list[str])


class CompanyMessage(BaseModel):
    text: str
    role: str
    data: ReplyData | None = None
    extensions: CompanyExtensions | None = None

    @property
    def operation(self) -> OrderOperation | None:
        operations = self.extensions.operations if self.extensions else None
        return operations.operation if operations else None


class ConversationEvent(BaseModel):
    type: str
    message: dict[str, object] | None = None
    scope: str | None = None


class ConversationEvents(BaseModel):
    events: list[ConversationEvent]
    cursor: str | None


class TurnReply(ReplyData):
    # Poppy's words to the user; merchant_reply is what the retailer's agent wrote.
    reply: str
    merchant_reply: str | None = None
    ack: str | None = None
    # The retailer this turn went to; absent when Poppy asked the user which one.
    merchant_name: str | None = None
    needs_sign_in: bool = False
    signed_in: bool
    sign_in_scope: str | None = None
    sign_in_purpose: str | None = None
    operation: OrderOperation | None = None


@dataclass
class ApprovalAttempt:
    reference: OperationReference
    approved_at: int
    cursor: str | None
    # Poppy writes the approval note once so a transport retry resends the same message.
    text: str
    # The retailer's answer, kept so a retry after a failed interpretation doesn't resend.
    sent: TurnReply | None = None
    reply: TurnReply | None = None


async def _present(
    shopper: DemoShopper, said: str, turn: TurnReply, chosen: str | None = None
) -> TurnReply:
    """Have Poppy interpret the retailer's reply for the user in its own words."""
    retailer = shopper.retailer
    assert retailer is not None
    facts: dict[str, object] = {
        "retailer": retailer.name,
        "retailer_message": turn.merchant_reply,
        "products": [card.name for card in turn.products],
        "signed_in": bool(credentials().token_scopes(shopper.token)),
    }
    sign_in_purpose = (
        retailer.scopes.get(turn.sign_in_scope) if turn.sign_in_scope else None
    )
    if turn.sign_in_scope:
        facts["sign_in"] = {"purpose": sign_in_purpose}
    if turn.operation:
        facts["proposal"] = {
            "summary": turn.operation.summary,
            "terms": money_facts(turn.operation.terms.model_dump(exclude_none=True)),
        }
    if turn.order_change:
        facts["order_change"] = money_facts(turn.order_change)
    if chosen:
        facts["chosen_product"] = chosen
    if turn.checkout:
        facts["checkout"] = [card.name for card in turn.products]
    if turn.bundle:
        facts["bundle"] = turn.bundle.summary
    presented = await _ask_poppy(
        PoppyReply, "shopper_present", said, shopper.history, facts
    )
    return turn.model_copy(
        update={"reply": presented.reply, "sign_in_purpose": sign_in_purpose}
    )


async def _notify(shopper: DemoShopper, said: str, facts: dict[str, object]) -> str:
    """Have Poppy tell the retailer's agent about something the user did."""
    retailer = shopper.retailer
    notice = await _ask_poppy(
        ShopperNotice,
        "shopper_notify",
        said,
        [],
        {"retailer": retailer.name if retailer else None, **facts},
    )
    return notice.message


def _agent_headers(
    shopper: DemoShopper, method: str, path: str, access: str | None
) -> dict[str, str]:
    """Poppy's signed session headers for one merchant request."""
    headers = credentials().session_headers(
        shopper.sid, shopper.user, method, path, access
    )
    headers["Poppy-Extensions"] = POPPY_EXTENSIONS
    return headers


async def _ask_poppy[M: BaseModel](
    model: type[M],
    role: str,
    said: str,
    history: list[HistoryItem],
    facts: dict[str, object],
) -> M:
    """Run one of Poppy's model stages and validate what it returns."""
    output = await call_agent(role, said, history, facts=facts)
    try:
        return model.model_validate_json(output)
    except ValidationError as exc:
        raise HTTPException(502, "The shopper agent returned an invalid reply") from exc


async def _send_message(
    merchant: httpx.AsyncClient,
    shopper: DemoShopper,
    access: str | None,
    text: str,
    *,
    data: dict[str, object] | None = None,
    approval: ApprovalAttempt | None = None,
) -> TurnReply:
    try:
        await _retailer(merchant, shopper)
        base = CONVERSATIONS_PATH
        path = (
            f"{base}/{shopper.conversation}/messages" if shopper.conversation else base
        )
        headers = _agent_headers(shopper, "POST", path, access)
        request_id = secrets.token_urlsafe(18)
        message: dict[str, object] = {
            "author": {"type": "agent"},
            "text": text,
            "as_of_cursor": shopper.cursor,
        }
        if data is not None:
            message["data"] = data
        if approval is not None:
            ref = approval.reference
            # The revision and original message stay identical across transport retries.
            request_id = digest(f"approval:{ref.operation_id}:{ref.revision}")
            message["as_of_cursor"] = approval.cursor
            message["extensions"] = {
                "operations": {
                    "approval": {
                        **ref.model_dump(),
                        "approver": "user",
                        "approved_at": approval.approved_at,
                        "input_type": "tap",
                    }
                }
            }
        # The observer crosses only the bundled shopper's in-process HTTP dispatch.
        context_token = demo_turn_observer.set(
            DemoTurnObserver(shopper.user, request_id, shopper.publish_exchange)
        )
        try:
            accepted = await merchant.post(
                path, headers=headers, json={"id": request_id, "message": message}
            )
        finally:
            demo_turn_observer.reset(context_token)
        accepted.raise_for_status()
        conversation = ConversationCreated.model_validate_json(
            accepted.content
        ).conversation_id
        events_path = f"{base}/{conversation}/events"
        read_headers = _agent_headers(shopper, "GET", events_path, access)
        result = await merchant.get(
            events_path,
            params={"cursor": shopper.cursor} if shopper.cursor else {},
            headers=read_headers,
        )
        result.raise_for_status()
        returned = ConversationEvents.model_validate_json(result.content)
        company_message = next(
            (
                event.message
                for event in reversed(returned.events)
                if event.message and event.message.get("role") == "company"
            ),
            None,
        )
        reply = (
            CompanyMessage.model_validate(company_message) if company_message else None
        )
    except httpx.HTTPStatusError as exc:
        unavailable = exc.response.status_code == 503
        shopper.record_step(
            "conversation",
            "Merchant agent unavailable" if unavailable else "Message rejected",
            f"HTTP {exc.response.status_code} while handling: {_clip(text)}",
            "failed",
        )
        if unavailable:
            raise HTTPException(
                503, "The merchant is temporarily unavailable. Please try again."
            ) from exc
        raise HTTPException(
            502, "The merchant conversation could not continue"
        ) from exc
    except (httpx.HTTPError, ValidationError) as exc:
        shopper.record_step(
            "conversation", "Invalid merchant response", _clip(text), "failed"
        )
        raise HTTPException(
            502, "The merchant returned an invalid conversation response"
        ) from exc

    if reply is None or reply.data is None:
        raise HTTPException(502, "The merchant did not return a reply")
    sign_in_scope = next(
        (
            event.scope
            for event in reversed(returned.events)
            if event.type == "authorization" and event.scope in SUPPORTED_SCOPES
        ),
        None,
    )
    shopper.conversation, shopper.cursor = conversation, returned.cursor
    shopper.products = [card.id for card in reply.data.products]
    shopper.sign_in_scope = sign_in_scope
    shopper.operation = reply.operation
    if reply.data.bundle or reply.data.checkout:
        shopper.offer = reply.data.bundle
    shopper.operation_reply = None
    shopper.last_request = text
    shopper.resume_failed = False
    tools = next((e.steps for e in shopper.exchanges if e.id == request_id), ())
    _record_conversation_step(shopper, reply, sign_in_scope, tools)
    return TurnReply(
        products=reply.data.products,
        intent=reply.data.intent,
        situation=reply.data.situation,
        retrieval_mode=reply.data.retrieval_mode,
        order_change=reply.data.order_change,
        bundle=reply.data.bundle,
        checkout=reply.data.checkout,
        reply=reply.text,
        merchant_reply=reply.text,
        merchant_name=shopper.retailer.name if shopper.retailer else None,
        needs_sign_in=sign_in_scope is not None,
        signed_in=access is not None,
        sign_in_scope=sign_in_scope,
        operation=reply.operation,
    )


async def _turn_steps(
    shopper: DemoShopper, request: Request, message: str
) -> AsyncIterator[dict[str, object]]:
    """Handle one user message. When Poppy writes to a retailer, its note to the user
    comes first, so the user sees it while the retailer works; the reply comes last."""
    async with shopper.lock, _merchant(request, shopper) as merchant:
        directory = _directory()
        reachable = [entry.name for entry in directory]
        route_facts: dict[str, object] = {"retailers": reachable}
        if shopper.retailer_entry:
            route_facts["current_retailer"] = shopper.retailer_entry.name
        if shopper.offer:
            route_facts["open_offer"] = shopper.offer.summary
        choice = await _ask_poppy(
            RetailerChoice, "shopper_route", message, shopper.history, route_facts
        )
        entry = (
            next((entry for entry in directory if entry.name == choice.retailer), None)
            if choice.asks_retailer
            else None
        )
        if entry is None:
            # Poppy answers the user itself: the message asks nothing of a retailer,
            # such as thanks, or names no store Poppy can reach. It asks which store
            # when a request needs one, instead of guessing. The chat keeps its
            # retailer for the next request.
            chat_facts: dict[str, object] = {"retailers": reachable}
            if shopper.retailer_entry:
                chat_facts["current_retailer"] = shopper.retailer_entry.name
            if choice.unreachable_store:
                chat_facts["unreachable_store"] = choice.unreachable_store
            # The model sees the user's side of the chat and only its own last reply,
            # named as such, so it answers anew instead of copying earlier replies.
            previous = next(
                (
                    item.text
                    for item in reversed(shopper.history)
                    if item.role == "assistant"
                ),
                None,
            )
            if previous:
                chat_facts["previous_reply"] = previous
            chat = await _ask_poppy(
                PoppyReply,
                "shopper_chat",
                message,
                [item for item in shopper.history if item.role == "user"],
                chat_facts,
            )
            reply = TurnReply(
                intent="poppy_chat",
                reply=chat.reply,
                signed_in=bool(credentials().token_scopes(shopper.token)),
            )
        else:
            if shopper.retailer_entry not in (None, entry):
                # Each retailer has its own session, sign-in, and conversation.
                raise HTTPException(409, "Reset the chat to switch retailers")
            shopper.retailer_entry = entry
            try:
                await _retailer(merchant, shopper)
            except (httpx.HTTPError, ValidationError, HTTPException) as exc:
                shopper.retailer_entry = None
                raise HTTPException(
                    502, "The retailer could not be discovered"
                ) from exc
            access = await _active_token(merchant, shopper)
            if choice.offer_accepted is not None and shopper.offer:
                # The answer to the retailer's offer travels as data, so the merchant's
                # code, not a model, decides what goes to checkout.
                facts: dict[str, object] = {
                    "event": "offer_answer",
                    "offer": shopper.offer.summary,
                    "accepted": choice.offer_accepted,
                }
                text = await _notify(shopper, message, facts)
                data: dict[str, object] = {"offer_accepted": choice.offer_accepted}
                sent = await _send_message(merchant, shopper, access, text, data=data)
                reply = await _present(shopper, message, sent)
            else:
                decision = await _ask_poppy(
                    ShopperDecision,
                    "shopper",
                    message,
                    shopper.history,
                    {"retailer": entry.name},
                )
                yield {"ack": decision.ack}
                sent = await _send_message(merchant, shopper, access, decision.message)
                reply = await _present(shopper, message, sent)
                reply.ack = decision.ack
        names = ", ".join(card.name for card in reply.products)
        shopper.remember(
            HistoryItem(role="user", text=message),
            HistoryItem(role="assistant", text=f"{reply.reply} {names}".strip()),
        )
    yield reply.model_dump(mode="json")


async def _json_lines(steps: AsyncIterator[dict[str, object]]) -> AsyncIterator[str]:
    """Each step as a line of JSON. The status code is sent before the first line, so a
    later failure becomes an error line."""
    try:
        async for step in steps:
            yield json.dumps(step) + "\n"
    except HTTPException as exc:
        yield json.dumps({"error": exc.detail, "status": exc.status_code}) + "\n"


@router.post("/turn", response_model=None)
async def turn(body: Turn, request: Request) -> Response:
    key, shopper = _shopper(request)
    steps = _turn_steps(shopper, request, body.message)
    if _accepts(request, "application/x-ndjson"):
        response: Response = StreamingResponse(
            _json_lines(steps),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "Vary": "Accept"},
        )
    else:
        response = _no_store([step async for step in steps][-1])
    _cookie(response, request, key)
    return response


class ProductChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


@router.post("/choose")
async def choose(
    body: ProductChoice,
    request: Request,
    db: Annotated[Session, Depends(get_session)],
) -> JSONResponse:
    """Tell the retailer which product the user chose, so it can offer a bundle."""
    shopper = shoppers.get(request.cookies.get(SHOPPER_COOKIE, ""))
    if not shopper:
        raise HTTPException(401, "Start a Poppy shopping session first")
    async with shopper.lock, _merchant(request, shopper) as merchant:
        product = db.get(Product, body.product_id)
        if product is None or product.id not in shopper.products:
            raise HTTPException(409, "Choose a product the retailer showed")
        text = await _notify(
            shopper, product.name, {"event": "chose_product", "product": product.name}
        )
        sent = await _send_message(
            merchant,
            shopper,
            await _active_token(merchant, shopper),
            text,
            data={"chosen_product": product.id},
        )
        reply = await _present(shopper, text, sent, product.name)
        shopper.remember(HistoryItem(role="assistant", text=reply.reply))
    return _no_store(reply.model_dump(mode="json"))


@router.post("/approval")
async def approve(body: OperationReference, request: Request) -> JSONResponse:
    shopper = shoppers.get(request.cookies.get(SHOPPER_COOKIE, ""))
    if not shopper:
        raise HTTPException(401, "Connect your retailer account to approve")
    async with shopper.lock, _merchant(request, shopper) as merchant:
        access = await _active_token(merchant, shopper)
        if ORDER_SCOPE not in credentials().token_scopes(access):
            raise HTTPException(403, "Order service permission is required")
        attempt = shopper.approval
        if attempt and attempt.reference == body and attempt.reply:
            return _no_store(attempt.reply.model_dump(mode="json"))
        resumed = attempt if attempt and attempt.reference == body else None
        if resumed and resumed.sent:
            return await _present_approval(shopper, resumed, resumed.sent)
        offered = shopper.operation
        if not offered or (offered.operation_id, offered.revision) != (
            body.operation_id,
            body.revision,
        ):
            raise HTTPException(
                409,
                "These terms are no longer available. Review the merchant's latest offer.",
            )
        if not attempt or attempt.reference != body:
            text = await _notify(
                shopper,
                offered.summary,
                {
                    "event": "approved",
                    "proposal": {
                        "summary": offered.summary,
                        "action": offered.terms.action,
                    },
                },
            )
            attempt = ApprovalAttempt(body, int(time.time()), shopper.cursor, text)
            shopper.approval = attempt
        attempt.sent = await _send_message(
            merchant, shopper, access, attempt.text, approval=attempt
        )
        return await _present_approval(shopper, attempt, attempt.sent)


async def _present_approval(
    shopper: DemoShopper, attempt: ApprovalAttempt, sent: TurnReply
) -> JSONResponse:
    reply = await _present(shopper, attempt.text, sent)
    shopper.remember(HistoryItem(role="assistant", text=reply.reply))
    attempt.reply = reply
    return _no_store(reply.model_dump(mode="json"))


@router.post("/checkout")
async def checkout(request: Request) -> Response:
    key = request.cookies.get(SHOPPER_COOKIE, "")
    shopper = shoppers.get(key)
    if not shopper:
        raise HTTPException(
            401, "Start a Poppy shopping session before opening checkout"
        )
    auth = credentials()
    async with shopper.lock, _merchant(request, shopper) as merchant:
        active = await _active_token(merchant, shopper)
        headers = _agent_headers(shopper, "POST", "/a2a", active)
        headers["UCP-Agent"] = f'profile="{auth.platform_url}"'
        for name in (
            "content-type",
            "api-version",
            "x-a2a-extensions",
            "idempotency-key",
        ):
            if value := request.headers.get(name):
                headers[name] = value
        await _check_ucp_discovery(merchant)
        body = await request.body()
        response = await merchant.post("/a2a", content=body, headers=headers)
        action = _checkout_action(body)
        shopper.record_step(
            "checkout",
            f"UCP checkout: {action.replace('_', ' ')}" if action else "UCP checkout",
            "Same Poppy session and account, over A2A. Details in the UCP tab.",
            "done" if response.is_success else "failed",
        )
    return Response(
        response.content,
        response.status_code,
        headers={
            "Content-Type": response.headers.get("Content-Type", "application/json"),
            "Cache-Control": "no-store",
        },
    )


async def _check_ucp_discovery(merchant: httpx.AsyncClient) -> None:
    document = await merchant.get("/.well-known/ucp")
    if document.status_code != 200:
        raise HTTPException(502, "UCP checkout is unavailable")
    metadata = document.json().get("ucp", {})
    if "dev.ucp.shopping.checkout" not in metadata.get("capabilities", {}):
        raise HTTPException(502, "The retailer did not advertise UCP checkout")


def _dollars(cents: int) -> str:
    return f"${cents / 100:.2f}"


def _clip(text: str, limit: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _change_detail(change: dict[str, object]) -> str:
    size = change.get("original_size")
    item = (
        f"{change.get('item_name')} ({size})" if size else str(change.get("item_name"))
    )
    terms = money_facts(change)
    if change.get("action") == "exchange":
        outcome = f"size {change.get('replacement_size')}"
        return f"{item} → {outcome} · order {change.get('order_id')}"
    return f"{item} · refund {terms.get('refund')} · order {change.get('order_id')}"


def _record_conversation_step(
    shopper: DemoShopper,
    reply: CompanyMessage,
    sign_in_scope: str | None,
    tools: Iterable[str],
) -> None:
    """Summarize what the merchant decided for this message in plain language."""
    data = reply.data
    assert data is not None
    intent = _INTENT_LABELS.get(data.intent, data.intent.replace("_", " ").title())
    headline, status = _SITUATIONS.get(
        data.situation or "", ("Replied to Poppy", "done")
    )
    kind: StepKind = "conversation"
    detail: str | None = f"“{_clip(reply.text)}”"
    if data.situation in {"products_found", "no_products"}:
        names = [card.name for card in data.products]
        headline = f"{len(names)} product{'s' if len(names) != 1 else ''} matched"
        detail = ", ".join(names) or detail
        if data.retrieval_mode == "catalog_text":
            detail = f"{detail} (exact text match; semantic search unavailable)"
    if sign_in_scope:
        kind = "sign_in"
        purpose = (
            shopper.retailer.scopes.get(sign_in_scope) if shopper.retailer else None
        )
        if data.situation != "sign_in_required":
            headline = f"{headline}; sign-in offered"
        detail = f"Needs access to: {purpose or sign_in_scope}"
    if reply.operation:
        kind, headline, status = "proposal", _SITUATIONS["proposal_ready"][0], "waiting"
        detail = reply.operation.summary
    if data.checkout:
        detail = ", ".join(card.name for card in data.products)
    if data.bundle:
        names = {card.id: card.name for card in data.products}
        detail = (
            f"{names.get(data.bundle.paired_id)} at "
            f"{_dollars(data.bundle.bundle_price)} with the "
            f"{names.get(data.bundle.product_id)}"
        )
    if data.order_change:
        kind, status = "order_change", "done"
        detail = _change_detail(data.order_change)
    shopper.record_step(kind, f"{intent} · {headline}", detail, status, tools)


def _checkout_action(body: bytes) -> str | None:
    """Name the UCP action a checkout request carries, for the timeline."""
    try:
        parts: list[dict[str, Any]] = json.loads(body)["params"]["message"]["parts"]
        for part in parts:
            data: dict[str, Any] = part.get("data") or {}
            if isinstance(action := data.get("action"), str):
                return action
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None
