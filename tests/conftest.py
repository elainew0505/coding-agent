"""Shared test setup: the --live option and a throwaway repo. Docker is in e2e/conftest.py."""

import subprocess

import pytest


def pytest_addoption(parser):
    parser.addoption(
        "--live", action="store_true", help="run tests that call the real API (cost money)"
    )


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@local", *args],
        capture_output=True,
        check=True,
    )


@pytest.fixture
def repo(tmp_path):
    """A small git repo with a normal file, a subfolder, a tracked secret,
    an ignored file and an .agent/ folder."""
    root = tmp_path / "repo"
    (root / "sub").mkdir(parents=True)
    (root / "app.py").write_text("def add(a, b):\n    return a - b\n")
    (root / "sub" / "notes.txt").write_text("hello\n")
    (root / ".env").write_text("SECRET=1\n")  # tracked by mistake: still never copied (S9)
    (root / ".gitignore").write_text("ignored.txt\n")
    (root / "ignored.txt").write_text("local only\n")
    (root / ".agent" / "logs").mkdir(parents=True)
    (root / ".agent" / "logs" / "old.json").write_text("{}\n")
    _git(root, "init", "-q")
    _git(root, "add", "app.py", "sub", ".env", ".gitignore")
    _git(root, "commit", "-q", "-m", "init")
    return root
