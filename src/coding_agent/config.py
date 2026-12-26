"""
config.py - every setting in one place (SPEC.md L9, S9).

Plain constants: there is no config file, and nothing is read from the repo
you point the agent at, so a repo can't change its own limits (SPEC.md Scope).
"""

# --- model (L1, L6) ----------------------------------------------------------
MODEL = "claude-haiku-5-5"  # the cheapest; pass --model claude-opus-5-5 for the strongest
EFFORT = "medium"  # output_config.effort; set explicitly on every request
MAX_TOKENS = 64_000  # per reply; needs streaming (L1)
MAX_RETRIES = 3  # SDK retries on API errors (its default is 2)
TOOL_SET = "all"  # run_command and the file tools; "bash" (--bash-only) is run_command alone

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
