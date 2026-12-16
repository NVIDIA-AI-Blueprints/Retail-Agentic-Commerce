# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The retailer's ReAct agent: Nemotron chooses the tools, backoffice systems decide.

Tools are built for each turn with the customer from the verified PAP session, so
the model never sees or chooses a customer ID. Every tool records what it found in a
TurnRecord. The merchant builds product cards, proposals, bundle offers, and sign-in
requests from that record, never from the model's text, and runs approved changes
itself.
"""

import asyncio
import difflib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langchain_core.tools import BaseTool, tool
from langgraph.prebuilt.tool_node import ToolInvocationError
from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field

from .backoffice import Backoffice
from .models import TEMPORARY_STATUSES, inference_status
from .search import build_tool_loop

type Json = dict[str, Any]
type Retrieve = Callable[[str], Awaitable[list[Json]]]
type ReadProducts = Callable[[str | None], Awaitable[list[Json]]]
type SignIn = Literal["orders", "member"]
# search_products requires a category: left optional, the model often omitted it, and
# other kinds of product near the query showed as cards. "any" searches every kind.
type Category = Literal[
    "tops", "bottoms", "outerwear", "accessories", "footwear", "any"
]
CATALOG_DISTANCE_CUTOFF = 2.0
SEMANTIC_TIMEOUT = 6
CATALOG_READ_TIMEOUT = 3
MAX_PRODUCTS = 5
MAX_REPLY = 1000
# A whole turn, every model call and tool included. It stays under the merchant's
# wait for the agent service.
AGENT_TIMEOUT = float(os.getenv("MERCHANT_AGENT_TIMEOUT_SECONDS", "50"))
logger = logging.getLogger(__name__)
_INTENT_RANK = {
    "question": 0,
    "order_status": 1,
    "search": 2,
    "offers": 3,
    "purchase": 4,
    "support": 5,
    "return": 6,
    "exchange": 6,
}


# What the agent may offer after each refusal from the returns service.
_NEXT_STEPS = {
    "final_sale": "Nothing else for this item. If the shopper disagrees, offer a "
    "hand-off to support.",
    "outside_return_window": "Nothing else for this item. If the shopper disagrees, "
    "offer a hand-off to support.",
    "replacement_out_of_stock": "A size from sizes_in_stock, or a return instead.",
    "size_not_offered": "A size from sizes.",
    "same_size": "Ask which different size they want.",
    "already_requested": "Nothing more; the earlier request stands.",
    "order_not_found": "Ask the shopper to confirm the order.",
    "item_not_in_order": "Ask which item from the order they mean.",
    "item_unclear": "Ask which item from the listed items they mean.",
}
# Refusal details the model may see; anything else the returns service sends stays out.
_REFUSAL_DETAILS = ("reason", "request", "sizes", "sizes_in_stock", "window_days")


# What the tools found, recorded on the agent's span for Phoenix.
_TRACED_FINDINGS = {
    "intent",
    "situation",
    "proposal",
    "bundle",
    "sign_in",
    "case_id",
    "retrieval_mode",
    "steps",
}


class Access(BaseModel):
    """What the shopper's sign-in lets the merchant do, from the verified session."""

    orders: bool = False
    member: bool = False


class MerchantContext(BaseModel):
    """Facts the merchant verified before calling its agent."""

    model_config = ConfigDict(extra="forbid")

    retailer: str
    customer_id: str | None = None
    access: Access = Field(default_factory=Access)
    chosen_product: str | None = None


class MerchantTurn(BaseModel):
    """The agent's reply and what its tools found, for the merchant to act on."""

    model_config = ConfigDict(extra="forbid")

    reply: str = Field(min_length=1, max_length=MAX_REPLY)
    intent: str
    situation: str
    products: list[str] = Field(default_factory=list)
    retrieval_mode: Literal["semantic", "catalog_text"] | None = None
    max_price: int | None = None
    proposal: str | None = None
    bundle: str | None = None
    sign_in: SignIn | None = None
    case_id: str | None = None
    steps: list[dict[str, str]] = Field(default_factory=list)


