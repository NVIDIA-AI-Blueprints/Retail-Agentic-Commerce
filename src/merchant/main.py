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

"""FastAPI application entry point for the Agentic Commerce middleware."""

import logging
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials
from starlette.responses import Response

from src.merchant.api.dependencies import bearer_scheme, verify_api_key
from src.merchant.api.routes.health import router as health_router
from src.merchant.api.routes.metrics import router as metrics_router
from src.merchant.api.routes.products import router as products_router
from src.merchant.backoffice import router as backoffice_router
from src.merchant.config import get_settings
from src.merchant.db import init_and_seed_db
from src.merchant.domain.checkout.service import CheckoutPrincipal
from src.merchant.middleware import ACPHeadersMiddleware, RequestLoggingMiddleware
from src.merchant.protocols.acp.api.routes.checkout import router as checkout_router
from src.merchant.protocols.poppy.auth import MEMBER_ACCOUNT, MEMBER_SCOPE, credentials
from src.merchant.protocols.poppy.demo import router as poppy_demo_router
from src.merchant.protocols.poppy.routes import platform_profile, verify_session
from src.merchant.protocols.poppy.routes import router as poppy_router
from src.merchant.protocols.ucp.api.routes.discovery import (
    router as ucp_discovery_router,
)
from src.merchant.protocols.ucp.services.agent_executor import (
    UCPCheckoutAgentExecutor,
    build_sdk_agent_card,
    checkout_principal,
)

settings = get_settings()


def configure_logging() -> None:
    """Configure application logging with proper levels and formatting."""
    log_level = getattr(logging, settings.log_level.upper(), logging.INFO)

    logging.basicConfig(
        level=log_level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
        force=True,
    )

    if not settings.log_sql:
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
        logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)

    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(log_level)
    logging.getLogger("agentic_commerce").setLevel(log_level)
    logging.getLogger("src.merchant").setLevel(log_level)


configure_logging()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan context manager."""
    init_and_seed_db()
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Agentic Commerce Protocol Reference Architecture",
    lifespan=lifespan,
)

# Configure CORS for development
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.debug else [],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add ACP headers middleware (handles Request-Id, Idempotency-Key)
app.add_middleware(ACPHeadersMiddleware)

# Add request/response logging middleware
app.add_middleware(RequestLoggingMiddleware)

# Include routers
app.include_router(health_router)
app.include_router(checkout_router)
app.include_router(metrics_router)
app.include_router(products_router)
app.include_router(ucp_discovery_router)
app.include_router(poppy_router)
app.include_router(poppy_demo_router)
# The mock backoffice serves the demo; a configured BACKOFFICE_URL replaces it.
if not settings.backoffice_url:
    app.include_router(backoffice_router)

# ---------------------------------------------------------------------------
# UCP A2A: SDK transport stack
# ---------------------------------------------------------------------------

_agent_card = build_sdk_agent_card(settings.ucp_base_url or "http://localhost:8000")
_handler = DefaultRequestHandler(
    agent_executor=UCPCheckoutAgentExecutor(),
    task_store=InMemoryTaskStore(),
)
_a2a_app = A2AStarletteApplication(agent_card=_agent_card, http_handler=_handler)


@app.post(
    "/a2a",
    summary="A2A JSON-RPC 2.0 Endpoint",
    description="Handles UCP checkout operations via A2A message/send.",
)
async def a2a_rpc(
    request: Request,
    bearer: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> Response:
    """Authenticate the caller, bind its checkout principal, and delegate the
    JSON-RPC request to the SDK transport stack."""
    principal = None
    if "Poppy-Session" in request.headers or "Poppy-Version" in request.headers:
        identity = await verify_session(request)
        if (
            request.headers.get("UCP-Agent")
            != f'profile="{credentials().platform_url}"'
        ):
            raise HTTPException(
                400, "UCP platform profile does not match the Poppy client"
            )
        principal = CheckoutPrincipal(
            owner_id=identity.owner,
            member_eligible=identity.account == MEMBER_ACCOUNT
            and MEMBER_SCOPE in identity.scopes,
            platform_profile=platform_profile(),
        )
    else:
        verify_api_key(get_settings(), bearer, request.headers.get("X-API-Key"))
    reset = checkout_principal.set(principal)
    try:
        return await _a2a_app._handle_requests(request)  # type: ignore[reportPrivateUsage]
    finally:
        checkout_principal.reset(reset)


@app.get(
    "/.well-known/agent-card.json",
    summary="A2A Agent Card Discovery",
    description="Returns the A2A Agent Card for this merchant agent. Public endpoint.",
)
async def agent_card_endpoint(request: Request) -> Response:
    """Return SDK-built A2A Agent Card for discovery."""
    return await _a2a_app._handle_get_agent_card(request)  # type: ignore[reportPrivateUsage]
