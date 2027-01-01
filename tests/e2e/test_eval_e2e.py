"""
test_eval_e2e.py - the eval's start of a run in a real container (docs/decisions/0008-eval.md,
M1-M4, M6, M7, E5). Some tests use a small made-up project in coding-agent:toy; the others
use two development tasks' images, and are skipped where those aren't downloaded.

Run them like any test:
  uv run pytest tests/e2e/test_eval_e2e.py -v

Or by hand:
  uv run python tests/e2e/test_eval_e2e.py             # every test, verbose
  uv run python tests/e2e/test_eval_e2e.py history     # only tests whose name matches
  uv run python tests/e2e/test_eval_e2e.py --list      # list the test names
"""

import subprocess
import sys
from dataclasses import replace

import pytest

from coding_agent.eval.mode import ImageSetup
from coding_agent.sandbox import Sandbox, SandboxError

# A project whose git still knows the future: the fix is on a branch, in a tag, in a stash,
# on a remote, and in a commit only the reflog remembers.
PROJECT = """
set -e
git init -q -b main /testbed && cd /testbed
git config user.name t && git config user.email t@local
echo 'built/' > .gitignore && echo bug > app.py && git add . && git commit -qm start
git tag v1
git checkout -q -b later && echo fix > app.py && git commit -qam 'the fix'
git tag -a v2 -m v2 && git remote add origin /nowhere && git update-ref refs/remotes/origin/main HEAD
git checkout -q main && echo stashed > app.py && git stash -q
echo lost > app.py && git commit -qam 'a lost fix' && git reset -q --hard HEAD~1
mkdir built && echo made > built/file
"""

DJANGO = (
    "swebench/sweb.eval.x86_64.django_1776_django-11790:latest",
    "import django",
    "./tests/runtests.py --settings=test_sqlite --parallel 1 auth_tests.test_forms",
)
SPHINX = (
    "swebench/sweb.eval.x86_64.sphinx-doc_1776_sphinx-7590:latest",
    "import sphinx",
    "python -m pytest -q tests/test_domain_cpp.py",
)


@pytest.fixture
def project(image):
    """A sandbox as the eval starts it, holding PROJECT but not prepared yet."""
    settings = replace(ImageSetup.settings, setup="")  # this image has no conda
    with Sandbox(image, settings) as sandbox:
        made = sandbox.run(PROJECT)
        assert made.exit_code == 0, made.output
        yield sandbox


def test_history_after_the_starting_commit_is_gone(image, project):
    later = project.run("git rev-parse later").output.strip()
    assert "the fix" in project.run("git log --all --format=%s").output
    ImageSetup(image).prepare(project)
    assert project.run("git log --all --format=%s").output == "start\n"
    assert project.run(f"git cat-file -e {later}").exit_code != 0  # not even by its id
    assert (
        project.run("git fsck --unreachable --no-progress; git stash list; git remote").output == ""
    )
    assert project.run("git tag").output == "v1\n"  # earlier history stays


def test_the_diff_holds_only_the_agents_changes_to_the_projects_files(image, project):
    ImageSetup(image).prepare(project)
    assert project.diff().empty
    project.run("echo more >> built/file; echo fixed > app.py; echo new > new.py")
    patch = project.diff().patch.decode()
    assert "+fixed" in patch and "new.py" in patch
    assert "built" not in patch


def test_an_image_with_leftover_files_is_refused(image, project):
    # They would look like the agent's work in every diff.
    project.run("echo x > /testbed/leftover.txt")
    with pytest.raises(SandboxError, match=r"leftover\.txt"):
        ImageSetup(image).prepare(project)


@pytest.mark.parametrize(("task_image", "imports", "tests"), [DJANGO, SPHINX])
def test_a_real_task_runs_its_tests_and_leaves_an_empty_diff(image, task_image, imports, tests):
    found = subprocess.run(
        ["docker", "image", "inspect", task_image], capture_output=True, check=False
    )
    if found.returncode:
        pytest.skip(f"{task_image} isn't downloaded")
    setup = ImageSetup(task_image)
    with Sandbox(setup.image, setup.settings) as sandbox:
        setup.prepare(sandbox)
        encoding = "import locale; assert locale.getpreferredencoding() == 'UTF-8'"
        checked = sandbox.run(f'python -c "{imports}; {encoding}"')
        assert checked.exit_code == 0, checked.output
        ran = sandbox.run(tests)
        assert ran.exit_code == 0, ran.output
        assert sandbox.diff().empty


def test_a_container_the_grader_starts_has_no_network_and_no_permissions(image):
    docker = pytest.importorskip("docker")  # comes with the eval extra
    code = f"""
import docker
from docker.models.containers import ContainerCollection
from coding_agent.eval.locked_grader import lock_down
lock_down(ContainerCollection)
c = docker.from_env().containers.create("{image}", command="cat /proc/self/status /proc/net/dev",
                                        cap_add=["SYS_ADMIN"])
c.start(); c.wait(); print(c.logs().decode()); c.remove(force=True)
"""
    assert docker
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "CapEff:\t0000000000000000" in r.stdout
    assert "NoNewPrivs:\t1" in r.stdout
    assert "lo:" in r.stdout and "eth0" not in r.stdout


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
