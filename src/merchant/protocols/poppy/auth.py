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

"""Credentials for the bundled Poppy client and the retailer's demo OAuth issuer."""

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from functools import cached_property, lru_cache
from typing import cast
from urllib.parse import urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field, TypeAdapter

from src.merchant.config import get_settings

MEMBER_SCOPE = "dev.ucp.shopping.checkout:manage"
ORDER_SCOPE = "poppy:orders:manage"
SUPPORTED_SCOPES = frozenset({MEMBER_SCOPE, ORDER_SCOPE})
MEMBER_ACCOUNT = "demo-member"
TOKEN_LIFETIME = 1800
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
VERSION = "1.0"
_PUBLIC_JWK = TypeAdapter(dict[str, str])


def digest(value: str) -> str:
    """Base64url-encoded SHA-256 for PKCE, token binding, and key thumbprints."""
    return (
        base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest())
        .decode()
        .rstrip("=")
    )


class ExpiringRecords[T]:
    """Bounded in-process state for the single-worker demo."""

    def __init__(self, lifetime: int, limit: int = 4096) -> None:
        self.lifetime = lifetime
        self.limit = limit
        self.records: dict[str, tuple[float, T]] = {}

    def get(self, key: str) -> T | None:
        record = self.records.get(key)
        return record[1] if record and record[0] > time.monotonic() else None

    def put(self, key: str, value: T) -> None:
        if len(self.records) >= self.limit:
            now = time.monotonic()
            self.records = {k: v for k, v in self.records.items() if v[0] > now}
            if len(self.records) >= self.limit and key not in self.records:
                raise HTTPException(429, "The demo is busy. Please try again shortly.")
        self.records[key] = (time.monotonic() + self.lifetime, value)

    def take(self, key: str) -> T | None:
        value = self.get(key)
        self.records.pop(key, None)
        return value

    def use_once(self, key: str, value: T) -> None:
        if self.get(key) is not None:
            raise ValueError("Credential has already been used")
        self.put(key, value)


class SignInRequest(BaseModel):
    response_type: str
    client_id: str
    redirect_uri: str
    scope: str
    state: str = Field(min_length=16, max_length=256)
    code_challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    code_challenge_method: str
    resource: str | None = None


class TokenRequest(BaseModel):
    grant_type: str
    code: str | None = None
    redirect_uri: str | None = None
    code_verifier: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9._~-]{43,128}$"
    )
    refresh_token: str | None = None
    scope: str | None = None
    client_assertion_type: str
    client_assertion: str
    client_id: str
    resource: str | None = None


@dataclass(frozen=True)
class ClientSession:
    sid: str
    user: str
    account: str | None
    scopes: frozenset[str] = frozenset()

    @property
    def owner(self) -> str:
        # Contexts created signed out and signed in are independently owned.
        return digest(f"poppy:{self.user}:{self.account or 'guest'}")


@dataclass(frozen=True)
class SessionKey:
    private: ec.EllipticCurvePrivateKey
    kid: str
    delegation: str


def _jwk(key: ec.EllipticCurvePrivateKey) -> dict[str, str]:
    numbers = key.public_key().public_numbers()

    def coordinate(value: int) -> str:
        return base64.urlsafe_b64encode(value.to_bytes(32, "big")).decode().rstrip("=")

    return {
        "kty": "EC",
        "crv": "P-256",
        "x": coordinate(numbers.x),
        "y": coordinate(numbers.y),
    }


def _thumbprint(jwk: dict[str, str]) -> str:
    public_members = {name: jwk[name] for name in ("kty", "crv", "x", "y")}
    return digest(json.dumps(public_members, sort_keys=True, separators=(",", ":")))


