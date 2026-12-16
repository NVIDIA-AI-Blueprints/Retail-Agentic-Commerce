# Feature 17: UCP Protocol Integration

**Priority**: P1

**Status**: 🟡 In Progress (Phase 5 complete through 5C; Phase 6 fulfillment deferred)

**Dependencies**: Features 3, 4, 5, 6, 7, 8

---

## Overview

Implement the **Universal Commerce Protocol (UCP)** alongside the existing ACP implementation to demonstrate production-grade dual protocol support. UCP is an industry-standard protocol co-developed by major commerce platforms (Shopify, Etsy, Wayfair, Target, Walmart, etc.) for agentic commerce.

This feature adds UCP-compliant endpoints that share the same intelligent agent layer (NAT agents) and backend services with ACP, showcasing how merchants can support multiple protocols simultaneously without duplicating business logic.

> **Transport Decision:** UCP integration uses **A2A (Agent-to-Agent) transport only**. The UCP spec defines multiple transports (REST, A2A, MCP, Embedded); this implementation uses A2A exclusively as it is the natural fit for agent-to-agent communication. The REST transport was removed after Phase 4 to keep the implementation focused.

> **Note:** UCP integration focuses on the **native merchant backend flow** only. The Apps SDK mode continues to use ACP exclusively.

---

## Phase Progress

| Phase | Description | Status |
|-------|-------------|--------|
| **Phase 1** | Discovery Endpoint (`GET /.well-known/ucp`) | ✅ Complete |
| **Phase 2** | A2A Checkout + Checkout-Only Capability Negotiation | ✅ Complete |
| **Phase 3** | A2A Transport (JSON-RPC 2.0) | ✅ Complete |
| **Phase 4** | Full Capability Negotiation (extension pruning) + REST removal | ✅ Complete |
| **Phase 5** | Frontend Protocol Toggle + Basic UCP Routing + UCP post-purchase webhook UI bridge + metadata visibility parity | ✅ Complete (Phase 5A + 5B + 5C) |
| **Phase 6** | Fulfillment Extension (`dev.ucp.shopping.fulfillment`) | 🔲 Planned |

### Phase 6: Fulfillment Extension (Deferred)

The `dev.ucp.shopping.fulfillment` extension requires modeling:
- **Destinations**: Shipping addresses with UCP schema (`street_address`, `address_locality`, etc.)
- **Fulfillment Groups**: Business-generated packages grouping line items
- **Fulfillment Options**: Selectable shipping options with pricing (`totals[]`)
- **Option Selection**: `selected_destination_id`, `selected_option_id` handling

This is deferred until Phase 6 to keep scope tight and avoid advertising unsupported capability surface.

### Phase 1 Deliverables (Complete)

| File | Description |
|------|-------------|
| `src/merchant/protocols/ucp/api/routes/discovery.py` | Discovery endpoint (public, no auth) |
| `src/merchant/protocols/ucp/api/schemas/checkout.py` | UCP profile and checkout wire schemas |
| `src/merchant/protocols/ucp/services/negotiation.py` | `build_business_profile()` helper |
| `src/merchant/config.py` | UCP configuration fields |
| `src/merchant/main.py` | Register UCP discovery router |
| `tests/merchant/api/test_ucp_discovery.py` | 11 unit tests |
| `AGENTS.md`, `README.md`, `env.example` | Documentation updates |

- Ruff linting and Pyright type checking passed

### Phase 2-3 Deliverables (Complete)

| File | Description |
|------|-------------|
| `src/merchant/protocols/ucp/api/routes/a2a.py` | A2A JSON-RPC 2.0 endpoint (`POST /a2a`) |
| `src/merchant/protocols/ucp/api/routes/agent_card.py` | Agent Card discovery (`GET /.well-known/agent-card.json`) |
| `src/merchant/protocols/ucp/api/schemas/a2a.py` | Pydantic schemas for A2A messages and parts |
| `src/merchant/protocols/ucp/services/a2a_transport.py` | A2A service layer: action routing, context management, idempotency, agent card builder |
| `src/merchant/protocols/ucp/api/schemas/checkout.py` | Checkout request/response schemas |
| `src/merchant/protocols/ucp/services/negotiation.py` | Capability negotiation, profile caching, transformations |
| `src/merchant/domain/checkout/service.py` | Shared protocol-agnostic checkout business logic |
| `src/merchant/db/models.py` | Added `protocol` field to CheckoutSession |
| `src/merchant/main.py` | Registered A2A and Agent Card routers |
| `tests/merchant/api/test_ucp_a2a.py` | 21 unit tests covering all actions and error cases |

