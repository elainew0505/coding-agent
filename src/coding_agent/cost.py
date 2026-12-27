"""
cost.py - what a call to Claude cost, estimated from its token counts
(docs/decisions/0009-observability.md). The prices are in config.py.

The API returns tokens, not dollars, so this is an estimate: the bill is what counts.
A model without a price gives None (unknown), never 0.
"""

from coding_agent.config import LONG_PROMPT_PRICES, PRICES


def call_cost(reply):
    """Dollars for one reply, or None if a model that ran has no known price.

    With a refusal fallback, reply.usage covers only the model that answered;
    usage.iterations lists every attempt, each billed at its own model's prices.
    """
    attempts = [(a.model, a) for a in reply.usage.iterations or [] if a.type in _ATTEMPTS]
    costs = [_cost(model, usage) for model, usage in attempts or [(reply.model, reply.usage)]]
    return _sum(costs)


def total_cost(steps):
    """Dollars for a whole run, or None if any call's cost is unknown."""
    return _sum([step["cost_usd"] for step in steps])


_ATTEMPTS = ("message", "fallback_message")  # the kinds of entry our requests can produce


def _cost(model, usage):
    if model not in PRICES:
        return None
    read = usage.cache_read_input_tokens or 0
    write = usage.cache_creation_input_tokens or 0
    prices = PRICES[model]
    if model in LONG_PROMPT_PRICES:
        limit, higher = LONG_PROMPT_PRICES[model]
        if usage.input_tokens + read + write > limit:
            prices = higher
    counts = (usage.input_tokens, write, read, usage.output_tokens)
    return sum(count * price for count, price in zip(counts, prices, strict=True)) / 1_000_000


def _sum(costs):
    return None if None in costs else round(sum(costs), 8)
