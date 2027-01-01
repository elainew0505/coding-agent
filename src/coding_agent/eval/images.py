"""
images.py - the tasks' Docker images (docs/decisions/0008-eval.md, E2).

They are x86 images, which an Apple chip imitates, and they are kept between runs.
"""

import subprocess

from coding_agent.config import IMAGE

PLATFORM = "linux/amd64"
MIN_FREE_GB = 10  # one image can take about 4 GB, and containers need some room too


def _docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, check=False, text=True)


def docker_running():
    try:
        return _docker("info").returncode == 0
    except FileNotFoundError:  # not installed
        return False


def free_gb():
    """Free space on Docker's own disk, which has a limit of its own. Asked from inside a
    container of the agent's image, because the host can't see it."""
    r = _docker("run", "--rm", "--network", "none", "--entrypoint", "df", IMAGE, "-Pk", "/")
    if r.returncode != 0:
        raise RuntimeError(f"Could not check Docker's free space: {r.stderr.strip()}")
    return int(r.stdout.splitlines()[-1].split()[3]) * 1024 / 1e9


def pull_missing(tasks, out=print):
    """Download the images that aren't here yet. Raises RuntimeError if Docker is nearly
    full or a download fails; the images already downloaded are kept."""
    missing = [t["image"] for t in tasks if _docker("image", "inspect", t["image"]).returncode]
    for number, image in enumerate(missing, start=1):
        free = free_gb()
        if free < MIN_FREE_GB:
            raise RuntimeError(f"Docker has only {free:.0f} GB free; {MIN_FREE_GB} GB is needed.")
        out(f"Downloading image {number} of {len(missing)} ({free:.0f} GB free): {image}")
        r = _docker("pull", "--platform", PLATFORM, image)
        if r.returncode != 0:
            raise RuntimeError(f"Could not download {image}: {r.stderr.strip()}")
