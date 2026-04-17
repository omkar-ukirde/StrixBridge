"""
StrixBridge Provider Manager

Manages multiple free LLM providers with rotation, failover, and rate-limit tracking.
"""

import asyncio
import json
import logging
import subprocess
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

import httpx

logger = logging.getLogger("strixbridge")


class RateLimitError(Exception):
    """Raised when a provider returns a rate limit / capacity error (429)."""
    pass


class ProviderType(str, Enum):
    API = "api"      # Standard OpenAI-compatible API
    CLI = "cli"      # CLI tool (claude, gemini)
    LOCAL = "local"  # Local model (ollama)


@dataclass
class ProviderStats:
    """Track usage and rate limits per provider."""
    requests_today: int = 0
    daily_limit: int = 0  # 0 = unlimited
    last_reset: float = field(default_factory=time.time)
    last_error: Optional[str] = None
    last_error_time: float = 0
    consecutive_errors: int = 0
    is_rate_limited: bool = False
    total_requests: int = 0
    total_tokens: int = 0

    def _get_cooldown(self) -> float:
        """Return the current cooldown duration in seconds."""
        if self.consecutive_errors <= 0:
            return 0
        if self.is_rate_limited:
            # Gentle cooldown for rate limits: 10s, 20s, 30s (max 30s)
            return min(30, 10 * self.consecutive_errors)
        else:
            # Longer cooldown for hard errors: 2, 4, 8… (max 5 min)
            return min(300, 2 ** self.consecutive_errors)

    def is_available(self) -> bool:
        """Check if provider is within rate limits and not in error cooldown."""
        # Reset daily counter
        now = time.time()
        if now - self.last_reset > 86400:  # 24 hours
            self.requests_today = 0
            self.last_reset = now

        # Check daily limit
        if self.daily_limit > 0 and self.requests_today >= self.daily_limit:
            return False

        # Cooldown after consecutive errors
        cooldown = self._get_cooldown()
        if cooldown > 0 and now - self.last_error_time < cooldown:
            return False

        return True

    def time_until_available(self) -> float:
        """Return seconds until this provider exits cooldown (0 if available now)."""
        if self.daily_limit > 0 and self.requests_today >= self.daily_limit:
            return float('inf')  # Wait for daily reset — don't block on this

        cooldown = self._get_cooldown()
        if cooldown <= 0:
            return 0

        elapsed = time.time() - self.last_error_time
        remaining = cooldown - elapsed
        return max(0, remaining)

    def record_success(self, tokens: int = 0):
        self.requests_today += 1
        self.total_requests += 1
        self.total_tokens += tokens
        self.consecutive_errors = 0
        self.is_rate_limited = False

    def record_error(self, error: str):
        self.last_error = error
        self.last_error_time = time.time()
        self.consecutive_errors += 1
        self.is_rate_limited = False
        self.requests_today += 1  # Still counts toward daily limit

    def record_rate_limit(self, error: str):
        """Record a rate-limit error — shorter cooldown, doesn't consume daily quota."""
        self.last_error = error
        self.last_error_time = time.time()
        self.consecutive_errors += 1
        self.is_rate_limited = True
        # Don't increment requests_today — rate-limited requests shouldn't
        # count against the daily quota since they weren't actually served.


@dataclass
class Provider:
    """A configured LLM provider."""
    name: str
    provider_type: ProviderType
    enabled: bool = False
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    command: str = ""
    args: list = field(default_factory=list)
    daily_limit: int = 0
    stats: ProviderStats = field(default_factory=ProviderStats)

    def __post_init__(self):
        self.stats.daily_limit = self.daily_limit


