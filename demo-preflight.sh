#!/usr/bin/env bash
# =============================================================================
# demo-preflight.sh — Check the local stack is demo-ready and reset demo data
#
# Run after ./install.sh, shortly before presenting. It checks the model
# endpoint (VPN), Docker infrastructure, every service, and a real catalog
# search, then resets the mock backoffice so returns and exchanges are
# eligible again. It changes nothing else.
# Usage: ./demo-preflight.sh
# =============================================================================
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT_DIR"

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
BOLD='\033[1m'
NC='\033[0m'
FAILED=0
pass() { printf "${GREEN}PASS${NC}  %s\n" "$1"; }
fail() { printf "${RED}FAIL${NC}  %s\n      → %s\n" "$1" "$2"; FAILED=1; }

if [ ! -f .env ]; then
    fail ".env" "Create it from env.example, then run ./install.sh"
    exit 1
fi
set -a
# shellcheck disable=SC1091
source .env
set +a

# --- 1. Model endpoint: one real call to each model ----------------------------
model_call() {
    local url="$1" body="$2"
    curl -s -o /dev/null -w "%{http_code} %{time_total}" -m 30 \
        -H "Authorization: Bearer ${NVIDIA_API_KEY:-}" \
        -H "Content-Type: application/json" -d "$body" "$url"
}
read -r code secs < <(model_call "${NIM_LLM_BASE_URL%/}/chat/completions" \
    "{\"model\":\"$NIM_LLM_MODEL_NAME\",\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}],\"max_tokens\":5}")
if [ "$code" = "200" ]; then
    pass "LLM $NIM_LLM_MODEL_NAME at $NIM_LLM_BASE_URL (${secs}s)"
else
    fail "LLM at $NIM_LLM_BASE_URL returned HTTP ${code:-none}" \
        "Connect the VPN if this is an internal host, and check NVIDIA_API_KEY"
fi
read -r code secs < <(model_call "${NIM_EMBED_BASE_URL%/}/embeddings" \
    "{\"model\":\"$NIM_EMBED_MODEL_NAME\",\"input\":[\"ping\"],\"input_type\":\"query\",\"encoding_format\":\"float\"}")
if [ "$code" = "200" ]; then
    pass "Embeddings $NIM_EMBED_MODEL_NAME at $NIM_EMBED_BASE_URL (${secs}s)"
else
    fail "Embeddings at $NIM_EMBED_BASE_URL returned HTTP ${code:-none}" \
        "Connect the VPN if this is an internal host, and check NVIDIA_API_KEY"
fi

# --- 2. Docker infrastructure ---------------------------------------------------
if ! docker info >/dev/null 2>&1; then
    fail "Docker daemon" "Start Docker Desktop, then run ./install.sh"
else
    for name in milvus-etcd milvus-minio milvus-standalone phoenix; do
        health=$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo missing)
        if [ "$health" = "healthy" ]; then
            pass "Docker $name"
        else
            fail "Docker $name is $health" "Run ./install.sh"
        fi
    done
fi

# --- 3. Services ----------------------------------------------------------------
for entry in merchant:8000:/health psp:8001:/health apps-sdk:2091:/health \
    promotion-agent:8002:/health post-purchase-agent:8003:/health \
    recommendation-agent:8004:/health search-agent:8005:/health \
    poppy-agent:8006:/health merchant-agent:8007:/health ui:3000:/; do
    IFS=: read -r name port path <<<"$entry"
    if curl -sf -o /dev/null -m 20 "http://localhost:$port$path"; then
        pass "$name (port $port)"
    else
        fail "$name (port $port) is not answering" "Run ./install.sh (logs/$name.log has details)"
    fi
done

# --- 4. A real catalog search: embeddings, Milvus, and the LLM together --------
search=$(curl -s -m 60 http://localhost:8005/generate -H 'Content-Type: application/json' \
    -d '{"input_message":"{\"query\":\"Classic Tee\",\"category\":\"tops\",\"limit\":3}"}')
hits=$(printf '%s' "$search" | python3 -c \
    'import json,sys; print(len(json.loads(json.load(sys.stdin)["value"])["results"]))' 2>/dev/null || echo 0)
if [ "${hits:-0}" -gt 0 ]; then
    pass "Catalog search found $hits products (Milvus is seeded)"
else
    fail "Catalog search found nothing" "Run ./install.sh to reseed Milvus (logs/milvus-seeder.log)"
fi

# --- 5. Reset demo data ---------------------------------------------------------
reset=$(curl -s -o /dev/null -w "%{http_code}" -m 10 -X POST \
    -H "X-Backoffice-Key: ${BACKOFFICE_API_KEY:-backoffice-demo-key}" \
    http://localhost:8000/backoffice/admin/reset)
if [ "$reset" = "200" ]; then
    pass "Mock backoffice reset: returns and exchanges are eligible again"
else
    fail "Mock backoffice reset returned HTTP $reset" "Check logs/merchant.log"
fi

echo
if [ "$FAILED" -eq 0 ]; then
    printf "${GREEN}${BOLD}Ready for the demo.${NC} Open http://localhost:3000 in one tab and click Reset chat.\n"
else
    printf "${YELLOW}${BOLD}Not ready.${NC} Fix the FAIL lines above, then run this again.\n"
fi
exit "$FAILED"
