"""
config.py - every setting in one place (SPEC.md L9, S9).

Plain constants, and the Settings that differ between a normal run and the eval. There is
no config file, and nothing is read from the repo you point the agent at, so a repo can't
change its own limits (SPEC.md Scope).
"""

from dataclasses import dataclass

# --- model (L1, L6) ----------------------------------------------------------
MODEL = "claude-haiku-5-5"  # the cheapest; pass --model claude-opus-5-5 for the strongest
EFFORT = "medium"  # output_config.effort; set explicitly on every request
MAX_TOKENS = 64_000  # per reply; needs streaming (L1)
MAX_RETRIES = 3  # SDK retries on API errors (its default is 2)
TOOL_SET = "all"  # run_command and the file tools; "bash" (--bash-only) is run_command alone

# --- prices (cost.py) --------------------------------------------------------
# Dollars per million tokens: (fresh input, cache write, cache read, output). Cache writes are
# the 5-minute kind, which is what model.py asks for. Checked on 2026-12-26 against
# https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
    "claude-sonnet-5-6": (2, 2.50, 0.10, 10),
    "claude-sonnet-5-5": (2, 2.50, 0.10, 10),
    "claude-sonnet-5": (2, 2.50, 0.20, 10),
    "claude-opus-5-6": (4, 5, 0.20, 20),
    "claude-opus-5-5": (4, 5, 0.20, 20),
    "claude-opus-5": (5, 6.25, 0.50, 25),
    "claude-opus-4-8": (5, 6.25, 0.50, 25),
    "claude-fable-5-2": (8, 10, 0.20, 40),
    "claude-fable-5-1": (10, 12.50, 0.25, 50),
    "claude-fable-5": (10, 12.50, 1, 50),
}
# A call with more input than this, cached or not, pays these prices for all its tokens.
LONG_PROMPT_PRICES = {"claude-haiku-5-5": (100_000, (0.50, 0.625, 0.05, 2.50))}

# --- tracing (--trace) -------------------------------------------------------
PHOENIX_URL = "http://127.0.0.1:6006"  # this computer only: spans hold your code

# --- loop limits (L4, L5) ----------------------------------------------------
MAX_CALLS = 50  # model calls per run
CONTEXT_THRESHOLD = 150_000  # input tokens; above this the task stops and goes to review

# --- sandbox (S1, run_command) -----------------------------------------------
IMAGE = "coding-agent:toy"  # built with: docker build -t coding-agent:toy .
DEFAULT_TIMEOUT = 60  # seconds per command, if the model doesn't say
MAX_TIMEOUT = 300
FILE_TIMEOUT = 30  # seconds for one file read or write (a pipe nobody writes to would hang)
BACKSTOP_EXTRA = 10  # seconds the host waits beyond the in-container timeout
HEAD_CHARS = 5_000  # output cap: keep the first 5,000 ...
TAIL_CHARS = 5_000  # ... and the last 5,000 characters

# --- file tools (SPEC.md T3-T5) ---------------------------------------------
FILE_MAX_BYTES = 1_000_000  # read_file reads at most this much of a file
FILE_MAX_WRITE_BYTES = FILE_MAX_BYTES  # write_file refuses more content than this
FILE_OUTPUT_CHARS = 10_000  # one read_file result stops here
FILE_LINE_CHARS = 2_000  # a longer line is cut
FILE_BINARY_SNIFF = 8_000  # a NUL byte in this many first bytes means "binary"
EDIT_CONTEXT_LINES = 3  # lines of context shown above and below an edit
EDIT_MATCHES_LISTED = 10  # line numbers listed when old_string isn't unique

# --- copy-in deny list (S9) --------------------------------------------------
# Never copied, even if git tracks them. Anything copied in can be read by the
# model, sent to the API and written to the trajectory.
DENY_NAMES = [".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ecdsa*", "id_ed25519*"]
DENY_DIRS = [".agent"]

# --- what differs by mode (docs/decisions/0008-eval.md, M2-M4, R2) -----------


@dataclass(frozen=True)
class Settings:
    """Fixed for a whole run. The defaults are a normal run's; the eval passes its own.
    The rest of the lockdown (no network, no mounts, ...) is the same in every mode."""

    workdir: str = "/workspace"  # the repo's folder in the container
    setup: str = ""  # bash run before each command, such as activating an environment
    memory: str = "2g"  # the container's limit
    timeout: int = DEFAULT_TIMEOUT  # seconds per command, if the model doesn't say
    context_limit: int = CONTEXT_THRESHOLD


NORMAL = Settings()

# --- the eval's cost (docs/decisions/0008-eval.md, R2, R3) -------------------
# Haiku costs five times more above 100,000 input tokens, so its tasks stop before that.
EVAL_CONTEXT_LIMITS = {"claude-haiku-5-5": 90_000}  # other models: CONTEXT_THRESHOLD
EVAL_MAX_COST = 5.0  # dollars for a whole run; --max-cost changes it