class ProviderManager:
    """Manages multiple LLM providers with intelligent routing."""

    # Number of retries within a single provider for transient (429) errors
    RATE_LIMIT_RETRIES = 2
    # Base wait time (seconds) between rate-limit retries
    RATE_LIMIT_RETRY_BASE = 10

    def __init__(self, config: dict):
        self.providers: list[Provider] = []
        self.strategy = config.get("strategy", "fallback")
        self._rotate_index = 0
        self._http_client: Optional[httpx.AsyncClient] = None

        self._load_providers(config.get("providers", {}))

    def _load_providers(self, providers_config: dict):
        """Load providers from config, detecting CLI vs API types."""
        for name, cfg in providers_config.items():
            if not cfg.get("enabled", False):
                continue

            # Detect provider type
            if cfg.get("command"):
                ptype = ProviderType.CLI
            elif "localhost" in cfg.get("base_url", "") or "127.0.0.1" in cfg.get("base_url", ""):
                ptype = ProviderType.LOCAL
            else:
                ptype = ProviderType.API

            provider = Provider(
                name=name,
                provider_type=ptype,
                enabled=True,
                model=cfg.get("model", ""),
                api_key=cfg.get("api_key", ""),
                base_url=cfg.get("base_url", ""),
                command=cfg.get("command", ""),
                args=cfg.get("args", []),
                daily_limit=cfg.get("daily_limit", 0),
            )
            self.providers.append(provider)
            logger.info(f"Loaded provider: {name} ({ptype.value}) — model: {provider.model}")

        if not self.providers:
            logger.warning("No providers enabled! Edit config.yaml and enable at least one provider.")

    async def get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=120.0)
        return self._http_client

    def _select_provider(self) -> Optional[Provider]:
        """Select the next provider based on strategy."""
        available = [p for p in self.providers if p.stats.is_available()]
        if not available:
            return None

        if self.strategy == "rotate":
            idx = self._rotate_index % len(available)
            self._rotate_index += 1
            return available[idx]
        elif self.strategy == "random":
            import random
            return random.choice(available)
        else:  # fallback — try in order
            return available[0]

    @staticmethod
    def _is_rate_limit_error(error_text: str) -> bool:
        """Detect if an error message indicates a rate-limit / capacity issue."""
        indicators = ["429", "rate limit", "rate_limit", "ratelim", "no capacity",
                       "too many requests", "quota exceeded", "resource exhausted",
                       "capacity available"]
        lower = error_text.lower()
        return any(ind in lower for ind in indicators)

    # Maximum time (seconds) to hold a request waiting for a provider to exit cooldown
    WAIT_FOR_PROVIDER_TIMEOUT = 60

    async def chat_completion(self, request_data: dict) -> dict:
        """Route a chat completion request to the best available provider.

        If all providers are in cooldown (e.g. after a 429), this method will
        WAIT for the soonest one to become available rather than instantly
        returning a 503. This prevents the cascade of rapid Strix retries
        all hitting an empty provider set.
        """
        tried = set()
        last_error = None

        # Outer loop: allows waiting for cooldown + retrying
        total_waited = 0
        while total_waited < self.WAIT_FOR_PROVIDER_TIMEOUT:
            # Inner loop: try all currently available providers
            for _ in range(len(self.providers)):
                provider = self._select_provider()
                if provider is None or provider.name in tried:
                    break

                tried.add(provider.name)
                logger.info(f"Trying provider: {provider.name}")

                try:
                    if provider.provider_type == ProviderType.CLI:
                        result = await self._call_cli(provider, request_data)
                    else:
                        result = await self._call_api(provider, request_data)

                    # Estimate tokens from response
                    tokens = 0
                    if "usage" in result:
                        tokens = result["usage"].get("total_tokens", 0)
                    provider.stats.record_success(tokens)

                    logger.info(f"✓ Success via {provider.name} (tokens: {tokens})")
                    return result

                except RateLimitError as e:
                    error_msg = str(e)
                    provider.stats.record_rate_limit(error_msg)
                    logger.warning(f"✗ {provider.name} rate-limited: {error_msg[:200]}")
                    last_error = e
                    continue

                except Exception as e:
                    error_msg = str(e)
                    if self._is_rate_limit_error(error_msg):
                        provider.stats.record_rate_limit(error_msg)
                        logger.warning(f"✗ {provider.name} rate-limited: {error_msg[:200]}")
                    else:
                        provider.stats.record_error(error_msg)
                        logger.warning(f"✗ {provider.name} failed: {error_msg[:200]}")
                    last_error = e
                    continue

            # All providers tried or none available — check if any are just in cooldown
            wait_times = [p.stats.time_until_available() for p in self.providers]
            soonest = min(wait_times) if wait_times else float('inf')

            if soonest <= 0 or soonest == float('inf'):
                # Either all are truly exhausted (daily limit) or no providers configured
                break

            if total_waited + soonest > self.WAIT_FOR_PROVIDER_TIMEOUT:
                break

            logger.info(
                f"⏳ All providers in cooldown. Waiting {soonest:.0f}s for next available…"
            )
            await asyncio.sleep(soonest + 0.5)  # +0.5s buffer
            total_waited += soonest + 0.5
            tried.clear()  # Reset tried set — providers may be available now

        raise Exception(
            f"All providers failed. Last error: {last_error}. "
            f"Tried: {tried}. "
            f"Enable more providers in config.yaml or check API keys."
        )

    async def _call_api(self, provider: Provider, request_data: dict) -> dict:
        """Call an OpenAI-compatible API provider."""
        client = await self.get_http_client()

        # Override model with provider's model
        data = {**request_data}
        data["model"] = provider.model

        # Build headers
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {provider.api_key}",
        }

        # OpenRouter needs extra headers
        if provider.name == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/strixbridge"
            headers["X-Title"] = "StrixBridge"

        url = f"{provider.base_url.rstrip('/')}/chat/completions"
        logger.debug(f"API call to {url} with model {data['model']}")

        response = await client.post(url, json=data, headers=headers)

        # Detect rate limiting specifically
        if response.status_code == 429:
            error_body = response.text[:500]
            raise RateLimitError(f"HTTP 429: {error_body}")

        if response.status_code != 200:
            error_body = response.text[:500]
            raise Exception(f"HTTP {response.status_code}: {error_body}")

        return response.json()

    async def _call_cli(self, provider: Provider, request_data: dict) -> dict:
        """Call a CLI-based provider (claude, gemini)."""
        # Extract the last user message as the prompt
        messages = request_data.get("messages", [])
        if not messages:
            raise Exception("No messages in request")

        # Build a combined prompt from messages
        prompt_parts = []
        for msg in messages:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if isinstance(content, list):
                # Handle multipart content
                text_parts = [p.get("text", "") for p in content if p.get("type") == "text"]
                content = "\n".join(text_parts)
            prompt_parts.append(f"[{role.upper()}]: {content}")

        full_prompt = "\n\n".join(prompt_parts)

        if provider.name == "claude_code":
            return await self._call_claude_code(provider, full_prompt)
        elif provider.name == "gemini_cli":
            return await self._call_gemini_cli(provider, full_prompt)
        else:
            raise Exception(f"Unknown CLI provider: {provider.name}")

    async def _call_claude_code(self, provider: Provider, prompt: str) -> dict:
        """Call Claude Code CLI in pipe mode."""
        cmd = [provider.command] + provider.args

        logger.debug(f"Running: {' '.join(cmd)}")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = await asyncio.wait_for(
            proc.communicate(input=prompt.encode()),
            timeout=120,
        )

        if proc.returncode != 0:
            error_text = stderr.decode()[:500]
            if self._is_rate_limit_error(error_text):
                raise RateLimitError(f"claude exit code {proc.returncode}: {error_text}")
            raise Exception(f"claude exit code {proc.returncode}: {error_text}")

        output = stdout.decode().strip()

        # Claude Code with --output-format json returns a JSON object
        try:
            claude_response = json.loads(output)
            # Extract the text content from Claude Code's JSON response
            if isinstance(claude_response, dict):
                text = claude_response.get("result", output)
            elif isinstance(claude_response, list):
                # Stream format — last item typically has the result
                text = ""
                for item in claude_response:
                    if isinstance(item, dict) and item.get("type") == "result":
                        text = item.get("result", "")
                        break
                if not text:
                    text = output
            else:
                text = output
        except json.JSONDecodeError:
            text = output

        return self._wrap_openai_response(text, "claude-code")

    async def _call_gemini_cli(self, provider: Provider, prompt: str) -> dict:
        """Call Gemini CLI in non-interactive mode with built-in retry for 429s.

        Gemini CLI (gemini-cli) supports:
          - Positional prompt: gemini-cli "your prompt"
          - Stdin pipe: echo "prompt" | gemini-cli
          - JSON output: --output-format json
        We use stdin pipe + args from config for reliability with long prompts.

        If Gemini returns a 429 / capacity error, we retry up to
        RATE_LIMIT_RETRIES times with increasing backoff before giving up.
        """
        cmd = [provider.command] + provider.args
        last_error_text = ""

        for attempt in range(self.RATE_LIMIT_RETRIES + 1):
            logger.debug(f"Running (attempt {attempt + 1}): {' '.join(cmd)}")

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=prompt.encode()),
                timeout=180,  # Gemini can be slower on first call
            )

            if proc.returncode != 0:
                error_text = stderr.decode()[:500]
                # Filter out harmless deprecation warnings
                real_errors = [
                    line for line in error_text.splitlines()
                    if "DeprecationWarning" not in line and "trace-deprecation" not in line
                ]

                if real_errors:
                    last_error_text = " ".join(real_errors)

                    # Check if this is a rate-limit / capacity error
                    if self._is_rate_limit_error(last_error_text):
                        if attempt < self.RATE_LIMIT_RETRIES:
                            wait_time = self.RATE_LIMIT_RETRY_BASE * (attempt + 1)
                            logger.info(
                                f"⏳ Rate limited by Gemini, retrying in {wait_time}s "
                                f"(attempt {attempt + 1}/{self.RATE_LIMIT_RETRIES + 1})"
                            )
                            await asyncio.sleep(wait_time)
                            continue
                        # All retries exhausted — raise as RateLimitError
                        raise RateLimitError(
                            f"gemini-cli rate limited after {self.RATE_LIMIT_RETRIES + 1} attempts: "
                            f"{last_error_text[:300]}"
                        )

                    # Non-rate-limit error — fail immediately
                    raise Exception(
                        f"gemini-cli exit code {proc.returncode}: {last_error_text}"
                    )
                # No real errors (only deprecation warnings) — treat as success
                # and fall through to parse output

            # Success — parse output
            output = stdout.decode().strip()

            # Try to parse JSON output if --output-format json was used
            try:
                gemini_response = json.loads(output)
                # Gemini CLI JSON format may vary — extract text content
                if isinstance(gemini_response, dict):
                    # Try common response keys
                    text = (
                        gemini_response.get("response", "")
                        or gemini_response.get("result", "")
                        or gemini_response.get("content", "")
                        or gemini_response.get("text", "")
                        or output
                    )
                elif isinstance(gemini_response, list):
                    # Stream JSON — collect all text responses
                    texts = []
                    for item in gemini_response:
                        if isinstance(item, dict):
                            t = item.get("response", "") or item.get("text", "") or item.get("content", "")
                            if t:
                                texts.append(t)
                    text = "\n".join(texts) if texts else output
                else:
                    text = str(gemini_response)
            except json.JSONDecodeError:
                # Plain text output — use as-is
                text = output

            if not text:
                raise Exception("Gemini CLI returned empty response")

            return self._wrap_openai_response(text, "gemini-cli")

        # Should not reach here, but just in case
        raise RateLimitError(
            f"gemini-cli rate limited after {self.RATE_LIMIT_RETRIES + 1} attempts: "
            f"{last_error_text[:300]}"
        )

    @staticmethod
    def _wrap_openai_response(text: str, model: str) -> dict:
        """Wrap plain text into an OpenAI-compatible response format."""
        return {
            "id": f"strixbridge-{int(time.time())}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": text,
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": len(text.split()) * 2,  # Rough estimate
                "completion_tokens": len(text.split()),
                "total_tokens": len(text.split()) * 3,
            },
        }

    def get_status(self) -> list[dict]:
        """Return status of all providers."""
        status = []
        for p in self.providers:
            status.append({
                "name": p.name,
                "type": p.provider_type.value,
                "model": p.model,
                "enabled": p.enabled,
                "available": p.stats.is_available(),
                "requests_today": p.stats.requests_today,
                "daily_limit": p.stats.daily_limit or "unlimited",
                "total_requests": p.stats.total_requests,
                "total_tokens": p.stats.total_tokens,
                "last_error": p.stats.last_error,
                "consecutive_errors": p.stats.consecutive_errors,
                "is_rate_limited": p.stats.is_rate_limited,
            })
        return status

    async def close(self):
        if self._http_client and not self._http_client.is_closed:
            await self._http_client.aclose()
