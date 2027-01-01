"""
test_sandbox_e2e.py - the sandbox safety tests from SPEC.md § Acceptance tests,
in a real container from coding-agent:toy.

Run them like any test:
  uv run pytest tests/e2e/test_sandbox_e2e.py -v

Or by hand:
  uv run python tests/e2e/test_sandbox_e2e.py             # every test, verbose
  uv run python tests/e2e/test_sandbox_e2e.py network     # only tests whose name matches
  uv run python tests/e2e/test_sandbox_e2e.py --list      # list the test names
"""

import json
import os
import signal
import subprocess
import sys
import threading

import pytest

from coding_agent.config import MAX_TIMEOUT, Settings
from coding_agent.sandbox import (
    Sandbox,
    SandboxError,
    apply_patch,
    demo,
    find_repo_root,
)

from fakes import BROKEN, FIXED


@pytest.fixture
def sb(image, repo):
    """A running sandbox holding a copy of `repo`, with a baseline taken."""
    with Sandbox(image) as sandbox:
        sandbox.copy_in(repo)
        sandbox.baseline()
        yield sandbox


def _container_exists(name):
    r = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"name=^{name}$"],
        capture_output=True,
        text=True,
        check=False,
    )
    return bool(r.stdout.strip())


def test_no_network(sb):
    r = sb.run(
        "python -c \"import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)\""
    )
    assert r.exit_code != 0


def test_another_working_folder_is_used_by_every_command(image, repo):
    settings = Settings(workdir="/testbed", setup="export READY=yes", timeout=1)
    with Sandbox(image, settings) as sandbox:
        sandbox.copy_in(repo)
        sandbox.baseline()
        assert sandbox.run("pwd; echo $READY").output == "/testbed\nyes\n"
        assert sandbox.run("sleep 5").timed_out  # the default timeout is the settings' one
        assert sandbox.read_bytes("app.py", 1000) == (BROKEN.encode(), False)
        sandbox.write_bytes("app.py", FIXED.encode())
        assert sandbox.run("cat /testbed/app.py").output == FIXED
        assert "+    return a + b" in sandbox.diff().patch.decode()


def test_other_settings_keep_the_same_lockdown(image):
    def limits(settings):
        with Sandbox(image, settings) as sandbox:
            r = subprocess.run(
                ["docker", "inspect", "--format", "{{json .HostConfig}}", sandbox.name],
                capture_output=True,
                check=True,
            )
            return json.loads(r.stdout)

    normal = limits(Settings())
    other = limits(Settings(workdir="/testbed", setup="true", memory="1g"))
    assert (normal.pop("Memory"), other.pop("Memory")) == (2 * 1024**3, 1024**3)
    assert normal.pop("MemorySwap") == 2 * other.pop("MemorySwap")
    assert normal == other
    assert normal["NetworkMode"] == "none" and normal["CapDrop"] == ["ALL"]


def test_command_never_reaches_a_host_shell(sb, tmp_path):
    marker = tmp_path / "pwned"
    sb.run(f'echo hi"; touch {marker}; echo "')
    assert not marker.exists()


def test_nonzero_exit_is_returned_as_is(sb):
    r = sb.run("exit 3")
    assert r.exit_code == 3
    assert str(r).startswith("exit_code: 3\n")


def test_timeout_stops_the_command_and_the_next_one_works(sb):
    r = sb.run("sleep 1000", timeout=1)
    assert r.exit_code == 124
    assert r.timed_out
    assert "timed out" in r.output
    assert "ok" in sb.run("echo ok").output


def test_a_limit_the_command_set_itself_is_not_reported_as_our_timeout(sb):
    # `timeout` exits with 124 whoever started it, so the exit code alone can't tell.
    r = sb.run("timeout 1 sleep 5", timeout=60)
    assert r.exit_code == 124
    assert not r.timed_out
    assert "timed out" not in r.output


def test_errors_and_output_come_back_in_the_order_they_were_printed(sb):
    for _ in range(5):  # the order used to vary from run to run
        r = sb.run("echo a; echo b >&2; echo c; echo d >&2; echo e")
        assert r.output == "a\nb\nc\nd\ne\n"


def test_shell_text_in_a_command_reaches_its_shell_unchanged(sb):
    text = """"; touch /tmp/pwned; $(touch /tmp/pwned) `touch /tmp/pwned` $1 ${2} 'x'"""
    assert sb.run(f"cat <<'EOF'\n{text}\nEOF").output == text + "\n"
    assert sb.run("test -e /tmp/pwned").exit_code == 1


def test_timeout_is_clamped_to_the_maximum(sb):
    # Asking for more than MAX_TIMEOUT still runs; it's just clamped.
    assert sb.run("true", timeout=MAX_TIMEOUT * 10).exit_code == 0