@dataclass
class TurnRecord:
    """What the tools found this turn. Only tools write here, never the model."""

    steps: list[dict[str, str]] = field(default_factory=list)
    intent: str | None = None
    searched: bool = False
    products: list[str] = field(default_factory=list)
    retrieval_mode: Literal["semantic", "catalog_text"] | None = None
    max_price: int | None = None
    proposal: str | None = None
    bundle: str | None = None
    sign_in: SignIn | None = None
    refusals: list[str] = field(default_factory=list)
    case_id: str | None = None

    def note(self, tool_name: str, outcome: str, intent: str | None = None) -> None:
        self.steps.append({"tool": tool_name, "outcome": outcome})
        # A turn is named by its most specific request: an exchange that starts with
        # an order lookup is an exchange.
        if intent and _INTENT_RANK[intent] > _INTENT_RANK.get(self.intent or "", -1):
            self.intent = intent

    def situation(self) -> str:
        if self.proposal:
            return "proposal_ready"
        if self.case_id:
            return "handoff_requested"
        if self.sign_in == "orders":
            return "sign_in_required"
        if self.bundle:
            return "bundle_offered"
        if self.refusals:
            return "not_eligible"
        if self.searched:
            return "products_found" if self.products else "no_products"
        return "answered"


# Words that show the shopper asked for, or was offered, a person.
_PERSON = re.compile(
    r"\b(person|human|someone|representative|support|manager|call me)\b", re.I
)


def asks_for_person(message: str, history: list[Json]) -> bool:
    """Whether a support hand-off is in play: the shopper's message asks for a person,
    or answers the agent's last reply, which offered one."""
    if _PERSON.search(message):
        return True
    replies = [turn["text"] for turn in history if turn.get("role") == "assistant"]
    return bool(replies) and bool(_PERSON.search(replies[-1]))


def tool_error(error: Exception) -> str:
    """What the model sees when a tool fails.

    Argument errors go back so the model can correct the call. Any other error is
    replaced, so URLs, customer IDs, and system details never reach the model.
    """
    if isinstance(error, ToolInvocationError):
        return error.message
    logger.warning("Merchant agent tool failed (%s)", type(error).__name__)
    return (
        "That system is unavailable right now. Tell the shopper, and offer a "
        "hand-off to support."
    )


def dollars(cents: int) -> str:
    return f"${cents / 100:.2f}"


def bundle_savings(terms: Json) -> str:
    """How a bundle price was reached, in words the shopper reads."""
    savings = f"{terms['discount_percent']}% off"
    if points := terms["loyalty_points"]:
        savings += f", with {points:,} of your loyalty points applied"
    return savings


def catalog_terms(text: str) -> set[str]:
    return {term.removesuffix("s") for term in re.findall(r"\w{2,}", text.casefold())}


def exact_matches(query: str, rows: list[Json]) -> list[str]:
    terms = catalog_terms(query)
    if not terms:
        return []
    matches = [
        row for row in rows if terms <= catalog_terms(f"{row['name']} {row['text']}")
    ]
    matches.sort(key=lambda row: (-len(terms & catalog_terms(row["name"])), row["id"]))
    return [row["id"] for row in matches]


async def find_products(
    query: str,
    category: str | None,
    retrieve: Retrieve,
    read_products: ReadProducts,
) -> tuple[list[str], Literal["semantic", "catalog_text"]]:
    """Semantic search, falling back to exact catalog text when embeddings fail."""
    try:
        async with asyncio.timeout(SEMANTIC_TIMEOUT):
            documents = await retrieve(query)
    except Exception as exc:
        if not isinstance(exc, OSError) and inference_status(exc) not in (
            TEMPORARY_STATUSES
        ):
            raise
        logger.warning("Semantic search unavailable (%s)", type(exc).__name__)
        async with asyncio.timeout(CATALOG_READ_TIMEOUT):
            rows = await read_products(category)
        return exact_matches(query, rows), "catalog_text"
    ids = [
        document["document_id"]
        for document in documents
        if document["metadata"]["distance"] <= CATALOG_DISTANCE_CUTOFF
        and (not category or document["metadata"].get("category") == category)
    ]
    return list(dict.fromkeys(ids)), "semantic"


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def find_line(
    orders: list[Json], item: str, order_id: str | None
) -> tuple[Json, Json] | None:
    """The order line the shopper means, allowing misspellings; None when unclear."""
    if order_id:
        orders = [o for o in orders if o["order_id"].casefold() == order_id.casefold()]
    wanted = _words(item)
    scored = sorted(
        (
            (
                difflib.SequenceMatcher(None, wanted, _words(line["name"])).ratio(),
                o,
                line,
            )
            for o in orders
            for line in o["lines"]
        ),
        key=lambda entry: -entry[0],
    )
    # A dictated "vNext T" still names the V-Neck Tee; a bare "tee" names neither.
    if not scored or scored[0][0] < 0.55:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.2:
        return None
    return scored[0][1], scored[0][2]


