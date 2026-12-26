"""
test_sandbox.py - the parts of the sandbox that need no container: which files
are denied, finding the repo, and failures before or around Docker.

Run them like any test:
  uv run pytest tests/test_sandbox.py -v

Or by hand:
  uv run python tests/test_sandbox.py             # every test, verbose
  uv run python tests/test_sandbox.py denied      # only tests whose name matches
  uv run python tests/test_sandbox.py --list      # list the test names
"""

import subprocess
import sys

import pytest

from coding_agent.sandbox import (
    Sandbox,
    SandboxError,
    find_repo_root,
    is_denied,
)


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "config/.env",
        "certs/server.pem",
        "id_rsa",
        "id_ed25519.pub",
        ".agent/logs/x.json",
        ".ENV",  # case doesn't matter: macOS treats these as the same names
        "certs/Server.PEM",
        "deploy.KEY",
    ],
)
def test_secret_and_agent_paths_are_denied(path):
    assert is_denied(path)


@pytest.mark.parametrize("path", ["app.py", "id_utils.py", ".env.py.txt/ok", "docs/key_notes.md"])
def test_ordinary_paths_are_not_denied(path):
    assert not is_denied(path)


def test_outside_a_repo_is_refused(tmp_path):
    with pytest.raises(SandboxError, match="not inside a git repo"):
        find_repo_root(tmp_path)


def test_repo_root_is_found_from_a_subfolder(repo):
    assert find_repo_root(repo / "sub") == repo.resolve()


@pytest.mark.parametrize(
    "command, reason",
    [
        ("printf 'a\x00b'", "null byte"),
        ("echo " + "a" * 3_000_000, "too long"),  # over the OS limit on macOS and Linux
    ],
)
def test_a_command_the_host_cannot_start_is_a_sandbox_error(command, reason):
    # Not a crash: the model gets it as an error result, and the run's work is kept (L7).
    sandbox = Sandbox("unused")
    sandbox.started = True
    with pytest.raises(SandboxError, match=reason):
        sandbox.run(command)


def test_kill_all_survives_a_hung_docker(monkeypatch):
    sandbox = Sandbox("unused")
    sandbox.started = True

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 15)

    monkeypatch.setattr(subprocess, "run", hang)
    sandbox.kill_all()  # must not raise: the caller still goes on to review


# --- run by hand -------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