- JSON-RPC 2.0 `message/send` method with structured DataPart actions
- Required header validation (`UCP-Agent`, `X-A2A-Extensions`) with JSON-RPC error codes
- 7 checkout actions: `create_checkout`, `add_to_checkout`, `remove_from_checkout`, `update_checkout`, `get_checkout`, `complete_checkout`, `cancel_checkout`
- contextId-to-session mapping for multi-turn conversations
- messageId-based idempotency via existing `IdempotencyStore`
- Agent Card with map-keyed capabilities per `checkout-a2a.md`
- Real capability negotiation (checkout-only in Phase 2, full in Phase 4)
- In-memory profile caching (10 min TTL)
- Ruff linting and Pyright type checking passed

### Phase 4 Deliverables (Complete)

| File | Description |
|------|-------------|
| `src/merchant/protocols/ucp/api/schemas/checkout.py` | Multi-parent extends, UCPMessageSeverity + severity field, payment_handlers in UCPResponseMetadata |
| `src/merchant/protocols/ucp/services/negotiation.py` | NegotiationFailureError, full intersection with per-cap version compat, iterative extension pruning, response filtering, severity mapping, payment_handlers param; A2A-only discovery (REST transport removed) |
| `src/merchant/config.py` | Added ucp_continue_url setting; removed ucp_service_path (was REST-only) |
| `src/merchant/protocols/ucp/services/a2a_transport.py` | negotiate_a2a_capabilities returns tuple, NegotiationFailureError support, payment_handlers through dispatch chain |
| `src/merchant/protocols/ucp/api/routes/a2a.py` | NegotiationFailureError -> JSON-RPC result (not error), payment_handlers unpacking |
| `tests/merchant/api/test_ucp_negotiation.py` | 24 unit tests: intersection, pruning, multi-parent, transitive, filtering, version compat, failure paths, severity, payment_handlers |
| `tests/merchant/api/test_ucp_a2a.py` | Updated response shape assertions for payment_handlers, A2A-only discovery |
| `tests/merchant/api/test_ucp_discovery.py` | Updated for A2A-only transport |

- Spec-compliant three-step intersection algorithm (intersection, iterative pruning, response filtering)
- Negotiation failure responses return JSON-RPC result per spec (CAPABILITIES_INCOMPATIBLE, VERSION_UNSUPPORTED)
- Discovery failures remain as JSON-RPC errors
- Per-capability version compatibility checks
- Multi-parent extension support (str | list[str])
- Severity field populated on all error messages
- Payment handlers included in every checkout response
- **REST transport removed** -- UCP uses A2A transport exclusively
- Deleted: `src/merchant/api/routes/ucp/checkout.py`, `tests/merchant/api/test_ucp_checkout.py`
- Ruff linting and Pyright type checking passed

### Phase 5A Deliverables (Complete - Minimal UI Integration)

| File | Description |
|------|-------------|
| `src/ui/components/business/BusinessPanel.tsx` | Added Merchant panel protocol tabs (`ACP` / `UCP`) and protocol-aware panel copy |
| `src/ui/app/page.tsx` | Added shared protocol state between Merchant and Client panels |
| `src/ui/components/agent/AgentPanel.tsx` | Wired protocol into checkout flow; reset flow on protocol switch |
| `src/ui/hooks/useCheckoutFlow.ts` | Protocol-aware checkout calls/logging and UCP context propagation |
| `src/ui/lib/api-client.ts` | Added UCP A2A adapter and protocol-aware checkout methods |
| `src/ui/app/api/proxy/merchant/[...path]/route.ts` | Forwarded `UCP-Agent` and `X-A2A-Extensions` headers |
| `src/ui/types/index.ts` | Added `CheckoutProtocol`, optional `ucpContextId`, `continue_url` fields |
| `src/ui/components/agent/ModeTabSwitcher.tsx` | Updated client mode label from `Native ACP` to `Native` |
| `src/ui/lib/api-client.test.ts` | Added protocol routing + A2A parsing tests |
| `src/ui/hooks/useCheckoutFlow.test.ts` | Added UCP routing/context coverage |
| `src/ui/components/business/BusinessPanel.test.tsx` | Added ACP/UCP tab rendering assertions |
| `src/ui/app/api/proxy/merchant/__tests__/route.test.ts` | Added header forwarding assertions for UCP headers |

- UI quality gates passed in `src/ui`: `pnpm test:run`, `pnpm lint`, `pnpm format:check`, `pnpm typecheck`
- Phase 5A intentionally shipped minimal UCP observability; metadata parity completed in Phase 5C below

### Phase 5B Deliverables (Complete - UCP Post-Purchase UI Bridge)

| File | Description |
|------|-------------|
| `src/ui/app/api/webhooks/ucp/route.ts` | Added UCP order webhook receiver (`POST/GET/DELETE /api/webhooks/ucp`) for `dev.ucp.shopping.order` events |
| `src/ui/lib/webhook-emitter.ts` | Extended webhook event contract with protocol source (`acp` / `ucp`) |
| `src/ui/components/WebhookToAgentActivityBridge.tsx` | Protocol-aware webhook log routing in Merchant Activity (`/api/webhooks/acp` vs `/api/webhooks/ucp`) |
| `src/ui/components/WebhookToAgentActivityBridge.test.tsx` | Added regression test that UCP shipping updates log `/api/webhooks/ucp` |