def _shown_order(order: Json) -> Json:
    delivered = order.get("delivered_at")
    return {
        "order_id": order["order_id"],
        "status": order.get("status"),
        "delivered": delivered[:10] if delivered else None,
        "items": [
            {
                "name": line["name"],
                "size": line["size"],
                "paid": dollars(line["paid_cents"]),
                "final_sale": bool(line.get("final_sale")),
                "already_requested": line.get("request"),
            }
            for line in order["lines"]
        ],
    }


def _shown_terms(terms: Json) -> Json:
    shown = {key: value for key, value in terms.items() if key != "item_id"}
    for name in ("refund", "price_difference"):
        if isinstance(amount := shown.get(name), dict):
            shown[name] = dollars(int(amount["amount"]))
    return shown


def build_tools(
    record: TurnRecord,
    context: MerchantContext,
    backoffice: Backoffice,
    retrieve: Retrieve,
    read_products: ReadProducts,
    *,
    hand_off_allowed: bool = True,
) -> list[BaseTool]:
    """The agent's tools for one turn, bound to this shopper in code.

    ``hand_off_allowed`` is False unless the shopper asked for a person or answers an
    offer of one, so the model can't open support cases nobody asked for.
    """
    customer = context.customer_id if context.access.orders else None
    orders: list[Json] = []
    policy: Json = {}
    budgets: set[int | None] = set()
    # The model can call several tools at once; each lookup still runs once.
    loading = asyncio.Lock()

    def sign_in_first(tool_name: str, intent: str) -> str:
        record.sign_in = "orders"
        record.note(tool_name, "sign-in required", intent)
        return json.dumps(
            {
                "sign_in_required": True,
                "instruction": "Ask the shopper to sign in so you can look up their "
                "orders. You have not looked anything up yet.",
            }
        )

    async def store_policy() -> Json:
        async with loading:
            if not policy:
                found = await backoffice.policy()
                policy.update(
                    return_window_days=found["return_window_days"], **found["faq"]
                )
        return policy

    async def customer_orders() -> list[Json]:
        async with loading:
            if not orders and customer:
                orders.extend(await backoffice.orders(customer))
        return orders

    @tool(parse_docstring=True)
    async def search_products(
        query: str, category: Category, max_price: float | None = None
    ) -> str:
        """Search the catalog for products to show the shopper. The shopper sees the
        products you find as cards with prices.

        Args:
            query: What to look for, such as "linen shirt" or "black jeans".
            category: The kind of product the shopper named, so other kinds don't
                show as cards: tops for tees and shirts; bottoms for jeans, chinos,
                shorts, and joggers; outerwear for jackets and hoodies; accessories
                for belts, sunglasses, and hats; footwear for shoes. Use any for open
                requests, such as a gift idea.
            max_price: The shopper's budget per item in US dollars, or null.
        """
        ids, mode = await find_products(
            query, None if category == "any" else category, retrieve, read_products
        )
        budget = round(max_price * 100) if max_price is not None else None
        found: list[Json] = []
        for price in await backoffice.prices(ids[:12]):
            amount = price["member_price" if context.access.member else "list_price"]
            if price["in_stock"] and (budget is None or amount <= budget):
                found.append(
                    {
                        "product_id": price["product_id"],
                        "name": price["name"],
                        "price": dollars(amount),
                    }
                )
        found = found[:MAX_PRODUCTS]
        # Several searches in one turn add up; each already applied its own budget,
        # so the merchant re-applies a budget only when every search shared it.
        record.searched = True
        new_ids = [item["product_id"] for item in found]
        record.products = list(dict.fromkeys(record.products + new_ids))[:MAX_PRODUCTS]
        budgets.add(budget)
        record.max_price = budget if len(budgets) == 1 else None
        if record.retrieval_mode != "catalog_text":
            record.retrieval_mode = mode
        record.note("search_products", f"{len(found)} found for “{query}”", "search")
        result: Json = {"products": found}
        if mode == "catalog_text":
            result["note"] = "Exact catalog text match; semantic search is unavailable."
        return json.dumps(result)

    @tool(parse_docstring=True)
    async def get_offers(product_ids: list[str] | None = None) -> str:
        """Check member pricing and discounts for products the shopper is considering.

        Args:
            product_ids: Product IDs from search_products, or null for the last results.
        """
        prices = await backoffice.prices(
            (product_ids or record.products)[:MAX_PRODUCTS]
        )
        if not context.access.member:
            record.sign_in = record.sign_in or "member"
        record.note("get_offers", f"member prices for {len(prices)}", "offers")
        return json.dumps(
            {
                "shopper_is_signed_in_member": context.access.member,
                "prices": [
                    {
                        "name": price["name"],
                        "price": dollars(price["list_price"]),
                        "member_price": dollars(price["member_price"]),
                    }
                    for price in prices
                ],
                "note": "Member prices apply at checkout."
                if context.access.member
                else "Signing in as a member shows and applies member prices.",
            }
        )

    @tool
    async def find_orders() -> str:
        """List the shopper's orders: order IDs, delivery dates, items with sizes and
        prices paid, and any return or exchange already requested."""
        if customer is None:
            return sign_in_first("find_orders", "order_status")
        found = await customer_orders()
        record.note("find_orders", f"{len(found)} orders", "order_status")
        return json.dumps({"orders": [_shown_order(order) for order in found]})

    async def check(
        action: Literal["return", "exchange"],
        item: str,
        order_id: str | None,
        size: str | None,
    ) -> str:
        tool_name = "check_exchange" if action == "exchange" else "check_refund"
        if customer is None:
            return sign_in_first(tool_name, action)
        found = await customer_orders()
        if order_id and all(
            o["order_id"].casefold() != order_id.casefold() for o in found
        ):
            return refuse(tool_name, action, item, {"reason": "order_not_found"})
        match = find_line(found, item, order_id)
        if match is None:
            listed = [
                {"order_id": o["order_id"], "name": line["name"], "size": line["size"]}
                for o in found
                for line in o["lines"]
            ]
            return refuse(
                tool_name, action, item, {"reason": "item_unclear", "items": listed}
            )
        order, line = match
        quote, rules = await asyncio.gather(
            backoffice.quote(
                customer, order["order_id"], line["line_id"], action, size
            ),
            store_policy(),
        )
        if quote["eligible"]:
            # An eligible quote becomes the reply's proposal in code, so the shopper
            # always gets terms to approve; nothing changes until they do.
            attached = record.proposal is None
            if attached:
                record.proposal = quote["quote_id"]
            outcome = "eligible, proposal attached" if attached else "eligible"
            record.note(tool_name, f"{line['name']}: {outcome}", action)
            return json.dumps(
                {
                    "eligible": True,
                    "terms": _shown_terms(quote["terms"]),
                    "policy": rules,
                    "proposal_attached": attached,
                    "instruction": "Summarize these terms and ask the shopper to "
                    "approve the attached proposal."
                    if attached
                    else "Only one proposal fits in a reply. Offer this change "
                    "after the shopper answers the current one.",
                }
            )
        details = {key: quote[key] for key in _REFUSAL_DETAILS if key in quote}
        return refuse(tool_name, action, line["name"], details, rules)

    def refuse(
        tool_name: str,
        action: str,
        item: str,
        details: Json,
        rules: Json | None = None,
    ) -> str:
        reason = details["reason"]
        record.refusals.append(reason)
        record.note(tool_name, f"{item}: {reason}", action)
        # The allowed next step (and the policy, when known) travel with a refusal,
        # so the reply explains it from facts and offers nothing the policy doesn't.
        result: Json = {
            "eligible": False,
            "item": item,
            **details,
            "you_may_offer": _NEXT_STEPS.get(reason, "Offer a hand-off to support."),
        }
        if rules:
            result["policy"] = rules
        return json.dumps(result)

    @tool(parse_docstring=True)
    async def check_exchange(
        item: str, new_size: str, order_id: str | None = None
    ) -> str:
        """Check whether an ordered item can be exchanged for another size, and on
        what terms. When it is eligible, the terms are attached to your reply as a
        proposal for the shopper to approve.

        Args:
            item: The item as the shopper described it, such as "V-Neck Tee".
            new_size: The size they want: S, M, L, or XL.
            order_id: The order ID if the shopper gave one, or null.
        """
        return await check("exchange", item, order_id, new_size.strip().upper())

    @tool(parse_docstring=True)
    async def check_refund(item: str, order_id: str | None = None) -> str:
        """Check whether an ordered item can be returned for a refund, and how much.
        When it is eligible, the terms are attached to your reply as a proposal for
        the shopper to approve.

        Args:
            item: The item as the shopper described it, such as "Classic Tee".
            order_id: The order ID if the shopper gave one, or null.
        """
        return await check("return", item, order_id, None)

    @tool
    async def offer_bundle() -> str:
        """Offer the item that pairs with the product the shopper chose to buy, at a
        bundle price. Call it when the shopper chooses a product."""
        if context.chosen_product is None:
            return json.dumps(
                {
                    "offered": False,
                    "instruction": "Offer a bundle only after the shopper chooses a "
                    "product to buy.",
                }
            )
        member = context.access.member
        pairing = await backoffice.bundle(context.chosen_product, member)
        if pairing is None:
            record.note("offer_bundle", "no pairing", "purchase")
            return json.dumps(
                {
                    "offered": False,
                    "instruction": "Tell the shopper their choice is ready to buy.",
                }
            )
        record.bundle = pairing["product_id"]
        price = dollars(pairing["bundle_price"])
        record.note("offer_bundle", f"{pairing['name']} at {price}", "purchase")
        offer: Json = {
            "offered": True,
            "offer": f"{pairing['name']} for {price} instead of "
            f"{dollars(pairing['list_price'])} when bought with the chosen product "
            f"({bundle_savings(pairing)})",
            "instruction": "The offer is attached to your reply as a card. Pitch it "
            "briefly in its exact terms; the shopper can add both or keep only their "
            "choice.",
        }
        if not member:
            offer["note"] = "Signed-in members also put loyalty points toward it."
        return json.dumps(offer)

    @tool
    async def get_store_policy() -> str:
        """The store's policies on returns, exchanges, refunds, shipping, and
        membership."""
        record.note("get_store_policy", "policy read", "question")
        return json.dumps(await store_policy())

    @tool(parse_docstring=True)
    async def hand_off_to_human(summary: str) -> str:
        """Open a case for a person on the support team. Call it only when the
        shopper asks for a person or accepts your offer of one.

        Args:
            summary: One or two sentences on what the shopper needs.
        """
        note = "Support will follow up with the shopper."
        if not hand_off_allowed:
            return json.dumps(
                {
                    "opened": False,
                    "instruction": "The shopper hasn't asked for a person. Offer a "
                    "hand-off instead; open a case only if they ask or accept.",
                }
            )
        if record.case_id:
            return json.dumps({"case_id": record.case_id, "note": note})
        case = await backoffice.open_case(customer, summary[:600])
        record.case_id = case["case_id"]
        record.note("hand_off_to_human", f"case {case['case_id']}", "support")
        return json.dumps({"case_id": case["case_id"], "note": note})

    return [
        search_products,
        get_offers,
        find_orders,
        check_exchange,
        check_refund,
        get_store_policy,
        offer_bundle,
        hand_off_to_human,
    ]


