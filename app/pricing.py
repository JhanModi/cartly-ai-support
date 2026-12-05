"""Shadow pricing (Phase 6): what each AI request would cost at the providers' public list prices.

Cartly runs on free plans and a local model, so nothing is actually billed. The shadow price is
what the same tokens would cost on a paid plan, so the Overview can weigh AI cost against staff
time on equal terms. Keyed by the gateway's provider name (its x-gateway-provider header).

Sources, read 2026-12-05 (decision C6.2):
- groq:     console.groq.com/docs/model/openai/gpt-oss-120b  ($0.33 in, $0.71 out per 1M tokens)
- groq-20b: console.groq.com/docs/model/openai/gpt-oss-20b   ($0.17 in, $0.36 out)
- gemini:   ai.google.dev/gemini-api/docs/pricing, gemini-3.6-flash paid tier
            ($0.75 in, $3.75 out "through December 31, 2026"; $1.50 / $7.50 from Jan 1, 2027)
- ollama:   runs on this computer, $0.
Cached-input discounts are ignored (a slightly high, conservative estimate). Thinking tokens count
as output, as both providers bill them.
"""

from __future__ import annotations

import logging

log = logging.getLogger("cartly.pricing")

PRICES_READ = "2026-12-05"
# provider -> (USD per 1M input tokens, USD per 1M output tokens)
PRICES: dict[str, tuple[float, float]] = {
    "groq": (0.33, 0.71),
    "groq-20b": (0.17, 0.36),
    "gemini": (0.75, 3.75),
    "ollama": (0.0, 0.0),
}
_warned: set[str] = set()


def cost_usd(provider: str | None, prompt_tokens: int | None, completion_tokens: int | None) -> float:
    """List-price cost of one request. Unknown providers count as $0 (and are logged once)."""
    price = PRICES.get(provider or "")
    if price is None:
        if provider not in _warned:
            _warned.add(provider)
            log.warning("no list price for provider %r; counted as $0", provider)
        return 0.0
    return ((prompt_tokens or 0) * price[0] + (completion_tokens or 0) * price[1]) / 1_000_000
