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

"""Mock backoffice systems: OMS, inventory, returns, pricing, payments, and support.

Each section stands in for a system a retailer already runs. JSON fixtures seed the
data and hold the return policy; state lives in one SQLite table. To use real
systems, serve the same contract in front of them or change the clients that call
these routes (see docs/features/feature-18-merchant-agent.md).
"""

import hashlib
import json
import secrets
import threading
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, delete, select

from src.merchant.config import get_settings
from src.merchant.db.database import get_session
from src.merchant.db.models import BackofficeRecord, Product
from src.merchant.domain.checkout.bundles import PAIRINGS, bundle_terms
from src.merchant.domain.checkout.calculations import member_price

FIXTURES = Path(__file__).parent / "fixtures"
QUOTE_LIFETIME = timedelta(minutes=15)
type Json = dict[str, Any]
# Endpoints run in a thread pool; this keeps a stock read and its update together.
_stock_lock = threading.Lock()


def require_key(x_backoffice_key: Annotated[str, Header()] = "") -> None:
    expected = get_settings().backoffice_api_key
    if not expected or not secrets.compare_digest(x_backoffice_key, expected):
        raise HTTPException(401, "invalid_backoffice_key")


router = APIRouter(
    prefix="/backoffice", tags=["backoffice"], dependencies=[Depends(require_key)]
)
type DB = Annotated[Session, Depends(get_session)]
type IdempotencyKey = Annotated[str, Header(min_length=8, max_length=200)]


@cache
def _fixture(name: str) -> Json:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _row(db: Session, kind: str, key: str) -> BackofficeRecord | None:
    return db.exec(
        select(BackofficeRecord).where(
            BackofficeRecord.kind == kind, BackofficeRecord.key == key
        )
    ).first()


def _data(row: BackofficeRecord) -> Json:
    return json.loads(row.data_json)


