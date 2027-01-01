"""
test_eval_e2e.py - the eval's start and end of a run in a real container (docs/decisions/0008-eval.md,
M1-M4, M6, M7, E5). Some tests use a small made-up project in coding-agent:toy; the others
use two development tasks' images, and are skipped where those aren't downloaded.

Run them like any test:
  uv run pytest tests/e2e/test_eval_e2e.py -v

Or by hand:
  uv run python tests/e2e/test_eval_e2e.py             # every test, verbose
  uv run python tests/e2e/test_eval_e2e.py history     # only tests whose name matches
  uv run python tests/e2e/test_eval_e2e.py --list      # list the test names
"""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from coding_agent.eval.grade import Result, grade
from coding_agent.eval.mode import ImageSetup, RecordPrediction
from coding_agent.eval.runner import run_one
from coding_agent.sandbox import LABEL, Sandbox, SandboxError

from fakes import FakeModel, reply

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


TASK_FILE = Path(__file__).parents[1] / "fixtures" / "task_django-11790.json"  # from the dataset


def downloaded(task_image):
    args = ["docker", "image", "inspect", task_image]
    return subprocess.run(args, capture_output=True, check=False).returncode == 0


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
    if not downloaded(task_image):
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


def test_one_task_from_start_to_finish_and_graded(image, tmp_path):
    """A scripted model writes the known fix as Claude would, with run_command. The real
    grader must resolve what we recorded, which proves our own diff is right."""
    pytest.importorskip("swebench")  # the eval extra
    task = json.loads(TASK_FILE.read_text("utf-8"))
    if not downloaded(task["image"]):
        pytest.skip(f"{task['image']} isn't downloaded")
    write_fix = f"cat > /tmp/fix.diff <<'END'\n{task['patch']}\nEND\npatch -p1 < /tmp/fix.diff"
    model = FakeModel(reply(write_fix), reply(text="Fixed."))
    assert run_one(task, model, tmp_path).stop_reason == "done"
    results = grade([task], tmp_path / "harness", tmp_path / "predictions-1.jsonl", "fake", "e2e")
    assert results == {task["instance_id"]: Result("resolved")}


def test_ctrl_c_leaves_no_container_and_records_nothing(image, tmp_path, monkeypatch):
    monkeypatch.setattr(ImageSetup, "prepare", lambda self, sandbox: sandbox.baseline())
    task = {"instance_id": "a-1", "image": image, "problem_statement": "x"}
    run = run_one(task, FakeModel(reply("ls"), KeyboardInterrupt()), tmp_path)
    assert run.stop_reason == "interrupted"
    assert not (tmp_path / "predictions-1.jsonl").exists()
    left = ["docker", "ps", "-aq", "--filter", f"label={LABEL}"]
    assert subprocess.run(left, capture_output=True, check=True).stdout == b""


def test_a_model_that_does_nothing_gives_an_empty_patch(image, project, tmp_path):
    ImageSetup(image).prepare(project)
    path = tmp_path / "predictions-1.jsonl"
    RecordPrediction(path, "a-1", "fake").finish(project.diff())
    assert json.loads(path.read_text())["model_patch"] == ""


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
