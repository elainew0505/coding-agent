"""Setup for the tests that start a real container: Docker detection, live tests, the toy repo."""

import os
import subprocess
from pathlib import Path

import pytest

from coding_agent.config import IMAGE  # built with: docker build -t coding-agent:toy .


def _docker_ready():
    """None if Docker is running and the image exists, else the reason to skip."""
    try:
        info = subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=15)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "docker isn't installed or isn't responding"
    if info.returncode != 0:
        return "Docker isn't running"
    image = subprocess.run(
        ["docker", "image", "inspect", IMAGE], capture_output=True, check=False, timeout=15
    )
    if image.returncode != 0:
        return f"image {IMAGE} not built (docker build -t {IMAGE} .)"
    return None


@pytest.fixture(scope="session")
def image():
    """The agent image; skips the test when Docker or the image isn't available."""
    reason = _docker_ready()
    if reason:
        pytest.skip(reason)
    return IMAGE


# --- live tests (real API; only the user runs these) -------------------------

TOY_REPO = Path(os.environ.get("TOY_REPO", Path(__file__).resolve().parents[3] / "toy-repo"))


@pytest.fixture
def live(request, image):
    """Skips unless --live was passed and an API key is set. Needs Docker too."""
    if not request.config.getoption("--live"):
        pytest.skip("live test: pass --live to run (calls the real API, costs money)")
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        pytest.skip("live test: set ANTHROPIC_API_KEY")
    return image


@pytest.fixture
def toy_repo(tmp_path):
    """A fresh clone of the toy repo, so the real one is never changed."""
    if not (TOY_REPO / ".git").exists():
        pytest.skip(f"toy repo not found at {TOY_REPO} (set TOY_REPO)")
    clone = tmp_path / "toy-repo"
    subprocess.run(["git", "clone", "-q", str(TOY_REPO), str(clone)], check=True)
    return clone
