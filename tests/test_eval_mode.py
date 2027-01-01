"""
test_eval_mode.py - the eval's own start of a run (docs/decisions/0008-eval.md, M1-M4).
Unit tests only. What it does in a real container is in e2e/test_eval_e2e.py.

Run them like any test:
  uv run pytest tests/test_eval_mode.py -v

Or by hand:
  uv run python tests/test_eval_mode.py             # every test, verbose
  uv run python tests/test_eval_mode.py settings    # only tests whose name matches
  uv run python tests/test_eval_mode.py --list      # list the test names
"""

import sys

import pytest

from coding_agent.eval.mode import ImageSetup


def test_the_image_and_settings_are_the_tasks_own():
    setup = ImageSetup("img/a")
    assert setup.image == "img/a"
    assert setup.settings.workdir == "/testbed"
    assert (setup.settings.memory, setup.settings.timeout) == ("4g", 120)
    assert "conda activate testbed" in setup.settings.setup


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