- UCP post-purchase events now flow into the same Agent Activity + notification UX as ACP
- Merchant Activity no longer hardcodes `/api/webhooks/acp` for UCP events

### Phase 5C Deliverables (Complete - UCP Metadata Visibility + Order Mapping)

| File | Description |
|------|-------------|
| `src/ui/lib/api-client.ts` | Preserves backend `order` payload in UCP complete responses and exposes UCP metadata fields (`ucpRawStatus`, platform profile URL, payment handler IDs/namespaces) |
| `src/ui/hooks/useCheckoutFlow.ts` | Formats UCP protocol summaries with raw status + negotiated metadata in Merchant timeline |
| `src/ui/types/index.ts` | Extends checkout response typing with optional UCP metadata fields for protocol visualization |
| `src/ui/lib/api-client.test.ts` | Adds regression assertions for UCP order mapping and metadata extraction |
| `src/ui/hooks/useCheckoutFlow.test.ts` | Adds UCP log-summary metadata coverage (handlers/profile/raw status) |

- Fixed completed-order mismatch by removing synthetic UCP order IDs in UI normalization
- Merchant UCP timeline now displays payment handlers and platform profile URL

### Backend File Structure (Post-Refactor)

```text
src/merchant/
├── domain/
│   └── checkout/
│       ├── models.py
│       ├── calculations.py
│       └── service.py
├── protocols/
│   ├── acp/
│   │   ├── api/
│   │   │   ├── routes/checkout.py
│   │   │   └── schemas/checkout.py
│   │   └── services/
│   │       ├── webhook_delivery.py
│   │       └── post_purchase_webhook.py
│   └── ucp/
│       ├── api/
│       │   ├── routes/
│       │   │   ├── discovery.py
│       │   │   ├── agent_card.py
│       │   │   └── a2a.py
│       │   └── schemas/
│       │       ├── checkout.py
│       │       └── a2a.py
│       └── services/
│           ├── negotiation.py
│           ├── a2a_transport.py
│           ├── webhook_delivery.py
│           └── post_purchase_webhook.py
```

### Schema Contract Strategy (Hybrid SDK Adoption)

The UCP schema layer now uses a **hybrid strategy**:

- `src/merchant/protocols/ucp/api/schemas/checkout.py` is the compatibility bridge for current
  wire contracts while importing and using UCP SDK-compatible models as canonical schema
  dependency.
- Existing API wire payloads remain unchanged for discovery and A2A checkout
  responses to avoid UI/integration regressions.
- `src/merchant/protocols/ucp/services/negotiation.py` validates both business discovery profiles and
  checkout responses against SDK-backed models via bridge adapters before
  returning payloads.

This keeps protocol behavior stable while moving schema authority to the SDK.

---

## User Experience