def _insert(
    db: Session, kind: str, key: str, data: Json, customer_id: str | None = None
) -> bool:
    """Store a record once. False means one with this key already exists."""
    db.add(
        BackofficeRecord(
            kind=kind, key=key, customer_id=customer_id, data_json=json.dumps(data)
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def _now() -> datetime:
    return datetime.now(UTC)


# --- OMS --------------------------------------------------------------------


def _customer_orders(db: Session, customer_id: str) -> list[Json]:
    def stored() -> list[Json]:
        rows = db.exec(
            select(BackofficeRecord).where(
                BackofficeRecord.kind == "order",
                BackofficeRecord.customer_id == customer_id,
            )
        ).all()
        return [_data(row) for row in rows]

    if orders := stored():
        return orders
    # Demo only: a new customer gets a fresh copy of the fixture orders.
    suffix = hashlib.sha256(customer_id.encode()).hexdigest()[:8].upper()
    for template in _fixture("orders.json")["orders"]:
        order: Json = {
            "order_id": f"{template['order_id']}-{suffix}",
            "status": "delivered",
            "placed_at": (
                _now() - timedelta(days=template["placed_days_ago"])
            ).isoformat(),
            "delivered_at": (
                _now() - timedelta(days=template["delivered_days_ago"])
            ).isoformat(),
            "lines": [dict(line) for line in template["lines"]],
        }
        _insert(
            db, "order", _order_key(customer_id, order["order_id"]), order, customer_id
        )
    # Read back what was stored, in case a concurrent lookup seeded it first.
    if orders := stored():
        return orders
    raise RuntimeError("The demo orders could not be created")


def _order_key(customer_id: str, order_id: str) -> str:
    # Order records are scoped to their customer, so IDs never collide across them.
    return f"{customer_id}:{order_id}"


def _order(db: Session, customer_id: str, order_id: str) -> Json | None:
    row = _row(db, "order", _order_key(customer_id, order_id))
    return _data(row) if row else None


def _adjustment_key(customer_id: str, order_id: str, line_id: str) -> str:
    return f"{customer_id}:{order_id}:{line_id}"


def _adjustment(
    db: Session, customer_id: str, order_id: str, line_id: str
) -> Json | None:
    row = _row(db, "adjustment", _adjustment_key(customer_id, order_id, line_id))
    return _data(row) if row else None


@router.get("/oms/customers/{customer_id}/orders")
def list_orders(customer_id: str, db: DB) -> Json:
    """The customer's orders, with any return or exchange already requested per line."""
    orders = _customer_orders(db, customer_id)
    for order in orders:
        for line in order["lines"]:
            adjustment = _adjustment(
                db, customer_id, order["order_id"], line["line_id"]
            )
            line["request"] = adjustment["status"] if adjustment else None
    return {"orders": orders}


class AdjustmentRequest(BaseModel):
    action: Literal["return", "exchange"]
    line_id: str
    quote_id: str
    replacement_sku: str | None = None


@router.post("/oms/orders/{order_id}/adjustments")
def record_adjustment(
    order_id: str, body: AdjustmentRequest, db: DB, idempotency_key: IdempotencyKey
) -> Json:
    """Record a return or exchange that a returns quote allows. Each order line
    accepts one; replaying the same idempotency key returns the same record."""
    quote_row = _row(db, "quote", body.quote_id)
    quote = _data(quote_row) if quote_row else {}
    terms = quote.get("terms", {})
    customer_id = str(quote.get("customer_id", ""))
    if (
        not quote.get("eligible")
        or terms.get("order_id") != order_id
        or terms.get("item_id") != body.line_id
        or terms.get("action") != body.action
        or _order(db, customer_id, order_id) is None
    ):
        raise HTTPException(409, "quote_does_not_match")
    adjustment = {
        **body.model_dump(),
        "order_id": order_id,
        "status": f"{body.action}_requested",
        "idempotency_key": idempotency_key,
    }
    key = _adjustment_key(customer_id, order_id, body.line_id)
    if _insert(db, "adjustment", key, adjustment, customer_id):
        return adjustment
    existing = _adjustment(db, customer_id, order_id, body.line_id)
    if existing is None or existing["idempotency_key"] != idempotency_key:
        raise HTTPException(409, "line_already_adjusted")
    return existing


# --- Inventory --------------------------------------------------------------


def _stock(db: Session, sku: str) -> BackofficeRecord:
    row = _row(db, "inventory", sku)
    if row is None:
        units = _fixture("inventory.json")["stock"].get(sku, 0)
        _insert(db, "inventory", sku, {"sku": sku, "available": units})
        row = _row(db, "inventory", sku)
    assert row is not None
    return row


@router.get("/inventory/{sku}")
def stock(sku: str, db: DB) -> Json:
    return _data(_stock(db, sku))


class ReservationRequest(BaseModel):
    sku: str
    quantity: int = Field(default=1, ge=1, le=10)
    reference: str


@router.post("/inventory/reservations")
def reserve(body: ReservationRequest, db: DB, idempotency_key: IdempotencyKey) -> Json:
    """Hold units for a replacement. Replaying the same key returns the same hold."""
    with _stock_lock:
        if existing := _row(db, "reservation", idempotency_key):
            return _data(existing)
        row = _stock(db, body.sku)
        available = int(_data(row)["available"])
        if available < body.quantity:
            raise HTTPException(409, "out_of_stock")
        row.data_json = json.dumps(
            {"sku": body.sku, "available": available - body.quantity}
        )
        reservation = {
            "reservation_id": f"rsv_{secrets.token_hex(6)}",
            **body.model_dump(),
        }
        db.add(row)
        _insert(db, "reservation", idempotency_key, reservation)
        return reservation


# --- Returns ----------------------------------------------------------------


@router.get("/returns/policy")
def policy() -> Json:
    return _fixture("return_policy.json")


class QuoteRequest(BaseModel):
    customer_id: str
    order_id: str
    line_id: str
    action: Literal["return", "exchange"]
    replacement_size: str | None = None


@router.post("/returns/quotes")
def quote(body: QuoteRequest, db: DB) -> Json:
    """Apply the return policy to one order line and, when eligible, quote the terms."""
    rules = _fixture("return_policy.json")

    def refuse(reason: str, **details: object) -> Json:
        return {"eligible": False, "reason": reason, **details}

    order = _order(db, body.customer_id, body.order_id)
    if order is None:
        return refuse("order_not_found")
    line = next((x for x in order["lines"] if x["line_id"] == body.line_id), None)
    if line is None:
        return refuse("item_not_in_order")
    if prior := _adjustment(db, body.customer_id, body.order_id, body.line_id):
        return refuse("already_requested", request=prior["status"])
    if line.get("final_sale"):
        return refuse("final_sale")
    window = timedelta(days=rules["return_window_days"])
    if _now() > datetime.fromisoformat(order["delivered_at"]) + window:
        return refuse("outside_return_window", window_days=rules["return_window_days"])

    terms: Json = {
        "action": body.action,
        "order_id": body.order_id,
        "item_id": line["line_id"],
        "item_name": line["name"],
        "original_size": line["size"],
        "quantity": 1,
    }
    if body.action == "exchange":
        size = body.replacement_size
        if size not in rules["exchange_sizes"]:
            return refuse("size_not_offered", sizes=rules["exchange_sizes"])
        if size == line["size"]:
            return refuse("same_size")
        in_stock = [
            option
            for option in rules["exchange_sizes"]
            if option != line["size"]
            and _data(_stock(db, f"{line['sku']}-{option}"))["available"] > 0
        ]
        if size not in in_stock:
            return refuse("replacement_out_of_stock", sizes_in_stock=in_stock)
        terms |= {
            "replacement_size": size,
            "replacement_sku": f"{line['sku']}-{size}",
            "price_difference": {"amount": 0, "currency": "USD"},
            "condition": rules["exchange_condition"],
        }
    else:
        refund = line["paid_cents"] - rules["restocking_fee_cents"]
        terms |= {
            "refund": {"amount": refund, "currency": "USD"},
            "condition": rules["refund_condition"],
        }
    quote_id = f"q_{secrets.token_urlsafe(12)}"
    issued: Json = {
        "quote_id": quote_id,
        "eligible": True,
        "customer_id": body.customer_id,
        "terms": terms,
        "expires_at": (_now() + QUOTE_LIFETIME).isoformat(),
    }
    _insert(db, "quote", quote_id, issued, body.customer_id)
    return issued


@router.get("/returns/quotes/{quote_id}")
def get_quote(quote_id: str, db: DB) -> Json:
    row = _row(db, "quote", quote_id)
    if row is None:
        raise HTTPException(404, "quote_not_found")
    return _data(row)


# --- Pricing ----------------------------------------------------------------


@router.get("/pricing")
def prices(db: DB, product_id: Annotated[list[str], Query(max_length=12)]) -> Json:
    """List and member prices, in cents, for catalog products."""
    products = db.exec(select(Product).where(col(Product.id).in_(product_id))).all()
    by_id = {product.id: product for product in products}
    return {
        "prices": [
            {
                "product_id": product.id,
                "name": product.name,
                "list_price": product.base_price,
                "member_price": member_price(product.base_price, product.min_margin),
                "in_stock": product.stock_count > 0,
            }
            for identifier in dict.fromkeys(product_id)
            if (product := by_id.get(identifier))
        ]
    }


@router.get("/pricing/bundles/{product_id}")
def bundle(product_id: str, db: DB, member: bool = False) -> Json:
    """The in-stock item a product pairs with, and its price when bought together."""
    pair = db.get(Product, PAIRINGS[product_id]) if product_id in PAIRINGS else None
    if pair is None or pair.stock_count < 1:
        return {"pairing": None}
    return {
        "pairing": {
            "product_id": pair.id,
            "name": pair.name,
            "list_price": pair.base_price,
            **bundle_terms(pair, member),
        }
    }


# --- Payments ---------------------------------------------------------------


class RefundRequest(BaseModel):
    order_id: str
    amount: int = Field(ge=0)
    currency: Literal["USD"] = "USD"
    reference: str


@router.post("/payments/refunds")
def refund(body: RefundRequest, db: DB, idempotency_key: IdempotencyKey) -> Json:
    """Issue a refund to the original payment method (simulated)."""
    issued = {
        "refund_id": f"re_{secrets.token_hex(6)}",
        "status": "issued",
        **body.model_dump(),
    }
    if _insert(db, "refund", idempotency_key, issued):
        return issued
    existing = _row(db, "refund", idempotency_key)
    assert existing is not None
    return _data(existing)


# --- Support ----------------------------------------------------------------


class CaseRequest(BaseModel):
    customer_id: str | None = None
    summary: str = Field(min_length=1, max_length=600)


@router.post("/support/cases", status_code=201)
def open_case(body: CaseRequest, db: DB) -> Json:
    """Open a case for a person on the support team to follow up."""
    case_id = f"case_{secrets.token_hex(5)}"
    case = {"case_id": case_id, "status": "open", **body.model_dump()}
    _insert(db, "case", case_id, case, body.customer_id)
    return case


# --- Admin ------------------------------------------------------------------


@router.post("/admin/reset")
def reset(db: DB) -> Json:
    """Clear all backoffice state; inventory and orders reload from the fixtures."""
    db.exec(delete(BackofficeRecord))  # type: ignore[call-overload]
    db.commit()
    return {"status": "reset"}
