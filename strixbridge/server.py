"""
StrixBridge — OpenAI-Compatible Proxy Server

Exposes an OpenAI-compatible API that routes LLM calls through free providers.
Point Strix's LLM_API_BASE at this server to use free credits.
"""

import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .providers import ProviderManager, RateLimitError

# ─── Logging ──────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(levelname)-7s │ %(name)s │ %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("strixbridge")

# ─── Config Loading ──────────────────────────────────────────────────────

CONFIG_PATH = os.environ.get(
    "STRIXBRIDGE_CONFIG",
    str(Path(__file__).parent.parent / "config.yaml"),
)


def load_config() -> dict:
    """Load configuration from YAML file."""
    path = Path(CONFIG_PATH)
    if not path.exists():
        logger.error(f"Config file not found: {path}")
        logger.error("Copy config.yaml.example to config.yaml and add your free API keys.")
        sys.exit(1)

    with open(path) as f:
        config = yaml.safe_load(f)

    logger.info(f"Loaded config from {path}")
    return config


# ─── Application ─────────────────────────────────────────────────────────

manager: ProviderManager = None  # type: ignore


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup/shutdown lifecycle."""
    global manager
    config = load_config()
    manager = ProviderManager(config)

    enabled_count = len(manager.providers)
    if enabled_count == 0:
        logger.warning("=" * 60)
        logger.warning("  NO PROVIDERS ENABLED!")
        logger.warning("  Edit config.yaml and set 'enabled: true' for at")
        logger.warning("  least one provider. Get free API keys from:")
        logger.warning("    • Google AI Studio: https://aistudio.google.com/apikey")
        logger.warning("    • Groq:             https://console.groq.com/keys")
        logger.warning("    • OpenRouter:        https://openrouter.ai/keys")
        logger.warning("    • Mistral:           https://console.mistral.ai/api-keys")
        logger.warning("=" * 60)
    else:
        logger.info(f"✓ {enabled_count} provider(s) enabled")
        for p in manager.providers:
            limit = p.daily_limit if p.daily_limit > 0 else "unlimited"
            logger.info(f"  → {p.name}: {p.model or p.command} ({limit} req/day)")

    server_config = config.get("server", {})
    host = server_config.get("host", "0.0.0.0")
    port = server_config.get("port", 8000)
    logger.info("=" * 60)
    logger.info("  StrixBridge is running!")
    logger.info(f"  Proxy endpoint: http://{host}:{port}/v1")
    logger.info("")
    logger.info("  Configure Strix with:")
    logger.info(f'    export LLM_API_BASE="http://localhost:{port}/v1"')
    logger.info('    export LLM_API_KEY="strixbridge"')
    logger.info('    export STRIX_LLM="openai/strixbridge"')
    logger.info("=" * 60)

    yield

    await manager.close()
    logger.info("StrixBridge shutdown.")


app = FastAPI(
    title="StrixBridge",
    description="Free LLM proxy for Strix security scanner",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Start Time Tracking ─────────────────────────────────────────────────
START_TIME = time.time()


# ─── Routes ──────────────────────────────────────────────────────────────

@app.post("/v1/chat/completions")
@app.post("/chat/completions")
async def chat_completions(request: Request):
    """
    OpenAI-compatible chat completions endpoint.
    This is the main endpoint that Strix calls via LiteLLM.
    """
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    logger.info(
        f"← Request: model={body.get('model', '?')}, "
        f"messages={len(body.get('messages', []))}"
    )

    try:
        result = await manager.chat_completion(body)
        # Log response summary
        content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
        logger.info(f"→ Response: {len(content)} chars via {result.get('model', '?')}")
        return JSONResponse(content=result)
    except Exception as e:
        error_str = str(e)
        # Distinguish rate-limit failures from hard failures
        is_rate_limit = (
            isinstance(e.__cause__, RateLimitError)
            or "rate limit" in error_str.lower()
            or "429" in error_str
            or "capacity" in error_str.lower()
        )

        if is_rate_limit:
            logger.warning(f"⏳ All providers rate-limited: {error_str[:200]}")
            return JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "message": f"StrixBridge: all providers rate-limited, retry shortly",
                        "type": "rate_limit_error",
                        "code": "rate_limit",
                    }
                },
                headers={"Retry-After": "15"},
            )

        logger.error(f"✗ All providers failed: {error_str[:200]}")
        raise HTTPException(
            status_code=503,
            detail={
                "error": {
                    "message": f"StrixBridge: all providers failed — {error_str}",
                    "type": "strixbridge_error",
                    "code": "all_providers_failed",
                }
            },
        )


@app.get("/v1/models")
@app.get("/models")
async def list_models():
    """
    OpenAI-compatible models listing.
    Returns all enabled providers as available models.
    """
    models = []
    for p in manager.providers:
        models.append({
            "id": p.model or p.name,
            "object": "model",
            "created": int(START_TIME),
            "owned_by": p.name,
        })

    # Always include a default model that Strix can reference
    if models:
        models.insert(0, {
            "id": "strixbridge",
            "object": "model",
            "created": int(START_TIME),
            "owned_by": "strixbridge",
        })

    return {"object": "list", "data": models}


@app.get("/v1/status")
@app.get("/status")
async def status():
    """StrixBridge status dashboard — provider health, usage stats."""
    uptime = time.time() - START_TIME
    return {
        "status": "running",
        "version": "0.1.0",
        "uptime_seconds": round(uptime, 1),
        "strategy": manager.strategy,
        "providers": manager.get_status(),
    }


@app.get("/health")
@app.get("/")
async def health():
    """Health check endpoint."""
    available = sum(1 for p in manager.providers if p.stats.is_available())
    return {
        "status": "healthy" if available > 0 else "degraded",
        "available_providers": available,
        "total_providers": len(manager.providers),
    }