class PoppyCredentials:
    """Single approved Personal Agent and a test-account issuer."""

    def __init__(self, merchant_origin: str, ui_origin: str) -> None:
        self.issuer = merchant_origin.rstrip("/")
        self.ui_origin = ui_origin.rstrip("/")
        for origin in (self.issuer, self.ui_origin):
            parsed = urlsplit(origin)
            if (
                not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.path
                or parsed.query
                or parsed.fragment
                or (
                    parsed.scheme != "https"
                    and (
                        parsed.scheme != "http"
                        or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                    )
                )
            ):
                raise ValueError(
                    "Poppy origins must be HTTPS origins or local loopback origins."
                )
        self.assertion_ids: ExpiringRecords[bool] = ExpiringRecords(300)
        self.proof_ids: ExpiringRecords[bool] = ExpiringRecords(120)
        self.codes: ExpiringRecords[SignInRequest] = ExpiringRecords(120)
        self.consent: ExpiringRecords[SignInRequest] = ExpiringRecords(300)
        self.access_tokens: ExpiringRecords[frozenset[str]] = ExpiringRecords(
            TOKEN_LIFETIME
        )
        self.refresh_tokens: ExpiringRecords[frozenset[str]] = ExpiringRecords(7200)
        self.session_keys: ExpiringRecords[SessionKey] = ExpiringRecords(3300)

    @property
    def client_id(self) -> str:
        return f"{self.ui_origin}/api/poppy/client"

    @property
    def callback(self) -> str:
        return f"{self.ui_origin}/api/poppy/callback"

    @property
    def platform_url(self) -> str:
        return f"{self.ui_origin}/api/poppy/platform"

    @cached_property
    def operator_key(self) -> ec.EllipticCurvePrivateKey:
        return ec.generate_private_key(ec.SECP256R1())

    @cached_property
    def operator_jwk(self) -> dict[str, str]:
        return _jwk(self.operator_key)

    @property
    def client_metadata(self) -> dict[str, object]:
        return {
            "client_id": self.client_id,
            "client_name": "Poppy Shopper Agent",
            "jwks_uri": f"{self.ui_origin}/api/poppy/jwks",
            "redirect_uris": [self.callback],
            "token_endpoint_auth_method": "private_key_jwt",
        }

    @property
    def jwks(self) -> dict[str, object]:
        return {
            "keys": [
                {
                    **self.operator_jwk,
                    "kid": _thumbprint(self.operator_jwk),
                    "alg": "ES256",
                }
            ]
        }

    def _sign_operator(self, claims: dict[str, object], kind: str) -> str:
        return jwt.encode(
            claims,
            self.operator_key,
            algorithm="ES256",
            headers={"typ": kind, "kid": _thumbprint(self.operator_jwk)},
        )

    def client_assertion(self) -> str:
        now = int(time.time())
        return self._sign_operator(
            {
                "iss": self.client_id,
                "sub": self.client_id,
                "aud": self.issuer,
                "iat": now,
                "exp": now + 120,
                "jti": secrets.token_urlsafe(18),
            },
            "JWT",
        )

    def _verify_operator(self, token: str, kind: str) -> dict[str, object]:
        header = jwt.get_unverified_header(token)
        if header.get("typ") != kind or header.get("kid") != _thumbprint(
            self.operator_jwk
        ):
            raise ValueError("Unknown signing key or token type")
        audience = self.issuer if kind == "JWT" else None
        return jwt.decode(
            token,
            self.operator_key.public_key(),
            algorithms=["ES256"],
            issuer=self.client_id,
            audience=audience,
            options={"require": ["iss", "iat", "exp", "jti"], "strict_aud": True},
            leeway=5,
        )

    def validate_authorization(self, request: SignInRequest) -> None:
        scopes = frozenset(request.scope.split())
        if (
            request.client_id != self.client_id
            or request.redirect_uri != self.callback
            or request.response_type != "code"
            or not scopes
            or not scopes <= SUPPORTED_SCOPES
            or request.code_challenge_method != "S256"
            or request.resource not in (None, self.issuer)
        ):
            raise ValueError("Unsupported client, scope, or authorization request")

    def exchange(self, request: TokenRequest) -> tuple[str, str | None, str]:
        if (
            request.client_assertion_type != ASSERTION_TYPE
            or request.client_id != self.client_id
            or request.resource not in (None, self.issuer)
        ):
            raise ValueError("Invalid client authentication")
        claims = self._verify_operator(request.client_assertion, "JWT")
        issued, expires, identifier = (
            claims.get("iat"),
            claims.get("exp"),
            claims.get("jti"),
        )
        if (
            claims.get("sub") != self.client_id
            or not isinstance(issued, int)
            or not isinstance(expires, int)
            or not 0 < expires - issued <= 300
            or not isinstance(identifier, str)
        ):
            raise ValueError("Invalid assertion claims")
        self.assertion_ids.use_once(identifier, True)
        refresh_token = None
        requested = frozenset(request.scope.split()) if request.scope else None
        if request.scope and not requested:
            raise ValueError("Invalid scope")
        if request.grant_type == "authorization_code":
            grant = self.codes.get(request.code) if request.code else None
            if (
                not grant
                or not request.code
                or not request.code_verifier
                or request.redirect_uri != grant.redirect_uri
                or not secrets.compare_digest(
                    digest(request.code_verifier), grant.code_challenge
                )
            ):
                raise ValueError("Invalid grant")
            scopes = frozenset(grant.scope.split())
            if requested is not None and requested != scopes:
                raise ValueError("Scope does not match the authorization code")
            self.codes.take(request.code)
            refresh_token = secrets.token_urlsafe(32)
            self.refresh_tokens.put(digest(refresh_token), scopes)
        elif request.grant_type == "refresh_token":
            granted = (
                self.refresh_tokens.get(digest(request.refresh_token))
                if request.refresh_token
                else None
            )
            if not granted:
                raise ValueError("Invalid refresh token")
            scopes = granted if requested is None else requested
            if not scopes <= granted:
                raise ValueError("Scope exceeds the refresh grant")
        else:
            raise ValueError("Unsupported grant type")
        access_token = secrets.token_urlsafe(32)
        self.access_tokens.put(digest(access_token), scopes)
        return access_token, refresh_token, " ".join(sorted(scopes))

    def token_scopes(self, token: str | None) -> frozenset[str]:
        return (self.access_tokens.get(digest(token)) if token else None) or frozenset()

    def session_headers(
        self,
        sid: str,
        user: str,
        method: str,
        path: str,
        access_token: str | None = None,
    ) -> dict[str, str]:
        now = int(time.time())
        key = self.session_keys.get(user)
        if key is None:
            private = ec.generate_private_key(ec.SECP256R1())
            jwk = _jwk(private)
            delegation = self._sign_operator(
                {
                    "iss": self.client_id,
                    "cnf": {"jwk": jwk},
                    "iat": now,
                    "exp": now + 3600,
                    "jti": secrets.token_urlsafe(18),
                },
                "poppy-delegation+jwt",
            )
            key = SessionKey(private, _thumbprint(jwk), delegation)
            self.session_keys.put(user, key)
        claims: dict[str, object] = {
            "iss": self.client_id,
            "aud": self.issuer,
            "sid": sid,
            "sub": user,
            "htm": method,
            "htu": f"{self.issuer}{path}",
            "iat": now,
            "jti": secrets.token_urlsafe(18),
        }
        headers = {"Poppy-Version": VERSION}
        if access_token:
            claims["ath"] = digest(access_token)
            headers["Authorization"] = f"Bearer {access_token}"
        headers["Poppy-Session"] = jwt.encode(
            claims,
            key.private,
            algorithm="ES256",
            headers={
                "typ": "poppy-session+jwt",
                "kid": key.kid,
                "poppy_dlg": key.delegation,
            },
        )
        return headers

    def verify_session(self, request: Request) -> ClientSession:
        if request.headers.get("Poppy-Version") != VERSION:
            raise ValueError("Unsupported Poppy version")
        proof = request.headers.get("Poppy-Session", "")
        header = jwt.get_unverified_header(proof)
        if header.get("typ") != "poppy-session+jwt":
            raise ValueError("Wrong session token type")
        delegation = self._verify_operator(header["poppy_dlg"], "poppy-delegation+jwt")
        issued, expires = delegation.get("iat"), delegation.get("exp")
        if (
            not isinstance(issued, int)
            or not isinstance(expires, int)
            or not 0 < expires - issued <= 86400
        ):
            raise ValueError("Invalid delegation lifetime")
        confirmation = delegation["cnf"]
        if not isinstance(confirmation, dict):
            raise ValueError("Missing delegated key")
        jwk = _PUBLIC_JWK.validate_python(
            cast(dict[str, object], confirmation).get("jwk")
        )
        if set(jwk) != {"kty", "crv", "x", "y"}:
            raise ValueError("Invalid public key")
        if header.get("kid") != _thumbprint(jwk):
            raise ValueError("Wrong delegated key")
        claims = jwt.decode(
            proof,
            jwt.PyJWK.from_dict(jwk).key,
            algorithms=["ES256"],
            issuer=self.client_id,
            audience=self.issuer,
            leeway=5,
            options={
                "require": ["iss", "aud", "iat", "jti", "sub", "sid", "htm", "htu"],
                "strict_aud": True,
            },
        )
        if (
            claims["htm"] != request.method
            or claims["htu"] != f"{self.issuer}{request.url.path}"
            or not 0 <= time.time() - claims["iat"] + 5 <= 65
            or not isinstance(claims["sid"], str)
            or not 1 <= len(claims["sid"]) <= 256
        ):
            raise ValueError("Session is stale or bound to a different request")
        auth = request.headers.get("Authorization")
        scopes: frozenset[str] = frozenset()
        if auth is not None:
            scheme, _, access = auth.partition(" ")
            scopes = self.token_scopes(access)
            if scheme.lower() != "bearer" or not scopes:
                raise HTTPException(
                    401,
                    "Invalid access token",
                    headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
                )
            if claims.get("ath") != digest(access):
                raise ValueError("Session is bound to a different access token")
        elif "ath" in claims:
            raise ValueError("Session proof requires its access token")
        self.proof_ids.use_once(claims["jti"], True)
        account = MEMBER_ACCOUNT if scopes else None
        return ClientSession(claims["sid"], claims["sub"], account, scopes)


@lru_cache(maxsize=1)
def credentials() -> PoppyCredentials:
    settings = get_settings()
    return PoppyCredentials(settings.poppy_merchant_origin, settings.poppy_ui_origin)
