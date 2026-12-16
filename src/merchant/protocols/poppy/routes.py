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

"""PAP discovery, Direct Sign-In and the merchant conversation boundary."""

import asyncio
import html
import logging
import secrets
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal, cast
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel import Session, col, select

from src.merchant.config import get_settings
from src.merchant.db.database import get_session
from src.merchant.db.models import Product
from src.merchant.domain.checkout.bundles import PAIRINGS, bundle_terms
from src.merchant.domain.checkout.calculations import member_price
from src.merchant.protocols.poppy.auth import (
    MEMBER_SCOPE,
    ORDER_SCOPE,
    SUPPORTED_SCOPES,
    TOKEN_LIFETIME,
    VERSION,
    ClientSession,
    ExpiringRecords,
    SignInRequest,
    TokenRequest,
    credentials,
    digest,
)
from src.merchant.protocols.poppy.order_service import (
    OrderApproval,
    OrderChange,
    OrderOperation,
    backoffice,
    fulfill,
    offer,
    requote,
    uses_operations,
)

router = APIRouter()
CONVERSATIONS_PATH = "/poppy/conversations"
AUTHORIZE_PATH = "/poppy/oauth/authorize"
TOKEN_PATH = "/poppy/oauth/token"
CONSENT_COOKIE = "poppy_consent"
MERCHANT_NAME = "Larkfield Supply Co."
logger = logging.getLogger(__name__)


def merchant_brand() -> dict[str, str]:
    return {"name": MERCHANT_NAME, "domain": urlsplit(credentials().issuer).netloc}


@router.get("/.well-known/poppy.json")
def discovery() -> dict[str, object]:
    issuer = credentials().issuer
    return {
        "protocol_version": VERSION,
        "organization": merchant_brand(),
        "auth": {
            "issuer": issuer,
            "scopes": {
                MEMBER_SCOPE: "Check out with demo member pricing. Guest checkout is available.",
                ORDER_SCOPE: "Find your demo order and request returns or size exchanges you approve.",
            },
        },
        "agent": {
            "protocols": [
                {
                    "type": "poppy",
                    "endpoint": f"{issuer}{CONVERSATIONS_PATH}",
                    "description": "Shop for apparel, ask about store policies, or request returns and exchanges on your orders.",
                }
            ]
        },
        "extensions": {"ucp": [{"version": "1"}], "operations": [{"version": "3"}]},
    }


@router.get("/.well-known/oauth-protected-resource")
def resource_metadata() -> dict[str, object]:
    issuer = credentials().issuer
    return {
        "resource": issuer,
        "authorization_servers": [issuer],
        "scopes_supported": sorted(SUPPORTED_SCOPES),
    }


@router.get("/.well-known/oauth-authorization-server")
def issuer_metadata() -> dict[str, object]:
    issuer = credentials().issuer
    return {
        "issuer": issuer,
        "protected_resources": [issuer],
        "authorization_endpoint": f"{issuer}{AUTHORIZE_PATH}",
        "token_endpoint": f"{issuer}{TOKEN_PATH}",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["private_key_jwt"],
        "token_endpoint_auth_signing_alg_values_supported": ["ES256"],
        "authorization_response_iss_parameter_supported": True,
        "scopes_supported": sorted(SUPPORTED_SCOPES),
    }


@router.get("/poppy/agent.json")
def agent_metadata() -> dict[str, object]:
    return credentials().client_metadata


@router.get("/poppy/jwks.json")
def agent_jwks() -> dict[str, object]:
    return credentials().jwks


@router.get("/poppy/platform")
def platform_profile() -> dict[str, object]:
    version = get_settings().ucp_version
    return {
        "ucp": {
            "version": version,
            "capabilities": {
                "dev.ucp.shopping.checkout": [{"version": version}],
                "dev.ucp.shopping.fulfillment": [{"version": version}],
                "dev.ucp.shopping.discount": [{"version": version}],
            },
        },
        "keys": credentials().jwks["keys"],
    }


