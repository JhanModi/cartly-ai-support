"""P4.1: background warm-up of providers marked `warmup = true` (e.g. a local Ollama
model that would otherwise cold-start on the first real request).

Never blocks startup or /health, never raises, never touches circuit breakers.
One `provider_warmup` log line per provider with the outcome.
"""

from __future__ import annotations

import asyncio
import time

import httpx

from gateway.config import ProviderConfig, Settings
from gateway.logs import log_event
from gateway.router import build_payload

WARMUP_MESSAGES = [{"role": "user", "content": "hi"}]


async def warm_one(client: httpx.AsyncClient, provider: ProviderConfig) -> None:
    start = time.monotonic()
    fields: dict = {"provider": provider.name}
    try:
        headers = {"Authorization": f"Bearer {provider.api_key}"} if provider.api_key else {}
        # Same payload shape as real traffic, so extra_body (e.g. keep_alive) applies.
        payload = build_payload(provider, WARMUP_MESSAGES, {}, 1)
        async with asyncio.timeout(provider.timeout_s):
            resp = await client.post(f"{provider.base_url}/chat/completions", json=payload,
                                     headers=headers, timeout=httpx.Timeout(provider.timeout_s))
            await resp.aread()
        fields["outcome"] = "ok" if resp.status_code == 200 else "error"
        if resp.status_code != 200:
            fields["error"] = f"http_{resp.status_code}"
    except asyncio.CancelledError:
        fields["outcome"] = "cancelled"
        raise
    except (TimeoutError, httpx.TimeoutException):
        fields["outcome"] = "timeout"
    except Exception as e:  # never let a warm-up crash anything
        fields["outcome"] = "error"
        fields["error"] = type(e).__name__
    finally:
        fields["latency_ms"] = round((time.monotonic() - start) * 1000)
        level = "info" if fields.get("outcome") in ("ok", "cancelled") else "warning"
        log_event(level, "provider_warmup", fields)


def start_warmups(settings: Settings, client: httpx.AsyncClient) -> list[asyncio.Task]:
    """Schedule warm-ups; returns the tasks so the lifespan can cancel them on shutdown."""
    return [
        asyncio.create_task(warm_one(client, p), name=f"warmup-{p.name}")
        for p in settings.providers
        if p.enabled and p.warmup
    ]