def test_background_process_does_not_hang_the_command(sb):
    r = sb.run("sleep 30 & echo started", timeout=10)
    assert r.exit_code == 0
    assert "started" in r.output


def test_huge_output_is_capped_with_head_and_tail(sb):
    r = sb.run("seq 1 1000000")
    assert len(r.output) < 10_200
    assert r.output.startswith("1\n2\n3\n")
    assert r.output.rstrip().endswith("1000000")
    # Not a file in the workspace: that would end up in the diff.
    assert "> /tmp/out.txt 2>&1" in r.output
    assert "if the command is safe to repeat" in r.output
    assert "[truncated " in r.output
    assert r.cut
    assert not sb.run("echo '[truncated 5 chars'").cut  # printing the words isn't being cut


def test_endless_output_is_cut_off_at_the_timeout_and_capped(sb):
    # The cap is applied while reading, so even output that never ends stays small.
    r = sb.run("yes", timeout=2)
    assert r.exit_code == 124
    assert r.timed_out
    assert len(r.output) < 10_200
    assert r.output.startswith("y\ny\n")
    assert "[truncated " in r.output
    assert r.cut


def test_ctrl_c_kills_everything_but_pid_1(sb):
    # Send ourselves Ctrl+C (SIGINT) while a command with a background job runs.
    threading.Timer(2, os.kill, (os.getpid(), signal.SIGINT)).start()
    with pytest.raises(KeyboardInterrupt):
        sb.run("sleep 1000 & sleep 1000", timeout=60)

    # Every process's /proc/<pid>/stat is "pid (name) state ...". Zombies (Z)
    # are already dead; they only linger because PID 1 doesn't reap them.
    stats = sb.run("cat /proc/[0-9]*/stat 2>/dev/null").output.splitlines()
    alive_sleeps = [
        line
        for line in stats
        if "(sleep)" in line and not line.startswith("1 ") and line.split(") ")[1][0] != "Z"
    ]
    assert alive_sleeps == []


def test_secrets_ignored_files_and_agent_folder_are_not_copied(sb):
    files = sb.run("find . -type f | sort").output
    assert "./app.py" in files
    assert "./sub/notes.txt" in files
    assert ".env" not in files
    assert "ignored.txt" not in files
    assert ".agent" not in files


def test_workspace_has_no_git_folder(sb):
    assert sb.run("test -e .git").exit_code == 1


def test_diff_still_works_after_rm_rf_workspace(sb):
    sb.run("rm -rf /workspace")
    d = sb.diff()
    assert b"deleted file mode" in d.patch
    assert "app.py" in d.stat
    assert "notes.txt" in d.stat


def test_edits_to_a_tracked_but_ignored_file_are_in_the_diff(image, repo):
    # Force-added despite .gitignore: copied in, so its edits must show up too.
    (repo / "ignored.txt").write_text("tracked anyway\n")
    subprocess.run(["git", "-C", str(repo), "add", "-f", "ignored.txt"], check=True)
    with Sandbox(image) as sandbox:
        sandbox.copy_in(repo)
        sandbox.baseline()
        sandbox.run("echo edited >> ignored.txt")
        assert "ignored.txt" in sandbox.diff().stat


def test_copy_in_survives_lots_of_tar_warnings(image, repo, monkeypatch):
    # More than a pipe buffer (64 KB) of warnings used to deadlock copy-in.
    real_popen = subprocess.Popen

    def noisy_tar(argv, **kwargs):
        if argv[0] == "tar":
            script = 'yes "tar: warning" | head -c 200000 >&2; exec "$@"'
            argv = ["bash", "-c", script, "bash", *argv]
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", noisy_tar)
    with Sandbox(image) as sandbox:
        done = threading.Event()
        threading.Thread(target=lambda: (sandbox.copy_in(repo), done.set()), daemon=True).start()
        assert done.wait(30), "copy-in deadlocked"


def test_empty_diff_when_nothing_changed(sb):
    assert sb.diff().empty


def test_apply_from_a_subfolder_lands_at_the_top(image, repo):
    root = find_repo_root(repo / "sub")  # as if `coding-agent` were run from sub/
    with Sandbox(image) as sandbox:
        sandbox.copy_in(root)
        sandbox.baseline()
        sandbox.run("echo world >> sub/notes.txt")
        ok, msg = apply_patch(root, sandbox.diff().patch)
    assert ok, msg
    assert (repo / "sub" / "notes.txt").read_text() == "hello\nworld\n"


def test_failed_apply_check_leaves_the_repo_unchanged(sb, repo):
    sb.run("sed -i 's/a - b/a + b/' app.py")
    patch = sb.diff().patch
    (repo / "app.py").write_text("changed on the host meanwhile\n")
    ok, _ = apply_patch(repo, patch)
    assert not ok
    assert (repo / "app.py").read_text() == "changed on the host meanwhile\n"


