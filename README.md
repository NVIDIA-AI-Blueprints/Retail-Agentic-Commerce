# NVIDIA AI Blueprint: Retail Agentic Commerce

[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Node.js 20.9+](https://img.shields.io/badge/node-20.9+-green.svg)](https://nodejs.org/)

<div align="center">

![Banner](docs/banner.jpg)

</div>

A reference implementation of the Agentic Commerce Protocol (ACP), Universal Commerce Protocol (UCP), and Personal Agent Protocol (PAP), built for merchant-controlled checkout, payments, and agent orchestration.

The [Personal Agent Protocol specification](https://personalagentprotocol.org) calls the protocol "Poppy" for short; this repo abbreviates it as PAP and uses "Poppy" as the name of the demo's shopper agent.

## Architecture

![Agentic Commerce Diagram](docs/agentic-commerce-diagram.jpeg)

## What You Get

- Merchant API (ACP, UCP discovery/A2A, and PAP conversations with sign-in and approvals)
- PSP service for delegated payment flows
- Apps SDK MCP server + widget
- Commerce agents for promotion, recommendations, search, and post-purchase messaging using LangChain and LangGraph
- Poppy, a personal shopping agent that talks to the merchant's agent over PAP, with returns and exchanges the shopper approves
- A ReAct merchant agent whose tools read replaceable mock backoffice systems (orders, return quotes, pricing, store policy) and open support cases; inventory reservations, order changes, and refunds run in merchant code only after the shopper approves
- Demo UI: a phone client (Poppy, ACP, and an Apps SDK chat) next to merchant and agent activity panels

## Architecture (Default Deployment)

```mermaid
flowchart TB
    subgraph Client["Client Layer"]
        CA["📱 Client Agent<br/>(Poppy · ACP · Apps SDK chat)"]
        subgraph Webhooks["UI Webhook Receivers"]
            WH_ACP["/api/webhooks/acp"]
            WH_UCP["/api/webhooks/ucp"]
            BRIDGE["Webhook → Agent Activity Bridge"]
        end
    end

    subgraph Integration["Integration Options"]
        direction LR
        subgraph PAPL["Personal Agent Protocol Layer"]
            PAP1["PAP: /.well-known/poppy.json"]
            PAP2["PAP: Direct Sign-In<br/>(OAuth + PKCE)"]
            PAP3["PAP: /poppy/conversations<br/>(Operations v3 approvals)"]
        end

        subgraph SDK["Apps SDK Layer"]
            MCP["📦 Apps SDK MCP Server<br/>(Port 2091)"]
            subgraph tools["Entry Point"]
                T1["search-products<br/>(returns widget)"]
            end
            WIDGET["🛒 Autonomous Widget<br/>(cart, checkout, recs)"]
        end

        subgraph Native["Native Protocol Layer"]
            ACP["🔗 ACP REST Transport"]
            UCP["🔗 UCP A2A Transport"]
            subgraph endpoints["Protocol Endpoints"]
                E1["ACP: /checkout_sessions/*"]
                E2["UCP: /.well-known/ucp"]
                E3["UCP: /.well-known/agent-card.json"]
                E4["UCP: /a2a (message/send)"]
            end
        end
    end

    subgraph Backend["Backend Services"]
        MERCHANT["🏪 Merchant API<br/>(Port 8000)"]
        PSP["💳 PSP Service<br/>(Port 8001)"]
        
        subgraph merchant_features["Merchant Features"]
            M1[Products & Sessions]
            M2[Checkout & Promotions]
            M3[Approved Returns & Exchanges]
        end

        subgraph backoffice["Mock Backoffice (/backoffice)"]
            B1[OMS · Inventory · Returns]
            B2[Pricing · Payments · Support]
        end
        
        subgraph psp_features["PSP Features"]
            P1[Payment Delegation]
            P2[Vault Tokens]
            P3[Idempotency]
        end
    end

    subgraph Agents["Commerce Agents"]
        PROMO["🎯 Promotion Agent<br/>(Port 8002)"]
        POST["📨 Post-Purchase Agent<br/>(Port 8003)"]
        RECS["🔍 Recommendation Agent<br/>(Port 8004)"]
        SEARCH["🔎 Search Agent<br/>(Port 8005)"]
        POPPY["🤝 Poppy Agent<br/>(Port 8006)<br/>shopper's personal agent"]
        MAGENT["🛍️ Merchant Agent<br/>(Port 8007)<br/>ReAct agent with<br/>backoffice tools"]
    end

    subgraph NIMs["NVIDIA NIMs"]
        LLM["🧠 Nemotron 3.5 Lightning LLM<br/>(Port 8010)"]
        EMBED["📐 Nemotron 3.5 Embed 1B<br/>(Port 8011)"]
    end

    subgraph Data["Data Stores"]
        SQLITE[("🗄️ SQLite<br/>Application DB")]
        MILVUS[("🧠 Milvus<br/>Vector DB")]
    end

    CA -->|PAP| PAP1
    CA -->|PAP| PAP2
    CA -->|PAP| PAP3
    PAP1 --> MERCHANT
    PAP2 --> MERCHANT
    PAP3 --> MERCHANT
    CA -->|Apps SDK assistant| POPPY
    CA -->|MCP| MCP
    CA -->|REST| ACP
    CA -->|A2A JSON-RPC| UCP
    MCP -.->|loads| WIDGET
    WIDGET -->|MCP tools| MCP
    MCP --> MERCHANT
    ACP --> E1
    UCP --> E2
    UCP --> E3
    UCP --> E4
    E1 --> MERCHANT
    E4 --> MERCHANT
    MERCHANT --> PSP
    MERCHANT --> PROMO
    MERCHANT --> POST
    MERCHANT --> RECS
    MERCHANT --> SEARCH
    MERCHANT -->|"bundled demo Poppy client<br/>runs in the merchant process"| POPPY
    MERCHANT --> SQLITE
    MERCHANT -->|fulfill approved changes| backoffice
    MERCHANT --> MAGENT
    MAGENT -->|"tool calls<br/>(reads, quotes, support cases)"| backoffice
    backoffice --> SQLITE
    MERCHANT -->|ACP post-purchase webhook| WH_ACP
    MERCHANT -->|UCP order webhook| WH_UCP
    WH_ACP --> BRIDGE
    WH_UCP --> BRIDGE
    BRIDGE --> CA
    PROMO --> LLM
    POST --> LLM
    RECS --> LLM
    RECS --> EMBED
    SEARCH --> LLM
    SEARCH --> EMBED
    POPPY --> LLM
    MAGENT --> LLM
    MAGENT --> EMBED
    EMBED --> MILVUS
    RECS --> MILVUS
    SEARCH --> MILVUS
    MAGENT --> MILVUS
```

## Quick Start (Codex, Claude Code)

This is the recommended path. It does not require local NIM containers.

### Prerequisites

- Python 3.12+
- [uv](https://astral.sh/uv) package manager
- [Node.js 20.9+](https://nodejs.org/en/download) and [pnpm](https://pnpm.io/)
- Docker 24+ and Docker Compose v2
- NVIDIA API key ([create one](https://build.nvidia.com/settings/api-keys))

### 1. Clone and Configure

```bash
git clone https://github.com/NVIDIA/Retail-Agentic-Commerce.git
cd Retail-Agentic-Commerce
cp env.example .env
```

Update `.env`:

```env
NVIDIA_API_KEY=nvapi-xxx
```

In Codex or Claude Code, simply run: `/setup`

## Manual Deployment Options

| Mode | Description | Guide |
|------|-------------|-------|
| **Docker** (recommended) | Full stack in containers via Docker Compose | [Docker Deployment](deploy/docker-deployment.md) |
| **Local Development** | Services on host, automated via `install.sh` | [Local Development](deploy/local-development.md) |

Quick local start:

```bash
./install.sh   # install deps + start all 10 services
./stop.sh      # stop everything
```
## Hardware Requirements (Local NIM Deployment)

Local NIM deployment requires NVIDIA GPUs to host the inference models. The following table summarizes the models and their GPU requirements:

| Model | Purpose | Minimum GPU | Recommended GPU |
|-------|---------|-------------|-----------------|
| [Nemotron-3.5-Lightning-30B-A3B](https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b) | LLM — Poppy and merchant conversations, recommendations, search, promotions | 1× A100 (80 GB) | 1× H100 (80 GB) |
| [Nemotron-3.5-Embed-1B](https://build.nvidia.com/nvidia/nemotron-3_5-embed-1b/modelcard) | Embedding — semantic search and product retrieval | 1× A100 (80 GB) | 1× H100 (80 GB) |

**Total:** 2× A100 (80 GB) minimum, 2× H100 (80 GB) recommended for best performance.

> **Note:** These requirements apply only to self-hosted local NIM deployment. The default deployment uses public NVIDIA API endpoints and does not require any GPU hardware.

## Optional: Local NIM Deployment (GPU)

Only needed for self-hosted local inference. The default deployment already works with public endpoints.

For step-by-step instructions (prerequisites, GPU setup, NIM containers, validation), see the **[Local NIM Deployment Notebook](deploy/1_Deploy_Agentic_Commerce.ipynb)**.

## Project Structure

```text
src/
├── merchant/      # Merchant API (FastAPI)
├── payment/       # PSP service (FastAPI)
├── apps_sdk/      # MCP server + widget
├── agents/        # Commerce agents and model profiles
└── ui/            # Next.js demo UI

deploy/
├── docker-deployment.md
├── local-development.md
└── 1_Deploy_Agentic_Commerce.ipynb

docs/
├── architecture.md
├── features/
└── specs/
```

## Documentation

- [Docker Deployment](deploy/docker-deployment.md)
- [Local Development](deploy/local-development.md)
- [Architecture](docs/architecture.md)
- [Feature Breakdown](docs/features/index.md)
- [ACP Spec](docs/specs/acp-spec.md)
- [UCP Spec](docs/specs/ucp-spec.md)
- [Apps SDK Spec](docs/specs/apps-sdk-spec.md)
- [Personal Agent Protocol Spec](https://personalagentprotocol.org)
- [Poppy (PAP) Demo](docs/features/feature-17-ucp-integration.md#poppy-shopping-demo)
- [Merchant Agent and Backoffice](docs/features/feature-18-merchant-agent.md)
- [Agent Integration](src/agents/README.md)

## License

GOVERNING TERMS: The Blueprint scripts are governed by Apache License, Version 2.0. The models are governed by their respective terms for [Nemotron-3.5-Lightning-30B-A3B](https://catalog.ngc.nvidia.com/orgs/nim/teams/nvidia/containers/nemotron-3.5-lightning-30b-a3b) and [Nemotron-3.5-Embed-1B (OpenMDW-1.1)](https://build.nvidia.com/nvidia/nemotron-3_5-embed-1b/modelcard). The sample data is governed by the [NVIDIA Data License for Retail Agentic Commerce](/LICENSE-assets.txt).

This project will download and install additional third-party open source software projects. Review the license terms of these open source projects before use, found in [License-3rd-party.txt](/LICENSE-3rd-party.txt).
