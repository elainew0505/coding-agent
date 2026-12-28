"""
test_cost.py - the estimated cost of a call and a run (docs/decisions/0009).
Unit tests only: no Docker, no API.

Run them like any test:
  uv run pytest tests/test_cost.py -v

Or by hand:
  uv run python tests/test_cost.py             # every test, verbose
  uv run python tests/test_cost.py haiku       # only tests whose name matches
  uv run python tests/test_cost.py --list      # list the test names
"""

import sys

import pytest
from anthropic.types.beta import BetaMessage

from coding_agent.cost import call_cost, total_cost

M = 1_000_000


def message(model, fresh=0, read=0, write=0, output=0, attempts=None):
    """A reply with these token counts. `attempts` fills usage.iterations."""
    counts = {
        "input_tokens": fresh,
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
        "output_tokens": output,
    }
    return BetaMessage.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {**counts, "iterations": attempts},
        }
    )


def attempt(kind, model, fresh, output):
    return {
        "type": kind,
        "model": model,
        "input_tokens": fresh,
        "output_tokens": output,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }


@pytest.mark.parametrize(
    "tokens, dollars",
    [({"fresh": M}, 4), ({"write": M}, 5), ({"read": M}, 0.20), ({"output": M}, 20)],
)
def test_each_kind_of_token_has_its_own_price(tokens, dollars):
    assert call_cost(message("claude-opus-5-5", **tokens)) == pytest.approx(dollars)


def test_the_kinds_are_added_up():
    reply = message("claude-haiku-5-5", fresh=1_000, read=50_000, write=2_000, output=3_000)
    # (1,000 x $0.10 + 50,000 x $0.01 + 2,000 x $0.125 + 3,000 x $0.50) per million
    assert call_cost(reply) == pytest.approx(0.00235)


def test_haiku_costs_five_times_more_above_100_000_input_tokens():
    # The prompt length counts cached input too, and the whole call moves to the higher price.
    at = message("claude-haiku-5-5", fresh=10_000, read=90_000, output=1_000)
    over = message("claude-haiku-5-5", fresh=10_001, read=90_000, output=1_000)
    assert call_cost(at) == pytest.approx(0.0024)
    assert call_cost(over) == pytest.approx(0.0120005)


def test_opus_has_no_higher_price():
    assert call_cost(message("claude-opus-5-5", fresh=900_000)) == pytest.approx(3.6)


def test_an_unknown_model_has_an_unknown_cost_not_zero():
    assert call_cost(message("claude-next-9", fresh=100)) is None


def test_a_refused_attempt_is_added_at_its_own_models_price():
    # The top-level counts describe only the model that answered.
    reply = message(
        "claude-sonnet-5-5",
        fresh=M,
        output=M,
        attempts=[
            attempt("message", "claude-opus-5-5", M, 0),
            attempt("fallback_message", "claude-sonnet-5-5", M, M),
        ],
    )
    assert call_cost(reply) == pytest.approx(4 + 2 + 10)


def test_an_unknown_model_in_any_attempt_makes_the_cost_unknown():
    attempts = [
        attempt("message", "claude-opus-5-5", 100, 0),
        attempt("fallback_message", "claude-next-9", 100, 5),
    ]
    assert call_cost(message("claude-next-9", fresh=100, attempts=attempts)) is None


def test_a_runs_cost_is_the_sum_of_its_calls():
    assert total_cost([{"cost_usd": 0.25}, {"cost_usd": 0.5}]) == pytest.approx(0.75)
    assert total_cost([]) == 0


def test_one_unknown_call_makes_the_runs_cost_unknown():
    assert total_cost([{"cost_usd": 0.25}, {"cost_usd": None}]) is None


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