@pytest.mark.parametrize("how", ["normal", "error", "ctrl_c"])
def test_no_container_is_left_behind(image, how):
    sandbox = Sandbox(image)
    raised = {"normal": None, "error": RuntimeError, "ctrl_c": KeyboardInterrupt}[how]
    try:
        with sandbox:
            assert _container_exists(sandbox.name)
            if raised:
                raise raised()
    except (RuntimeError, KeyboardInterrupt):
        pass
    assert not _container_exists(sandbox.name)


def test_demo_reports_a_failing_test_run_as_a_failure(image, repo, monkeypatch, capsys):
    # The image has python, but this repo has no tests, so pytest exits non-zero.
    # The demo must show that exit code, not claim "no python in this image".
    monkeypatch.chdir(repo)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "d")
    demo(image)
    out = capsys.readouterr().out
    assert "\n(no python in this image)\n" not in out  # the output line, not the echoed command
    assert "exit_code: 5" in out  # pytest's "no tests ran"


# --- read_bytes / write_bytes (the file tools' sandbox methods, SPEC.md T2-T4) --


def test_a_file_written_by_relative_path_is_read_back_by_run(sb):
    # Checks the working folder: a relative path must land in /workspace, not in
    # `_exec`'s "/", and the missing folders must be created.
    sb.write_bytes("new/deep/f.txt", b"hello\n")
    assert sb.run("cat new/deep/f.txt").output == "hello\n"
    assert sb.read_bytes("new/deep/f.txt", 100) == (b"hello\n", False)


def test_write_bytes_replaces_an_existing_file(sb):
    sb.write_bytes("app.py", b"x = 1\n")
    assert sb.run("cat app.py").output == "x = 1\n"


def test_binary_content_round_trips(sb):
    data = bytes(range(256)) * 4  # every byte value, including NUL and non-UTF-8
    sb.write_bytes("blob.bin", data)
    assert sb.read_bytes("blob.bin", 10_000) == (data, False)


SHELL_TEXT = [
    'x"; touch pwned_quote; echo "y',
    "$(touch pwned_sub).txt",
    "`touch pwned_tick`.txt",
    "a b; touch pwned_semi.txt",
    "-dash.txt",
]


@pytest.mark.parametrize("name", SHELL_TEXT)
def test_shell_text_in_a_path_or_content_is_written_exactly(sb, name):
    content = f'"; touch /tmp/pwned_c; $(touch /tmp/pwned_c) `touch /tmp/pwned_c`\n{name}\n'
    sb.write_bytes(name, content.encode())
    assert sb.read_bytes(name, 10_000) == (content.encode(), False)
    # Nothing ran: no marker files in the container, and none on the host.
    # (whole-line match: the file we wrote has this text inside its name, but a
    # marker made by running it would be named exactly pwned_*)
    assert sb.run("ls -A /tmp /workspace | grep -x 'pwned_.*'").exit_code == 1
    assert not any(e.name.startswith("pwned") for e in os.scandir("/tmp"))


def test_a_file_named_dash_is_read_not_standard_input(sb):
    sb.write_bytes("-", b"real\n")
    assert sb.read_bytes("-", 1000) == (b"real\n", False)


def test_read_bytes_stops_at_the_limit_and_says_the_file_was_cut(sb):
    sb.run("truncate -s 50M big.bin")  # 50 MB, sparse, so this is quick
    data, cut = sb.read_bytes("big.bin", 1000)
    assert len(data) == 1000
    assert cut is True


def test_read_bytes_of_a_file_exactly_the_limit_is_not_cut(sb):
    sb.write_bytes("exact.txt", b"a" * 1000)
    data, cut = sb.read_bytes("exact.txt", 1000)
    assert len(data) == 1000
    assert cut is False


def test_a_missing_file_raises_with_the_reason(sb):
    with pytest.raises(SandboxError, match="No such file"):
        sb.read_bytes("nope.txt", 100)


def test_reading_a_folder_raises(sb):
    with pytest.raises(SandboxError, match="Is a directory"):
        sb.read_bytes("sub", 100)


def test_writing_over_a_folder_raises(sb):
    with pytest.raises(SandboxError, match="Is a directory"):
        sb.write_bytes("sub", b"x")


def test_reading_a_pipe_nobody_writes_to_times_out_and_the_next_call_works(sb):
    sb.run("mkfifo stuck")
    with pytest.raises(SandboxError, match="timed out"):
        sb.read_bytes("stuck", 100, timeout=1)
    assert sb.read_bytes("app.py", 100)[0].startswith(b"def add")


# --- run by hand -------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