def build_merchant_agent(
    model: BaseChatModel,
    prompt: str,
    backoffice: Backoffice,
    retrieve: Retrieve,
    read_products: ReadProducts,
    *,
    max_iterations: int,
) -> Callable[[str, list[Json], dict[str, object]], Awaitable[str]]:
    """Run one ReAct turn and return the reply with what the tools found."""

    async def run(message: str, history: list[Json], facts: dict[str, object]) -> str:
        context = MerchantContext.model_validate(facts)
        record = TurnRecord()
        tools = build_tools(
            record,
            context,
            backoffice,
            retrieve,
            read_products,
            hand_off_allowed=asks_for_person(message, history),
        )
        loop = build_tool_loop(
            model,
            tools,
            prompt,
            max_iterations=max_iterations,
            handle_tool_errors=tool_error,
        )
        # The model sees what the shopper may do, never the customer ID.
        visible = {
            "retailer": context.retailer,
            "signed_in": context.access.model_dump(),
            "history": history,
            "message": message,
        }
        # One agent span per turn: Phoenix shows the model calls and tool calls under
        # it as the trajectory, with what the tools found as metadata.
        with trace.get_tracer(__name__).start_as_current_span(
            "merchant_agent",
            attributes={"openinference.span.kind": "AGENT", "input.value": message},
        ) as span:
            async with asyncio.timeout(AGENT_TIMEOUT):
                final = await loop([HumanMessage(content=json.dumps(visible))])
            if final.tool_calls:
                raise RuntimeError("No response received from agent (step limit)")
            reply = str(final.content).strip()
            if not reply:
                raise RuntimeError("LLM returned an empty response")
            if len(reply) > MAX_REPLY:
                reply = reply[: MAX_REPLY - 1].rsplit(" ", 1)[0] + "…"
            turn = MerchantTurn(
                reply=reply,
                intent=record.intent or "question",
                situation=record.situation(),
                products=record.products,
                retrieval_mode=record.retrieval_mode,
                max_price=record.max_price,
                proposal=record.proposal,
                bundle=record.bundle,
                sign_in=record.sign_in,
                case_id=record.case_id,
                steps=record.steps,
            )
            span.set_attribute("output.value", reply)
            span.set_attribute(
                "metadata", turn.model_dump_json(include=_TRACED_FINDINGS)
            )
            return turn.model_dump_json(exclude_none=True)

    return run