_CONSENT_STYLE = """
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;
padding:24px;background:#f0f2ed;color:#192118;font:16px system-ui,sans-serif}
main{width:min(100%,470px);background:#fff;border:1px solid #d7ddd3;border-radius:20px;
overflow:hidden;box-shadow:0 18px 55px #19211815}
header{padding:22px 30px;background:#192b21;color:#fff;font-weight:675;display:flex;
align-items:center;gap:12px}.mark{display:grid;place-items:center;width:36px;height:36px;
border-radius:9px;background:#dbf4cd;color:#192b21}
section{padding:28px 30px 30px}h1{font-size:26px;line-height:1.2;margin:10px 0 14px}
p{line-height:1.55;margin:0 0 16px}.muted{color:#4c5a4c;font-size:14px}
.account{border:1px solid #dde4d9;border-radius:12px;padding:12px 14px;margin-bottom:16px}
form{display:flex;gap:10px}button{font:inherit;font-weight:650;padding:11px 15px;
border:1px solid #b5c2b2;border-radius:10px;background:#fff;color:#192118;cursor:pointer}
button.primary{flex:1;background:#254b33;color:#fff;border-color:#254b33}button:focus-visible{
outline:3px solid #529960;outline-offset:2px}
"""


@router.get(AUTHORIZE_PATH)
async def authorize(params: Annotated[SignInRequest, Query()]) -> HTMLResponse:
    auth = credentials()
    try:
        auth.validate_authorization(params)
    except ValueError as exc:
        raise HTTPException(400, "Invalid authorization request") from exc
    nonce = secrets.token_urlsafe(24)
    auth.consent.put(nonce, params)
    domain = html.escape(merchant_brand()["domain"])
    client = html.escape(urlsplit(auth.client_id).netloc)
    scopes = params.scope.split()
    order_access = ORDER_SCOPE in scopes
    title = (
        "Sign in for order service" if order_access else "Sign in for member pricing"
    )
    permission = "view your demo order and request returns or exchanges you approve"
    if not order_access:
        permission = "check out with your Larkfield member offer"
    elif MEMBER_SCOPE in scopes:
        permission += " and check out with Larkfield member pricing"
    review = (
        "You’ll review the exact terms before Larkfield changes your order."
        if order_access
        else "You’ll review the final total before placing an order."
    )
    response = HTMLResponse(
        f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to Larkfield Supply Co.</title><style>{_CONSENT_STYLE}</style></head>
<body><main><header><span class="mark" aria-hidden="true">L</span>Larkfield Supply Co.</header>
<section><p class="muted">{domain}</p><h1>{title}</h1>
<p>Allow Poppy Shopper Agent ({client}) to {permission}.</p>
<div class="account"><strong>Larkfield demo member</strong><br>
<span class="muted">This demo account uses no personal credentials.</span></div>
<p class="muted">{review}</p>
<form method="post" action="{AUTHORIZE_PATH}"><input type="hidden" name="nonce" value="{nonce}">
<button class="primary" name="choice" value="allow">Use demo member account</button>
<button name="choice" value="deny">Cancel</button></form></section></main></body></html>""",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "strict-origin",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'unsafe-inline'; "
                f"form-action 'self' {auth.ui_origin}; frame-ancestors 'none'; base-uri 'none'"
            ),
        },
    )
    response.set_cookie(
        CONSENT_COOKIE,
        nonce,
        max_age=300,
        path=AUTHORIZE_PATH,
        httponly=True,
        secure=auth.issuer.startswith("https://"),
        samesite="lax",
    )
    return response


@router.post(AUTHORIZE_PATH)
async def consent(
    request: Request,
    nonce: Annotated[str, Form()],
    choice: Annotated[str, Form()],
) -> RedirectResponse:
    auth = credentials()
    if (
        choice not in {"allow", "deny"}
        or request.headers.get("Origin") != auth.issuer
        or not secrets.compare_digest(request.cookies.get(CONSENT_COOKIE, ""), nonce)
    ):
        raise HTTPException(400, "Invalid consent request")
    pending = auth.consent.take(nonce)
    if not pending:
        raise HTTPException(400, "This sign-in request has expired")
    fields = {"state": pending.state, "iss": auth.issuer}
    if choice == "allow":
        code = secrets.token_urlsafe(32)
        auth.codes.put(code, pending)
        fields["code"] = code
    else:
        fields["error"] = "access_denied"
    response = RedirectResponse(
        f"{pending.redirect_uri}?{urlencode(fields)}",
        303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )
    response.delete_cookie(CONSENT_COOKIE, path=AUTHORIZE_PATH)
    return response


@router.post(TOKEN_PATH)
async def token(request: Annotated[TokenRequest, Form()]) -> JSONResponse:
    auth = credentials()
    try:
        access_token, refresh_token, scope = auth.exchange(request)
    except (ValueError, jwt.PyJWTError):
        return JSONResponse(
            {"error": "invalid_grant"}, 400, headers={"Cache-Control": "no-store"}
        )
    payload: dict[str, object] = {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": TOKEN_LIFETIME,
        "scope": scope,
    }
    if refresh_token:
        payload["refresh_token"] = refresh_token
    return JSONResponse(
        payload, headers={"Cache-Control": "no-store", "Pragma": "no-cache"}
    )


async def verify_session(request: Request) -> ClientSession:
    try:
        return credentials().verify_session(request)
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, OverflowError) as exc:
        raise HTTPException(400, "invalid_session") from exc


class Turn(BaseModel):
    message: str = Field(min_length=1, max_length=1500, pattern=r"\S")


class HistoryItem(BaseModel):
    role: str
    text: str


class AgentStep(BaseModel):
    tool: str
    outcome: str


class AgentTurn(BaseModel):
    """The merchant agent's reply and what its tools found.

    Everything here except the reply comes from tool results, not the model's text.
    """

    model_config = ConfigDict(extra="forbid")

    reply: str = Field(min_length=1, max_length=1000)
    intent: str
    situation: str
    products: list[str] = Field(default_factory=list[str], max_length=12)
    retrieval_mode: Literal["semantic", "catalog_text"] | None = None
    max_price: int | None = None
    proposal: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,256}$")
    bundle: str | None = None
    sign_in: Literal["orders", "member"] | None = None
    case_id: str | None = None
    steps: list[AgentStep] = Field(default_factory=list[AgentStep])


class MerchantReply(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reply: str = Field(min_length=1, max_length=600)


class AgentEnvelope(BaseModel):
    value: str


# The Phoenix session for agent calls. Each side keeps its own: Poppy's is the
# shopper, and the merchant's is the PAP conversation.
agent_session: ContextVar[str | None] = ContextVar("poppy_agent_session", default=None)
# Roles served by the merchant's own agent service; the rest are Poppy's.
MERCHANT_ROLES = frozenset({"merchant", "merchant_reply"})


def trace_session(key: str) -> None:
    agent_session.set(digest(f"trace:{key}")[:22])


async def call_agent(
    role: str,
    message: str,
    history: list[HistoryItem],
    *,
    facts: dict[str, object] | None = None,
) -> str:
    settings = get_settings()
    url, timeout = (
        (settings.merchant_agent_url, settings.merchant_agent_timeout)
        if role in MERCHANT_ROLES
        else (settings.poppy_agent_url, settings.poppy_agent_timeout)
    )
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            session = agent_session.get()
            result = await client.post(
                f"{url.rstrip('/')}/generate",
                headers={"X-Session-Id": session} if session else None,
                json={
                    "input_message": TurnInput(
                        role=role, message=message, history=history[-8:], facts=facts
                    ).model_dump_json(exclude_none=True)
                },
            )
        result.raise_for_status()
        return AgentEnvelope.model_validate_json(result.content).value
    except (httpx.HTTPError, ValidationError) as exc:
        logger.warning("Poppy %s agent unavailable (%s)", role, type(exc).__name__)
        raise HTTPException(
            503, "The agent is temporarily unavailable. Please try again."
        ) from exc


class TurnInput(Turn):
    role: str
    history: list[HistoryItem]
    facts: dict[str, object] | None = None


class ProductCard(BaseModel):
    id: str
    name: str
    price: int
    member_price: int | None
    image_url: str | None
    sku: str
    stock_count: int


def products_for(
    db: Session, ids: list[str], is_member: bool, max_price: int | None = None
) -> list[ProductCard]:
    if not ids:
        return []
    products = db.exec(select(Product).where(col(Product.id).in_(ids))).all()
    by_id = {product.id: product for product in products}
    cards: list[ProductCard] = []
    for identifier in dict.fromkeys(ids):
        product = by_id.get(identifier)
        if not product or product.stock_count < 1:
            continue
        quote = (
            member_price(product.base_price, product.min_margin)
            if is_member
            else product.base_price
        )
        if max_price is not None and quote > max_price:
            continue
        cards.append(
            ProductCard(
                id=product.id,
                name=product.name,
                price=product.base_price,
                member_price=quote if quote < product.base_price else None,
                image_url=product.image_url,
                sku=product.sku,
                stock_count=product.stock_count,
            )
        )
    return cards[:5]


class BundleOffer(BaseModel):
    """The item that pairs with the shopper's choice, priced by the bundle rule."""

    product_id: str
    paired_id: str
    bundle_price: int
    discount_percent: int
    loyalty_points: int
    # The terms in words, built in code, for the agents to read.
    summary: str


def bundle_offer(item: Product, pair: Product, member: bool) -> BundleOffer:
    terms = bundle_terms(pair, member)
    savings = f"{terms['discount_percent']}% off"
    if points := terms["loyalty_points"]:
        savings += f", with {points:,} of your loyalty points applied"
    return BundleOffer(
        product_id=item.id,
        paired_id=pair.id,
        **terms,
        summary=f"{pair.name} for ${terms['bundle_price'] / 100:.2f} instead of "
        f"${pair.base_price / 100:.2f} when bought with the {item.name} ({savings})",
    )


class AgentAuthor(BaseModel):
    type: str


class OperationsInput(BaseModel):
    approval: OrderApproval | None = None


class MessageExtensions(BaseModel):
    operations: OperationsInput | None = None


class MessageData(BaseModel):
    resume_order_request: bool = False
    chosen_product: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    # The shopper's answer to the open bundle offer: true adds the offered item.
    offer_accepted: bool | None = None


class PoppyMessage(BaseModel):
    author: AgentAuthor
    text: str = Field(min_length=1, max_length=1500, pattern=r"\S")
    as_of_cursor: str | None = None
    extensions: MessageExtensions | None = None
    data: MessageData | None = None


class MessageRequest(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,256}$")
    message: PoppyMessage


class MerchantExchange(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    request: str
    started_at: datetime
    status: Literal["working", "composing", "replied", "failed"] = "working"
    reply: str | None = None
    replied_at: datetime | None = None
    # The agent's tool calls for this message, such as "find_orders: 2 orders".
    steps: tuple[str, ...] = ()


@dataclass(frozen=True)
class DemoTurnObserver:
    user: str
    request_id: str
    publish: Callable[[MerchantExchange], None]


demo_turn_observer: ContextVar[DemoTurnObserver | None] = ContextVar(
    "poppy_demo_turn_observer", default=None
)


@dataclass
class Conversation:
    id: str
    # The PAP user (the session's subject) this conversation belongs to.
    user: str
    account: str | None = None
    history: list[HistoryItem] = field(default_factory=list[HistoryItem])
    events: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    operation: OrderOperation | None = None
    # The bundle offer waiting for the shopper's answer.
    bundle: BundleOffer | None = None
    # Recorded changes by (operation, revision), so a retried approval gets the same answer.
    changes: dict[tuple[str, str], OrderChange] = field(
        default_factory=dict[tuple[str, str], OrderChange]
    )
    # Approved changes whose writes started but haven't finished, by the same key.
    fulfilling: dict[tuple[str, str], OrderOperation] = field(
        default_factory=dict[tuple[str, str], OrderOperation]
    )
    order_event_ids: set[str] = field(default_factory=set[str])
    order_history_start: int | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass(frozen=True)
class AcceptedRequest:
    path: str
    message: PoppyMessage
    conversation: Conversation


conversations: ExpiringRecords[Conversation] = ExpiringRecords(7200)
requests: ExpiringRecords[AcceptedRequest] = ExpiringRecords(7200, 32768)


def _event(kind: str, **payload: object) -> dict[str, object]:
    return {
        "id": secrets.token_urlsafe(18),
        "type": kind,
        "created_at": datetime.now(UTC).isoformat(),
        **payload,
    }


def _owned_conversation(identifier: str, identity: ClientSession) -> Conversation:
    conversation = conversations.get(identifier)
    if not conversation or conversation.user != identity.user:
        raise HTTPException(404, "Conversation not found")
    if conversation.account and conversation.account != identity.account:
        raise HTTPException(401, "This conversation requires the connected account")
    return conversation


@dataclass
class TurnResult:
    """What the merchant decided for one turn, and the reply its agent wrote."""

    intent: str
    situation: str
    reply: str = ""
    details: dict[str, object] = field(default_factory=dict[str, object])
    cards: list[ProductCard] = field(default_factory=list[ProductCard])
    retrieval_mode: str | None = None
    scope: str | None = None
    operation: OrderOperation | None = None
    declined: dict[str, str] | None = None
    order_change: OrderChange | None = None
    order_access: bool = False
    steps: list[str] = field(default_factory=list[str])
    bundle: BundleOffer | None = None
    # Products the shopper decided to buy, for Poppy to open checkout with.
    checkout: list[str] = field(default_factory=list[str])


_SIGN_IN_SCOPES = {"orders": ORDER_SCOPE, "member": MEMBER_SCOPE}
_ORDER_INTENTS = {"order_status", "return", "exchange"}


async def _agent_turn(
    db: Session,
    client: httpx.AsyncClient,
    current: Conversation,
    identity: ClientSession,
    text: str,
    history: list[HistoryItem],
    chosen: str | None,
) -> TurnResult:
    """Let the merchant agent handle a message, then act only on what its tools found."""
    member = identity.account is not None and MEMBER_SCOPE in identity.scopes
    orders = ORDER_SCOPE in identity.scopes
    output = await call_agent(
        "merchant",
        text,
        history,
        facts={
            "retailer": MERCHANT_NAME,
            # Tools are bound to this customer; the model never sees the ID.
            "customer_id": identity.owner if orders else None,
            "access": {"orders": orders, "member": member},
            "chosen_product": chosen,
        },
    )
    turn = AgentTurn.model_validate_json(output)
    scope = _SIGN_IN_SCOPES.get(turn.sign_in or "")
    result = TurnResult(
        turn.intent,
        turn.situation,
        turn.reply,
        cards=products_for(db, turn.products, member, turn.max_price),
        retrieval_mode=turn.retrieval_mode,
        scope=scope if scope and scope not in identity.scopes else None,
        order_access=orders and turn.intent in _ORDER_INTENTS,
        steps=[f"{step.tool}: {step.outcome}" for step in turn.steps],
    )
    logger.info(
        "Poppy merchant agent intent=%s situation=%s tools=%s",
        turn.intent,
        turn.situation,
        [step.tool for step in turn.steps],
    )
    if turn.proposal:
        # The proposal's terms come from the returns service's record of the quote.
        operation = (
            await offer(client, turn.proposal, identity.owner) if orders else None
        )
        if operation is None:
            raise HTTPException(502, "The merchant agent proposed an unknown quote")
        result.operation, result.order_access = operation, True
        current.operation = operation
    if turn.bundle:
        item = db.get(Product, chosen) if chosen else None
        pair = db.get(Product, turn.bundle)
        if not item or PAIRINGS.get(item.id) != turn.bundle or pair is None:
            raise HTTPException(502, "The merchant agent offered an unknown bundle")
        result.cards = products_for(db, [item.id, pair.id], member)
        result.bundle = current.bundle = bundle_offer(item, pair, member)
    return result


def _offer_turn(
    db: Session,
    current: Conversation,
    identity: ClientSession,
    accepted: bool,
) -> TurnResult:
    """Hand Poppy the items of the offer the shopper answered; no model decides them."""
    offer = current.bundle
    if offer is None:
        return TurnResult("purchase", "offer_closed")
    items = [offer.product_id, offer.paired_id] if accepted else [offer.product_id]
    member = identity.account is not None and MEMBER_SCOPE in identity.scopes
    cards = products_for(db, items, member)
    current.bundle = None
    return TurnResult(
        "purchase",
        "checkout_ready",
        details={"items": [card.name for card in cards]},
        cards=cards,
        checkout=items,
    )


async def _approval_turn(
    client: httpx.AsyncClient,
    current: Conversation,
    identity: ClientSession,
    approval: OrderApproval,
) -> TurnResult:
    """Verify an approval in code and run the change; no model decides any of it."""
    if ORDER_SCOPE not in identity.scopes:
        return TurnResult("order_service", "sign_in_required", scope=ORDER_SCOPE)

    def decline(situation: str, **details: object) -> TurnResult:
        return TurnResult(
            "order_service",
            situation,
            details=details,
            declined={
                "operation_id": approval.operation_id,
                "revision": approval.revision,
            },
            order_access=True,
        )

    if approval.approver != "user":
        return decline("approval_not_from_user")

    reference = (approval.operation_id, approval.revision)
    change = current.changes.get(reference)
    if change is None:
        # A retried approval whose writes already started finishes them with the
        # same idempotency keys, even if the proposal has since expired.
        operation = current.fulfilling.get(reference) or current.operation
        if not operation or operation.operation_id != approval.operation_id:
            return decline("approval_stale")
        if reference not in current.fulfilling and (
            operation.revision != approval.revision
            or operation.expires_at <= datetime.now(UTC)
        ):
            renewed, reason = await requote(client, identity.owner, operation.terms)
            current.operation = renewed
            if renewed is None:
                return decline("not_eligible", reason=reason)
            terms = money_facts(renewed.terms.model_dump(exclude_none=True))
            return TurnResult(
                "order_service",
                "proposal_ready",
                details={"terms": terms},
                operation=renewed,
                order_access=True,
            )
        current.fulfilling[reference] = operation
        change = await fulfill(client, operation)
        del current.fulfilling[reference]
        current.operation = None
        if change is None:
            return decline("change_unavailable")
        current.changes[reference] = change
    return TurnResult(
        change.action,
        "change_recorded",
        details={"order_change": money_facts(change.model_dump(exclude_none=True))},
        order_change=change,
        order_access=True,
    )


def money_facts(values: dict[str, object]) -> dict[str, object]:
    """Give the reply stage formatted amounts so it never converts cents itself."""
    facts = dict(values)
    for name in ("refund", "price_difference"):
        amount = facts.get(name)
        if isinstance(amount, dict):
            money = cast(dict[str, object], amount)
            cents = money.get("amount")
            if isinstance(cents, int):
                facts[name] = f"${cents / 100:.2f} {money.get('currency', 'USD')}"
    facts.pop("item_id", None)
    return facts


async def _compose_reply(
    message: str, history: list[HistoryItem], result: TurnResult
) -> str:
    """Have the agent word an outcome that code already decided."""
    output = await call_agent(
        "merchant_reply",
        message,
        history,
        facts={
            "retailer": MERCHANT_NAME,
            "situation": result.situation,
            "details": result.details,
        },
    )
    return MerchantReply.model_validate_json(output).reply


def _extension_required() -> JSONResponse:
    return JSONResponse({"error": "extension_required", "extension": "operations"}, 403)


def _record_turn(
    current: Conversation, body: MessageRequest, result: TurnResult
) -> None:
    data: dict[str, object] = {
        "products": [card.model_dump() for card in result.cards],
        "intent": result.intent,
        "situation": result.situation,
        "retrieval_mode": result.retrieval_mode,
    }
    if result.order_change:
        data["order_change"] = result.order_change.model_dump(exclude_none=True)
    if result.bundle:
        data["bundle"] = result.bundle.model_dump()
    if result.checkout:
        data["checkout"] = result.checkout
    company_message: dict[str, object] = {
        "id": secrets.token_urlsafe(18),
        "role": "company",
        "author": {"type": "agent"},
        "as_of_request": body.id,
        "text": result.reply,
        "data": data,
    }
    if result.operation:
        company_message["extensions"] = {
            "operations": {
                "operation": result.operation.model_dump(mode="json", exclude_none=True)
            }
        }
    elif result.declined:
        company_message["extensions"] = {
            "operations": {"declined": {**result.declined, "reason": result.reply}}
        }
    user_message = body.message.model_dump(exclude_none=True)
    if result.scope == ORDER_SCOPE:
        user_message.pop("extensions", None)
    request_event = _event(
        "message",
        message={
            **user_message,
            "id": body.id,
            "role": "user",
        },
    )
    response_event = _event("message", message=company_message)
    current.events.extend([request_event, response_event])
    if result.order_access:
        current.order_event_ids.update(
            (str(request_event["id"]), str(response_event["id"]))
        )
        if current.order_history_start is None:
            current.order_history_start = len(current.history)
    if result.scope:
        current.events.append(
            _event("authorization", error="insufficient_scope", scope=result.scope)
        )
    names = ", ".join(card.name for card in result.cards)
    current.history.append(HistoryItem(role="user", text=body.message.text))
    current.history.append(
        HistoryItem(role="assistant", text=f"{result.reply} {names}".strip())
    )


@router.post(CONVERSATIONS_PATH, status_code=201, response_model=None)
@router.post(
    f"{CONVERSATIONS_PATH}/{{conversation_id}}/messages",
    status_code=202,
    response_model=None,
)
async def message(
    request: Request,
    body: MessageRequest,
    db: Annotated[Session, Depends(get_session)],
    identity: Annotated[ClientSession, Depends(verify_session)],
    conversation_id: str | None = None,
) -> dict[str, str] | JSONResponse:
    if body.message.author.type != "agent":
        raise HTTPException(
            400, "This merchant endpoint expects a shopper agent message"
        )

    operations = uses_operations(request.headers.get("Poppy-Extensions"))
    extension = body.message.extensions
    approval = (
        extension.operations.approval if extension and extension.operations else None
    )
    resume = bool(body.message.data and body.message.data.resume_order_request)
    if approval or resume:
        if not operations:
            return _extension_required()
        if conversation_id is None or (approval and resume):
            raise HTTPException(
                400, "Continue an existing conversation to service an order"
            )

    dedup_key = f"{identity.user}:{body.id}"
    previous = requests.get(dedup_key)
    if previous:
        if previous.path != request.url.path or previous.message != body.message:
            raise HTTPException(409, "request_id_conflict")
        current = _owned_conversation(previous.conversation.id, identity)
    elif conversation_id:
        current = _owned_conversation(conversation_id, identity)
    else:
        current = Conversation(secrets.token_urlsafe(18), identity.user)
        conversations.put(current.id, current)
    accepted = AcceptedRequest(request.url.path, body.message, current)
    if not previous:
        requests.put(dedup_key, accepted)
    trace_session(f"conversation:{current.id}")

    exchange: MerchantExchange | None = None
    observer = demo_turn_observer.get()
    async with current.lock:
        try:
            _owned_conversation(current.id, identity)
            if previous and requests.get(dedup_key) is not None:
                return {"conversation_id": current.id}
            requests.put(dedup_key, accepted)
            # Leave a few turns for approvals or consent resumes after the last normal message.
            if len(current.events) >= (120 if approval or resume else 100):
                raise HTTPException(409, "This conversation has reached its demo limit")
            text = body.message.text
            history = (
                current.history
                if ORDER_SCOPE in identity.scopes
                else current.history[: current.order_history_start]
            )
            if (
                observer
                and observer.user == identity.user
                and observer.request_id == body.id
            ):
                exchange = MerchantExchange(
                    id=body.id, request=text, started_at=datetime.now(UTC)
                )
                observer.publish(exchange)
            data = body.message.data or MessageData()
            async with backoffice(request.app) as client:
                if approval:
                    result = await _approval_turn(client, current, identity, approval)
                elif data.offer_accepted is not None:
                    result = _offer_turn(db, current, identity, data.offer_accepted)
                else:
                    # A resume after sign-in is an ordinary turn: the agent finds the
                    # request in the history and can now look up the order.
                    result = await _agent_turn(
                        db,
                        client,
                        current,
                        identity,
                        text,
                        history,
                        data.chosen_product,
                    )
                    if result.operation and not operations:
                        requests.take(dedup_key)
                        return _extension_required()
                if approval or data.offer_accepted is not None:
                    # Code decided this turn's outcome; the reply stage words it.
                    if exchange and observer:
                        exchange = exchange.model_copy(update={"status": "composing"})
                        observer.publish(exchange)
                    result.reply = await _compose_reply(text, history, result)
            _record_turn(current, body, result)
            if identity.account:
                current.account = identity.account
            if exchange and observer:
                exchange = exchange.model_copy(
                    update={
                        "status": "replied",
                        "reply": result.reply,
                        "replied_at": datetime.now(UTC),
                        "steps": tuple(result.steps),
                    }
                )
                observer.publish(exchange)
        except ValidationError as exc:
            requests.take(dedup_key)
            raise HTTPException(
                502, "The merchant agent returned an invalid reply"
            ) from exc
        except (Exception, asyncio.CancelledError):
            requests.take(dedup_key)
            raise
        finally:
            if exchange and observer and exchange.status in {"working", "composing"}:
                observer.publish(exchange.model_copy(update={"status": "failed"}))
    return {"conversation_id": current.id}


@router.get(f"{CONVERSATIONS_PATH}/{{conversation_id}}/events", response_model=None)
async def events(
    conversation_id: str,
    request: Request,
    identity: Annotated[ClientSession, Depends(verify_session)],
    cursor: str | None = None,
) -> dict[str, object] | JSONResponse:
    current = _owned_conversation(conversation_id, identity)
    start = 0
    if cursor is not None:
        start = next(
            (i + 1 for i, event in enumerate(current.events) if event["id"] == cursor),
            0,
        )
        if not start:
            raise HTTPException(410, "cursor_expired")
    tail = current.events[start:]
    if any(str(event["id"]) in current.order_event_ids for event in tail):
        if not uses_operations(request.headers.get("Poppy-Extensions")):
            return _extension_required()
        if ORDER_SCOPE not in identity.scopes:
            return JSONResponse(
                {"error": "insufficient_scope", "scope": ORDER_SCOPE},
                403,
                headers={
                    "WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{ORDER_SCOPE}"'
                },
            )
    return {
        "conversation_id": conversation_id,
        "events": tail,
        "cursor": tail[-1]["id"] if tail else cursor,
        "has_more": False,
        "working": current.lock.locked(),
        "handoff": "none",
        "responder": "agent",
        "closed": False,
    }
