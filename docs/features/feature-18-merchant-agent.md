# Feature 18: Merchant Agent and Backoffice Systems

**Priority**: P1

**Status**: 🟡 In Progress (first iteration)

**Dependencies**: Feature 17 ([Poppy shopping demo](./feature-17-ucp-integration.md#poppy-shopping-demo))

---

## Goal

Show how a retailer builds the agent that answers personal agents such as Poppy over
the Personal Agent Protocol (PAP), the way it would against real commerce systems:

- A **ReAct merchant agent** decides which tools to call for any request: shopping,
  questions about policy, order lookups, returns, refunds, exchanges, and discounts.
  A message can carry several requests.
- **Tools read backoffice systems over HTTP**: the order management system (OMS), a
  returns service that applies the return policy and quotes terms, a pricing service,
  and support, where a tool can open a case. No tool changes an order or moves money.
  After the shopper approves, merchant code reserves inventory, records the change in
  the OMS, and issues the refund.
- The backoffice is a **mock** with JSON fixtures and SQLite state. Developers replace it
  with their own systems by changing the client adapters and the base URL.

## Design rules

1. **The model chooses what to do. Code decides what is allowed.** Each tool is
   deterministic. Eligibility, refund amounts, prices, and stock come from backoffice
   systems, never from the model.
2. **The customer is bound in code.** Tools are built for each request with the customer
   ID from the verified PAP session. The model never sees or passes a customer ID.
3. **Proposals come from quotes, not from the model.** When a check tool gets an
   eligible quote, the tool attaches it to the reply in code, one per reply. The
   merchant loads the quote from the returns service and builds the PAP Operations
   proposal, including its summary, from the quote's terms.
4. **Money-moving writes run in code after approval.** When the shopper approves the
   exact proposal revision, merchant code (not the agent) calls inventory, the OMS, and
   payments with idempotency keys. Low-risk writes, such as opening a support case, are
   agent tools.
5. **Demo state resets.** Each shopper session is a new customer, which the OMS seeds
   from the fixture orders on first lookup, so every session starts from the same
   orders. `POST /backoffice/admin/reset` clears all backoffice state and reloads
   inventory. The model's wording still varies from run to run.

## Architecture

```text
Poppy ──PAP──► Merchant PAP route (auth, sessions, approvals)       src/merchant/protocols/poppy/routes.py
                 │ customer ID and scopes from the verified session
                 ▼
               Merchant agent service :8007 (LangGraph ReAct, Nemotron)  src/agents/commerce_agents/merchant_agent.py
                 │ tool calls, customer bound in code
                 ▼
               Backoffice client (HTTP)  ◄── swap point              src/agents/commerce_agents/backoffice.py
                 │
                 ▼
               Mock backoffice API  /backoffice/*                   src/merchant/backoffice/
                 ├─ OMS          orders, returns, exchanges
                 ├─ Inventory    stock by SKU and size, reservations
                 ├─ Returns      policy, eligibility quotes
                 ├─ Pricing      list and member prices
                 ├─ Payments     refunds
                 └─ Support      cases for human follow-up
                 storage: fixtures/*.json (seed and rules) + SQLite (state)

After approval:  Merchant PAP route ──► order_service.fulfill() ──► Backoffice (reserve, OMS, refund)
                                       src/merchant/protocols/poppy/order_service.py
```

The merchant mounts the mock routes at `/backoffice` only when `BACKOFFICE_URL` is empty.
Every backoffice call must send the shared key in the `X-Backoffice-Key` header
(`BACKOFFICE_API_KEY`); a missing or wrong key gets `401`. In Docker, the public nginx
proxy blocks `/api/backoffice/`, so only services on the internal network reach these
routes.

## Tools

| Tool | Backoffice call | What code decides |
|---|---|---|
| `search_products` | Milvus catalog search, then `GET /pricing` | Matches, with exact-text fallback; category filter (the model must choose a category, or `any` for open requests); price, stock, and budget filter |
| `get_offers` | `GET /pricing` | List and member prices; offers sign-in to non-members |
| `find_orders` | `GET /oms/customers/{id}/orders` | Only this customer's orders; sign-in required first |
| `check_exchange` | `GET /oms/customers/{id}/orders`, `POST /returns/quotes`, `GET /returns/policy` | Window, final sale, prior requests, size, replacement stock; attaches an eligible quote as the proposal |
| `check_refund` | `GET /oms/customers/{id}/orders`, `POST /returns/quotes`, `GET /returns/policy` | Window, final sale, prior requests, refund amount; attaches an eligible quote as the proposal |
| `get_store_policy` | `GET /returns/policy` | Policy text from the returns service |
| `offer_bundle` | `GET /pricing/bundles/{product_id}` | The item that pairs with the product the shopper chose, its bundle price, and a member's loyalty points; attaches the offer to the reply |
| `hand_off_to_human` | `POST /support/cases` | Opens a case for a person to follow up |

The agent's final message is the reply. Everything structured in the merchant's PAP
message (product cards, the proposal, a sign-in request, the situation shown in the
timeline) comes from what the tools recorded, not from the model's text. When a
backoffice call fails, the model sees only that the system is unavailable, never URLs,
customer IDs, or other system details.

## Approval and fulfillment

1. The agent calls `check_exchange`, and the returns service quotes eligible terms. The
   tool attaches the quote to the reply as the proposal.
2. The merchant loads the quote, builds an Operations v3 proposal with a new revision and
   a 15-minute expiry, and sends it to Poppy.
3. The shopper approves in Poppy. The merchant checks the approver is the user, the
   operation and revision match, and the proposal hasn't expired. An expired or changed
   proposal is quoted again, and nothing changes.
4. `fulfill()` runs the writes in a fixed order, each with an idempotency key derived
   from the operation and revision:
   - Exchange: reserve the replacement in inventory, then record the exchange in the OMS.
   - Return: record the return in the OMS, then issue the refund in payments.
5. Retrying an approval replays the same keys, so nothing is applied twice. If the writes
   had already started, a retry finishes them with the same keys even after the
   proposal expires. The OMS accepts a return or exchange only when it matches an
   eligible quote for that order line, and allows one per line.

## Bundle offers

When the shopper chooses a product in Poppy, Poppy tells the retailer and sends the
product ID in the message's `data.chosen_product`. The merchant binds it to the agent's
tools the way it binds the customer, and the agent calls `offer_bundle`:

1. Pricing looks up the product's pairing, such as Classic Denim Jeans for the Classic
   Tee. Pairings are a merchandising rule in `src/merchant/domain/checkout/bundles.py`.
2. The paired item gets 30% off. A signed-in member also puts a fixed balance of 1,000
   loyalty points ($10) toward it. The discount never takes the item below its margin
   floor, and the demo balance never changes.
3. The tool attaches the offer to the reply in code. The merchant checks that the
   pairing matches the rule, then sends both product cards and the bundle terms to
   Poppy, which shows an offer card: add both, or keep only the chosen product.
4. The shopper answers with the card's buttons or in their own words. For a written
   answer, Poppy's routing step reads the offer's summary and returns whether the
   shopper takes both items or only the chosen product. Poppy sends that as
   `data.offer_accepted`, the way an approval travels as structured data. The merchant
   keeps the open offer on the conversation, so its code, not a model, takes the items
   from the offer and sends them to Poppy, which opens checkout. The reply stage only
   words the outcome.
5. Checkout applies the same rule to any PAP checkout that holds a product and its
   pairing, so the price the agent quoted is the price at checkout. Each item gets the
   best of the promotion agent's discount, the member price, and the bundle price,
   never more than one.

The offer is a pricing rule, not a stored quote, so it doesn't expire and can't be
negotiated. To negotiate, store each offer like a returns quote and have checkout
redeem it by ID.

## Tracing

The merchant agent runs as its own service (`merchant`, port 8007) with its own Phoenix
project, `merchant-agent`, apart from Poppy's `poppy-agent`. Each turn is a
`merchant_agent` span with every Nemotron call, tool call, and tool result under it, and
the turn's findings as metadata. Each PAP conversation is a session. See
[Tracing with Phoenix](../../src/agents/README.md#tracing-with-phoenix).

## Replacing the mock

- **Same contract, different host.** Point `BACKOFFICE_URL` at a gateway that serves the
  same endpoints in front of your systems. Set it for both the merchant and the agents
  service. When it is set, the merchant no longer mounts its mock routes, and both send
  `BACKOFFICE_API_KEY` in the `X-Backoffice-Key` header. Change the key from the demo
  default for any shared deployment.
- **Different contract.** Change the methods in
  `src/agents/commerce_agents/backoffice.py` (agent reads and quotes) and
  `src/merchant/protocols/poppy/order_service.py` (merchant writes) to call your APIs.
  The tools and the approval flow stay the same.
- **More systems.** Add a client method and a tool. Keep each tool coarse, and keep the
  tool count near ten. Beyond that, split the agent into sub-agents.

## Limits of this iteration

- The agent's reply is model-written. It could misdescribe an outcome. The proposal card
  shows the binding terms, which code built from the quote.
- The backoffice trusts the agents service on the internal network with one shared key.
  It does not verify the customer itself.
- ReAct takes several model calls per turn, so turns are slower than the fixed workflow
  it replaces. The loop is capped at six model turns.

## Design note: why the check tools attach the proposal

An earlier version had a separate `propose` tool, so the model decided whether to attach
an eligible quote. Nemotron sometimes asked the shopper for permission to prepare it
instead, which left no approval card. Attaching the quote in the check tool makes this
deterministic.

## Next steps

- **Guardrails.** Add input and output rails (NeMo Guardrails): topic control, PII
  redaction, and prompt-injection checks on tool results that contain customer-written
  text, such as order notes or reviews. NeMo Relay's middleware for model and tool calls
  is another option here.
- **Least-privilege credentials.** Give the agent a read-and-quote key and the
  merchant's fulfillment a separate write key, or pass a scoped on-behalf-of token so
  the backoffice verifies the customer itself.
- **Step-up checks for risky actions.** Refunds over a limit, address changes, and
  serial-return patterns call a fraud service or ask for extra verification.
- **Durable fulfillment.** Run the writes in a workflow engine or queue with
  retries and compensation, such as releasing a reservation when the OMS step fails.
- **Rules owned by the business.** Move the return policy from a JSON fixture to a
  rules engine or an admin tool that business teams edit.
- **Evals.** Add scenario evals before each release, with Poppy's client model
  playing the shopper, and track resolution rate, escalations, and wrong actions from
  the Phoenix traces.
- **Customer context.** Give the agent order history, past support cases, and
  loyalty tier.
- **Model routing and cost.** Route routine turns to a smaller Nemotron model and
  hard ones to a larger model.
- **Channel-independent agent core.** Serve the same merchant agent from web chat,
  email, and voice as well as PAP, with the protocol as one adapter.
- **Notifications and CRM.** Send confirmations and record each conversation as a
  case that human agents can see.
- **Promotions.** Let `get_offers` return active promotions from the pricing service,
  not only member prices.
