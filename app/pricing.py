"""Shadow pricing (Phase 6, effective dates in Phase 7): what each AI request would cost at the
providers' public list prices.

Cartly runs on free plans and a local model, so nothing is actually billed. The shadow price is
what the same tokens would cost on a paid plan, so the Overview can weigh AI cost against staff
time on equal terms. Keyed by the gateway's provider name (its x-gateway-provider header).

Every price has the date it takes effect. A request is costed at the price valid on the (UTC) day
it was made, so adding a new price never changes what earlier requests cost (decision C7.1).

Sources, read 2026-12-05 (decision C6.3):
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
from datetime import date

log = logging.getLogger("cartly.pricing")

PRICES_READ = "2026-12-05"
# The first rows apply from the start of this project's records; the price was read on PRICES_READ.
_SINCE = date(2026, 1, 1)
# provider -> [(effective from, USD per 1M input tokens, USD per 1M output tokens)], oldest first
PRICES: dict[str, list[tuple[date, float, float]]] = {
    "groq": [(_SINCE, 0.33, 0.71)],
    "groq-20b": [(_SINCE, 0.17, 0.36)],
    "gemini": [(_SINCE, 0.75, 3.75),
               (date(2027, 1, 1), 1.50, 7.50)],     # announced on the pricing page, read 2026-12-05
    "ollama": [(_SINCE, 0.0, 0.0)],
}
_warned: set[tuple[str | None, str]] = set()


def price_on(provider: str | None, day: date) -> tuple[float, float] | None:
    """(input, output) USD per 1M tokens valid for `provider` on `day`, or None if there's none."""
    valid = [(i, o) for since, i, o in PRICES.get(provider or "", []) if since <= day]
    return valid[-1] if valid else None


def cost_usd(provider: str | None, day: date, prompt_tokens: int | None, completion_tokens: int | None) -> float:
    """List-price cost of one request made on `day`. No known price counts as $0 (logged once)."""
    price = price_on(provider, day)
    if price is None:
        key = (provider, "unknown" if provider not in PRICES else "too early")
        if key not in _warned:
            _warned.add(key)
            log.warning("no list price for provider %r on %s; counted as $0", provider, day)
        return 0.0
    return ((prompt_tokens or 0) * price[0] + (completion_tokens or 0) * price[1]) / 1_000_000