> **Later change:** The ACP/UCP toggle described in this section was removed when the [Poppy shopping demo](#poppy-shopping-demo) was added. The checkout protocol now follows the client mode: Poppy checks out over UCP, and the ACP tab and Apps SDK use ACP. The merchant panel's ACP and UCP tabs only filter the logged requests.

**The client agent flow remains identical.** The only change is a **protocol toggle** in the Merchant Activity Panel:

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        MERCHANT ACTIVITY PANEL                           │
│  ┌────────────────┬────────────────┐                                    │
│  │     [ACP]      │     [UCP]      │  ← Protocol Toggle                 │
│  └────────────────┴────────────────┘                                    │
│                                                                          │
│  When ACP selected:                    When UCP selected:                │
│  - POST /checkout_sessions             - POST /a2a (JSON-RPC 2.0)       │
│  - ACP status values                   - UCP status values               │
│  - ACP response format                 - UCP response via A2A DataPart   │
│                                                                          │
│  ✓ Same client agent UI                ✓ Same client agent UI           │
│  ✓ Same NAT agents (Promo/Reco/Post)   ✓ Same NAT agents                │
│  ✓ Same PSP payment flow               ✓ Same PSP payment flow          │
└─────────────────────────────────────────────────────────────────────────┘
```

**Key Points:**
- **Client Agent flow is unchanged** - same product cards, checkout modal, shipping selection
- **Toggle switches backend protocol** - Merchant Panel tab determines which endpoints are called
- **UCP uses A2A transport** - all checkout operations go through `POST /a2a` with JSON-RPC 2.0
- **Merchant Activity Panel visualization** - shows ACP or UCP protocol events based on active tab
- **Agents and payments are shared** - same NAT agents, same PSP vault tokens

---

## Goals

1. Implement UCP v2026-01-23 specification alongside existing ACP v2026-01-16
2. Add UCP discovery endpoint for profile negotiation
3. Implement A2A transport for agent-to-agent UCP communication (JSON-RPC 2.0)
4. Implement capability negotiation with platform profiles
5. Add UCP tab to Merchant Activity Panel for protocol event visualization
6. Ensure NAT agents serve both protocols through shared business logic layer
7. Support UCP payment handler specifications

---

## Scope

### In Scope
- **Protocol toggle** in Merchant Activity Panel (ACP ↔ UCP tabs)
- UCP discovery endpoint (`GET /.well-known/ucp`)
- **A2A transport** for agent-to-agent communication (JSON-RPC 2.0) -- sole UCP transport
- Agent Card discovery (`GET /.well-known/agent-card.json`)
- Capability negotiation algorithm (intersection, extension pruning)
- UCP-specific status values (`incomplete`, `requires_escalation`, `ready_for_complete`, `complete_in_progress`, `completed`, `canceled`)
- `continue_url` handoff rules for `requires_escalation`
- UCP response metadata (`ucp` object with negotiated capabilities)
- Platform profile fetching and validation
- Payment handler specifications in UCP format
- Merchant Activity Panel UCP tab with A2A protocol visualization
- Shared agent invocation for both protocols
- **Same client agent UI** - no changes to native checkout flow
- **Same NAT agents** - Promotion, Recommendation, Post-Purchase
- **Same PSP payment flow** - vault tokens, payment intents
- Unit tests for all UCP endpoints (pytest)
- Ruff linting and Pyright type checking compliance

### Out of Scope
- UCP REST transport (intentionally excluded -- A2A only)
- UCP Cart capability (future enhancement)
- UCP Order capability (future enhancement)
- UCP Identity Linking (OAuth) capability
- UCP Embedded transport (iframe-based)
- UCP MCP transport (Model Context Protocol for UCP - Apps SDK uses MCP separately)
- AP2 Mandates extension (cryptographic authorization)

### Deferred to Phase 6
- **Fulfillment Extension** (`dev.ucp.shopping.fulfillment`) - Requires modeling destinations, groups, and option selection per UCP spec. Will be negotiated and returned in responses once implemented.

---

## Technical Design

### Architecture

```
┌─────────────────────────────────────────────────────────────┐
│              PROTOCOL ROUTER LAYER                          │
│                                                              │
│  ┌──────────────────────┐     ┌──────────────────────────┐ │
│  │   ACP Endpoints      │     │   UCP Endpoints          │ │
│  │                      │     │                          │ │
│  │  /checkout_sessions  │     │  /.well-known/ucp        │ │
│  │  (REST)              │     │  /.well-known/agent-card │ │
│  │                      │     │  /a2a (JSON-RPC 2.0)     │ │
│  │  Header:             │     │  Header:                 │ │
│  │  API-Version         │     │  UCP-Agent: profile="..." │ │
│  └──────────┬───────────┘     └──────────┬───────────────┘ │
│             │                            │                  │
└─────────────┼────────────────────────────┼──────────────────┘
              │                            │
              └────────────┬───────────────┘
                           │
┌──────────────────────────▼───────────────────────────────────┐
│         SHARED BUSINESS LOGIC LAYER                          │
│                                                              │
│  ┌──────────────────────────────────────────────────────┐  │
│  │  Checkout Service (Protocol-Agnostic)                │  │
│  │  - Session management                                │  │
│  │  - Cart operations                                   │  │
│  │  - Totals calculation                                │  │
│  │  - Validation                                        │  │
│  └──────────────┬───────────────────────────────────────┘  │
│                 │                                           │
│  ┌──────────────▼───────────────────────────────────────┐  │
│  │  NAT Agents (Protocol-Agnostic)                      │  │
│  │  - Promotion Agent (3-layer hybrid)                  │  │
│  │  - Recommendation Agent (ARAG)                       │  │
│  │  - Post-Purchase Agent (multilingual)                │  │
│  └──────────────┬───────────────────────────────────────┘  │
│                 │                                           │
└─────────────────┼───────────────────────────────────────────┘
                  │
┌─────────────────▼───────────────────────────────────────────┐
│              DATA LAYER (SQLite)                             │
│  - Products                                                  │
│  - Checkout Sessions (protocol field: "acp" | "ucp")        │
│  - Orders                                                    │
└──────────────────────────────────────────────────────────────┘
```

### UCP Endpoints

| Endpoint | Method | Purpose | Headers |
|----------|--------|---------|---------|
| `/.well-known/ucp` | GET | UCP profile discovery | None |
| `/.well-known/agent-card.json` | GET | A2A Agent Card discovery | None |
| `/a2a` | POST | A2A JSON-RPC 2.0 (all checkout operations) | `UCP-Agent`, `X-A2A-Extensions` |

### A2A Checkout Actions

| Action | Description |
|--------|-------------|
| `create_checkout` | Create a new checkout session |
| `get_checkout` | Retrieve checkout state |
| `add_to_checkout` | Add items to existing checkout |
| `remove_from_checkout` | Remove items from checkout |
| `update_checkout` | Full replacement update |
| `complete_checkout` | Place the order (with payment DataPart) |
| `cancel_checkout` | Cancel session |

### Capability Negotiation Flow

```
Platform Request (A2A message/send)
  ↓
Extract UCP-Agent header: profile="https://platform.example/profile.json"
  ↓
Fetch Platform Profile (HTTP GET)
  ↓
Parse Platform Capabilities
  ↓
Load Business Profile (static or cached)
  ↓
Compute Capability Intersection
  - Include capabilities present in both profiles
  - Per-capability version check (platform <= business)
  - Remove extensions whose parents aren't in intersection
  - Repeat until stable
  ↓
Result: Negotiated Capabilities
  ↓
Include in Every A2A Response (ucp.capabilities + payment_handlers)
  - Only negotiated capabilities relevant to the operation (checkout + extensions)
```

### A2A Transport (Agent-to-Agent)

The A2A transport uses JSON-RPC 2.0 for structured agent communication. All UCP checkout operations go through `POST /a2a`.

```
┌─────────────────────────────────────────────────────────────────────────┐
│                       A2A TRANSPORT FLOW                                 │
│                                                                          │
│   Client Agent                          Merchant Backend                 │
│        │                                       │                         │
│        │  JSON-RPC 2.0 Request                │                         │
│        │  ──────────────────────────────────▶ │                         │
│        │  {                                    │                         │
│        │    "jsonrpc": "2.0",                 │                         │
│        │    "id": "req_123",                  │                         │
│        │    "method": "message/send",         │                         │
│        │    "params": {                       │                         │
│        │      "message": {                    │                         │
│        │        "parts": [{                   │                         │
│        │          "data": { "action": "create_checkout", ... }          │
│        │        }]                            │                         │
│        │      }                               │                         │
│        │    }                                  │                         │
│        │  }                                    │                         │
│        │                                       │                         │
│        │  JSON-RPC 2.0 Response               │                         │
│        │  ◀────────────────────────────────── │                         │
│        │  {                                    │                         │
│        │    "jsonrpc": "2.0",                 │                         │
│        │    "id": "req_123",                  │                         │
│        │    "result": {                       │                         │
│        │      "parts": [{                     │                         │
│        │        "data": { "a2a.ucp.checkout": { ... } }                 │
│        │      }]                              │                         │
│        │    }                                  │                         │
│        │  }                                    │                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### Status Mapping

| UCP Status | ACP Equivalent | Description |
|------------|----------------|-------------|
| `incomplete` | `not_ready_for_payment` | Missing required data |
| `requires_escalation` | N/A (new concept) | Buyer input/review required; use `continue_url` |
| `ready_for_complete` | `ready_for_payment` | Ready to place order |
| `complete_in_progress` | `in_progress` | Processing completion |
| `completed` | `completed` | Order placed successfully |
| `canceled` | `canceled` | Session canceled |

---

## Implementation Tasks

### Backend Tasks

1. **Create UCP Router Module** (`src/merchant/protocols/ucp/api/routes/`)
   - [x] `discovery.py` - UCP profile endpoint ✅ Phase 1
   - [x] `a2a.py` - A2A transport endpoints (JSON-RPC 2.0) ✅ Phase 3
   - [x] `agent_card.py` - Agent Card discovery ✅ Phase 3
   - [x] Full capability negotiation in `ucp.py` ✅ Phase 4

2. **Implement A2A Transport** (`src/merchant/protocols/ucp/api/routes/a2a.py`) ✅ Phase 3
   - [x] JSON-RPC 2.0 request parsing
   - [x] Method routing (action-based via DataPart)
   - [x] Response formatting (JSON-RPC 2.0)
   - [x] Error handling with JSON-RPC error codes

3. **Implement UCP Discovery** ✅ Phase 1 Complete
   - [x] Static business profile configuration (A2A transport only)
   - [x] Capability declarations (checkout, fulfillment, discount)
   - [x] Payment handler specifications
   - [x] Signing keys for webhooks

4. **Implement Capability Negotiation** ✅ Phase 4
   - [x] Platform profile fetching (HTTP GET)
   - [x] Profile caching strategy
   - [x] Full intersection algorithm with per-capability version checks
   - [x] Iterative extension pruning logic
   - [x] Response capability filtering (checkout-relevant only)

5. **Add Protocol Abstraction Layer**
   - [x] Transform internal format to UCP responses
   - [x] Inject negotiated capabilities in responses
   - [x] Handle UCP-specific status values
   - [x] Include payment_handlers in every response

6. **Update Database Schema**
   - [x] Add `protocol` field to checkout_sessions table ("acp" | "ucp")

### Frontend Tasks

1. **Add Protocol Toggle to Merchant Activity Panel**
   - [x] Tab switcher component (ACP | UCP) ✅ Phase 5A
   - [x] Toggle determines which backend protocol is used ✅ Phase 5A
   - [x] Protocol state shared with Client Agent via context/API ✅ Phase 5A

2. **UCP Event Log Display**
   - [x] A2A operation event visualization (`/a2a`, action summary, status) ✅ Phase 5A
   - [x] Capability negotiation visualization (status summaries include negotiated capability names) ✅ Phase 5A
   - [x] Payment handler display ✅ Phase 5C
   - [x] UCP-specific status values mapped for native flow compatibility ✅ Phase 5A

3. **Update Protocol Logger**
   - [x] Detect UCP vs ACP protocol from active panel mode and request path ✅ Phase 5A
   - [x] Format UCP-specific metadata (`ucp` object) ✅ Phase 5C
   - [x] Display negotiated capabilities in UCP status summaries ✅ Phase 5A
   - [x] Route post-purchase webhook log entries to protocol-specific endpoint (`/api/webhooks/acp` vs `/api/webhooks/ucp`) ✅ Phase 5B
   - [x] Show platform profile URL ✅ Phase 5C

4. **Client Agent Integration** (No UI changes - same native flow)
   - [x] Read active protocol from Merchant Panel toggle ✅ Phase 5A
   - [x] Send `UCP-Agent` header when UCP is active ✅ Phase 5A
   - [x] Route requests to `/a2a` endpoint when UCP is active ✅ Phase 5A
   - [x] Handle UCP-specific status values and messages ✅ Phase 5A
   - [x] Receive and process UCP order webhooks at `/api/webhooks/ucp` for post-purchase events ✅ Phase 5B

5. **UCP Post-Purchase Integration**
   - [x] Negotiate `dev.ucp.shopping.order` and capture `config.webhook_url` when provided ✅ Phase 5B
   - [x] Trigger post-purchase agent on UCP checkout completion via background task ✅ Phase 5B
   - [x] Dispatch UCP order webhook to negotiated URL or `UCP_ORDER_WEBHOOK_URL` fallback ✅ Phase 5B

### Testing Tasks (Mandatory per `skills/features/SKILL.md`)

1. **Unit Tests** (`tests/merchant/test_ucp_*.py`)
   - [x] `test_ucp_discovery.py` - Discovery endpoint tests ✅ Phase 1
   - [x] `test_ucp_a2a.py` - A2A transport tests (JSON-RPC 2.0) ✅ Phase 3
   - [x] `test_ucp_negotiation.py` - Capability negotiation tests ✅ Phase 4
   - [x] Happy path, edge cases, failure cases ✅ Phase 4

2. **Linting & Type Checking** ✅
   - [x] `ruff check src/merchant/protocols/ucp/`
   - [x] `ruff format src/merchant/protocols/ucp/`
   - [x] `pyright src/merchant/protocols/ucp/`

3. **Integration Tests**
   - [x] End-to-end UCP checkout flow via A2A ✅ Phase 5C
   - [x] A2A transport with NAT agents ✅ Phase 5C (promotion + post-purchase in native flow)
   - [x] Protocol toggle behavior (UI protocol state/reset coverage) ✅ Phase 5A
   - [x] UCP complete_checkout selects negotiated/fallback order webhook URL ✅ Phase 5B

---

## Testing Strategy

### Unit Tests

1. **Capability Negotiation Tests** ✅ Phase 4
   - [x] Test intersection with matching capabilities
   - [x] Test extension pruning (orphaned extensions)
   - [x] Test multi-parent extensions
   - [x] Test transitive pruning chains
   - [x] Test per-capability version compatibility
   - [x] Test platform profile fetching errors

2. **A2A Endpoint Tests** ✅ Phase 3
   - [x] Test create checkout via A2A
   - [x] Test add/remove/update checkout
   - [x] Test complete checkout with payment DataPart
   - [x] Test cancel checkout

3. **Negotiation Failure Tests** ✅ Phase 4
   - [x] CAPABILITIES_INCOMPATIBLE returns JSON-RPC result (not error)
   - [x] VERSION_UNSUPPORTED returns JSON-RPC result (not error)
   - [x] Discovery failures return JSON-RPC errors

4. **Response Shape Tests** ✅ Phase 4
   - [x] Test error message severity mapping
   - [x] Test payment_handlers in response
   - [x] Test response capability filtering

### Integration Tests

1. **End-to-End UCP Flow**
   - [x] Create session via A2A with platform profile ✅ Phase 5C
   - [x] Verify capability negotiation ✅ Phase 5C
   - [x] Complete with payment instrument ✅ Phase 5C
   - [x] Verify order created ✅ Phase 5C

2. **Agent Integration**
   - [x] Verify Promotion Agent invoked for UCP sessions ✅ Phase 5C
   - [x] Recommendation Agent invocation is out-of-scope for native UCP checkout path (covered in Apps SDK/search flows)
   - [x] Verify Post-Purchase Agent triggers for UCP orders ✅ Phase 5B

---

## Runtime Verification Evidence (2026-02-13)

- Health checks:
  - `curl http://localhost:3000` → HTTP `200`
  - `curl http://localhost:8000/health` → HTTP `200`
  - `curl http://localhost:8001/health` → HTTP `200`
  - `curl http://localhost:2091/health` → HTTP `200`
- Discovery:
  - `GET http://localhost:8000/.well-known/ucp` → HTTP `200` with A2A transport + payment handlers
- Chrome MCP end-to-end UCP flow:
  - Merchant protocol tab switched to `UCP`
  - `POST /api/proxy/merchant/a2a` create/update/complete → HTTP `200`
  - `POST /api/proxy/psp/agentic_commerce/delegate_payment` → HTTP `201`
  - Merchant timeline shows UCP action logs and status transitions
  - `GET /api/webhooks/ucp` contains UCP post-purchase event with `protocol: "ucp"`
  - `GET /api/webhooks/acp` remains empty for the same UCP session

---

## Acceptance Criteria

### Business Requirements
- [x] UCP discovery endpoint returns valid business profile (A2A transport) ✅ Phase 1
- [x] Platform profile is fetched and validated on each request ✅ Phase 4
- [x] Capability negotiation correctly computes intersection ✅ Phase 4
- [x] Orphaned extensions are removed from negotiated capabilities ✅ Phase 4
- [x] Native UCP checkout invokes shared NAT agents used in this flow (Promotion + Post-Purchase) ✅ Phase 5C
- [x] Payment handler specifications are advertised in profile ✅ Phase 1
- [x] UCP checkout flow completes successfully via A2A ✅ Phase 5C

### Technical Requirements
- [x] A2A endpoint handles all checkout operations via JSON-RPC 2.0
- [x] UCP responses include `ucp` metadata object with capabilities + payment_handlers
- [x] UCP status values match specification
- [x] UCP error messages include severity field
- [x] Platform profile is cached with appropriate TTL
- [x] Per-capability version compatibility is validated
- [x] UCP sessions are stored with `protocol: "ucp"` field

### UI Requirements
- [x] Merchant Activity Panel has UCP tab ✅ Phase 5A
- [x] UCP tab displays A2A operation events in the protocol timeline ✅ Phase 5A
- [x] UCP tab shows capability negotiation results (capability names in update/create summaries) ✅ Phase 5A
- [x] Protocol logger distinguishes UCP from ACP events ✅ Phase 5A
- [x] Agent Activity panel shows agent decisions for both protocols (shared flow) ✅ Phase 5A
- [x] UCP post-purchase webhook events are logged as `POST /api/webhooks/ucp` (not ACP) ✅ Phase 5B

---

## Dependencies

### Required Features
- **Feature 3**: ACP Core Endpoints (shared business logic)
- **Feature 4**: API Security (authentication, validation)
- **Feature 5**: PSP Payments (payment processing)
- **Feature 6**: Promotion Agent (shared agent)
- **Feature 7**: Recommendation Agent (shared agent)
- **Feature 8**: Post-Purchase Agent (shared agent)

### Required Documentation
- `docs/specs/ucp-spec.md` (UCP specification summary)
- Official UCP documentation at https://ucp.dev

---

## Risk Analysis

| Risk | Impact | Mitigation |
|------|--------|------------|
| Platform profile fetch failures | High | Implement caching, retry logic, fallback |
| Capability negotiation bugs | High | Extensive unit tests, reference examples |
| Protocol confusion (ACP vs UCP) | Medium | Clear separation in router layer, protocol field in DB |
| Breaking changes in UCP spec | Medium | Version pinning, monitor spec changes |

---

## Success Metrics

- [x] UCP discovery endpoint returns 200 with valid profile ✅ Phase 1
- [x] Capability negotiation succeeds in 100% of valid cases ✅ Phase 4
- [x] All A2A checkout actions return correct JSON-RPC responses ✅ Phase 5C
- [x] NAT agents respond in <10s for UCP sessions (same as ACP)
- [x] Zero protocol confusion errors in logs
- [x] UCP tab correctly displays full protocol metadata (capabilities/payment handlers) ✅ Phase 5C
- [x] Demo successfully shows dual protocol support (ACP + UCP via A2A) ✅ Phase 5C

---

## Poppy shopping demo

> This section describes a later addition that builds on the UCP checkout above: a shopper's personal agent that talks to the merchant over the Personal Agent Protocol (PAP) and checks out over UCP. The merchant agent and the mock backoffice systems it calls are covered in [Feature 18: Merchant Agent and Backoffice Systems](./feature-18-merchant-agent.md).

The default client tab shows two agents talking over PAP, with Nemotron writing every message. Poppy, the shopper's personal agent, briefs the retailer in the third person, tells the user what it is doing, and interprets the retailer's replies in its own words.

In this demo, Poppy's protocol client runs inside the merchant process (`src/merchant/protocols/poppy/demo.py`) and gets its messages from the Poppy agent service (`poppy` profile, port 8006). It still reaches the merchant only through the public PAP and UCP routes that an external personal agent would use.

**Choosing a retailer.** Poppy keeps a directory of the retailers it can reach; the demo lists one, Larkfield Supply Co. A routing step picks a retailer only when the user's own words name it, or the chat already continues with it, so the model can't choose a store the user never mentioned. Otherwise Poppy answers by itself: it replies to small talk, asks which store a request is for, or says it can't reach a store outside the directory. Poppy then discovers the retailer from its `/.well-known/poppy.json` and checks that the document names the expected domain.

**Merchant agent.** A LangGraph ReAct agent on Nemotron (`merchant` profile, port 8007) answers Poppy. Its tools search the catalog, check member prices, look up orders, ask the returns service whether a return or exchange is eligible, read the store policy, and hand off to support. They read the mock OMS, returns quotes, pricing, and policy, and open support cases; none of them changes an order or moves money. The model only writes the reply; product cards, proposals, and sign-in requests come from tool results. See [Feature 18](./feature-18-merchant-agent.md) for the tools, the backoffice API, and how to replace the mock with your own systems.

**Protocol and checkout.** The demo exchanges signed PAP 1.0 messages and offers Direct Sign-In (OAuth Authorization Code with S256 PKCE) for a seeded member account. The consent card opens in the conversation, and Poppy keeps the access and refresh tokens on the server. Checkout runs over UCP: Poppy calls the merchant's `/a2a` endpoint, the same A2A checkout described above. Every checkout asks the merchant's promotion agent; a signed-in member keeps the quoted member price when it beats the agent's offer. UCP line items carry the agent's decision in an optional `promotion` field, a merchant extension the UCP schema allows.

**Inspecting it.** The merchant panel's **PAP** tab shows a timeline of what the merchant did (discovery, sign-in, proposals, order changes), each step with the agent's tool calls and its HTTP calls. **Agent Activity** streams each PAP message and reply, and the promotion agent's decision at checkout. **Reset chat** starts a new shopper session, which is also a new backoffice customer with fresh orders.

The merchant's OAuth server keeps sign-in state (authorization codes and tokens) in memory, so the demo runs as a single merchant process, and a restart signs the shopper out. Run the UI at `http://localhost:3000` and the merchant at `http://localhost:8000`. For a Docker Compose deployment opened from another host, set `POPPY_PUBLIC_ORIGIN_DOCKER` to the public origin (see [Docker Deployment](../../deploy/docker-deployment.md)).

### Bundle offers

Try “Find a lightweight tee under $35 at Larkfield Supply Co. and check my member price”, sign in, and tap **Buy** on a tee. Poppy tells the retailer which tee the shopper chose, and the merchant agent offers the item it pairs with at a bundle price: 30% off, plus the member's loyalty points. Poppy shows the offer with the two items. **Add both** opens one UCP checkout with both line items, priced by the same rule the agent quoted; the shopper can also keep only the tee. Answering in the chat, such as “just the tee, please”, does the same: Poppy reads the answer and sends it to the merchant as structured data, and the merchant sends back the items to check out. See [Feature 18](./feature-18-merchant-agent.md#bundle-offers).

### Returns and exchanges

Try “Exchange my V-Neck Tee from Larkfield Supply Co. for a medium”. After sign-in, the agent finds the order, asks the returns service for a quote, and attaches it as a [PAP Operations v3 proposal](https://personalagentprotocol.org/docs/1.0/extensions/operations) with the terms and expiration. The shopper approves the exact revision in Poppy. Only then does the merchant (`src/merchant/protocols/poppy/order_service.py`, not the agent) reserve the replacement and record the exchange, or record the return and issue the refund, with idempotency keys, so retrying an approval changes nothing twice. Each order line accepts one return or exchange. The fixture orders also include a final-sale item and an order outside the 30-day window, to show refusals. Refunds and shipments are simulated.

---

## References

- **UCP Specification**: https://ucp.dev
- **UCP Spec Summary**: `docs/specs/ucp-spec.md`
- **ACP Spec**: `docs/specs/acp-spec.md`
- **Project PRD**: `docs/PRD.md`
- **Architecture**: `docs/architecture.md`
- **GitHub**: https://github.com/Universal-Commerce-Protocol/ucp
- **Personal Agent Protocol**: https://personalagentprotocol.org
- **Merchant Agent and Backoffice**: `docs/features/feature-18-merchant-agent.md`
