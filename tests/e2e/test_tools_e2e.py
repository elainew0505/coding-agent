"""
test_tools_e2e.py - the file tools (SPEC.md § File tools, T1-T6) acting on real
files in a real container. The tools are called directly: no model.

Run them like any test:
  uv run pytest tests/e2e/test_tools_e2e.py -v

Or by hand:
  uv run python tests/e2e/test_tools_e2e.py             # every test, verbose
  uv run python tests/e2e/test_tools_e2e.py shell       # only tests whose name matches
  uv run python tests/e2e/test_tools_e2e.py --list      # list the test names
"""

import os
import sys

import pytest

from coding_agent.config import (
    FILE_MAX_BYTES,
)
from coding_agent.file_tools import (
    edit_file,
    read_file,
    write_file,
)
from coding_agent.sandbox import Sandbox


@pytest.fixture
def container(image):
    with Sandbox(image) as sandbox:
        yield sandbox


def test_a_50_mb_file_is_read_up_to_the_cap_and_says_it_was_cut(container, monkeypatch):
    # 5,000,000 lines of exactly 10 bytes: the cap falls after line 100,000.
    container.run("yes 123456789 | head -c 50000000 > big.txt")
    assert container.run("wc -c < big.txt").output.strip() == "50000000"

    received = []
    real = container.read_bytes

    def spy(*args, **kwargs):
        result = real(*args, **kwargs)
        received.append(len(result[0]))
        return result

    monkeypatch.setattr(container, "read_bytes", spy)

    out = read_file({"path": "big.txt", "start_line": 99_999}, container)
    assert received == [FILE_MAX_BYTES]  # the host held the cap, not 50 MB
    assert out.content.startswith(" 99999\t123456789\n100000\t123456789\n[lines 99999-100000;")
    assert "only the first 1,000,000 bytes" in out.content
    assert "sed -n '100001,100100p' big.txt" in out.content

    past = read_file({"path": "big.txt", "start_line": 100_001}, container)
    assert past.is_error
    assert "past the 1,000,000 bytes that can be read" in past.content


def test_line_numbers_agree_with_grep_n(container):
    # Each of these is a line break to str.splitlines(), but not to grep.
    content = "one\rstill 1\ntwo\x0cstill 2\nthree\u2028still 3\nfour\x85still 4\nTARGET\n"
    write_file({"path": "odd.txt", "content": content}, container)
    number = int(container.run("grep -n TARGET odd.txt").output.split(":")[0])
    out = read_file({"path": "odd.txt", "start_line": number, "end_line": number}, container)
    assert out.content == f"{number:>6}\tTARGET\n[lines {number}-{number} of 5]"


def test_shell_text_through_write_file_is_written_exactly_and_nothing_runs(container, tmp_path):
    path = 'x"; touch pwned_q; echo "y'  # a shell would run this
    content = '"; touch /tmp/pwned_c; $(touch /tmp/pwned_c) `touch /tmp/pwned_c`\n'
    out = write_file({"path": path, "content": content}, container)
    assert out.content == f"Wrote 1 line to {path}"
    back = read_file({"path": path}, container)
    assert back.content.split("\t", 1)[1].startswith(content)
    assert container.run("ls -A /tmp /workspace | grep -x 'pwned_.*'").exit_code == 1
    assert not any(e.name.startswith("pwned") for e in os.scandir("/tmp"))


def test_a_file_written_by_relative_path_is_found_by_run_command(container):
    write_file({"path": "pkg/mod.py", "content": "x = 1\n"}, container)
    assert container.run("cat pkg/mod.py").output == "x = 1\n"


def test_writing_over_a_folder_is_an_error_not_a_crash(container):
    write_file({"path": "pkg/mod.py", "content": "x"}, container)
    out = write_file({"path": "pkg", "content": "x"}, container)
    assert out.is_error
    assert "Is a directory" in out.content


def test_editing_a_real_file_whose_name_and_content_hold_shell_text(container):
    path = 'x"; touch pwned_q; echo "y'
    original = 'name = "$(touch /tmp/pwned_c)"\ntick = `touch /tmp/pwned_c`\n'
    container.write_bytes(path, original.encode())
    out = edit_file(
        {
            "path": path,
            "old_string": "$(touch /tmp/pwned_c)",
            "new_string": "'; touch /tmp/pwned_c; '",
        },
        container,
    )
    assert not out.is_error
    data, _ = container.read_bytes(path, 1000)
    assert data.decode() == original.replace("$(touch /tmp/pwned_c)", "'; touch /tmp/pwned_c; '")
    assert container.run("ls -A /tmp /workspace | grep -x 'pwned_.*'").exit_code == 1
    assert not any(e.name.startswith("pwned") for e in os.scandir("/tmp"))


def test_editing_keeps_the_files_executable_bit(container):
    container.write_bytes("run.sh", b"#!/bin/sh\necho one\n")
    container.run("chmod +x run.sh")
    assert not edit_file(
        {"path": "run.sh", "old_string": "one", "new_string": "two"}, container
    ).is_error
    assert container.run("test -x run.sh && ./run.sh").output == "two\n"


def test_a_crlf_file_in_a_real_container_needs_crlf_in_old_string(container):
    container.write_bytes("w.txt", b"a\r\nb\r\n")
    plain = edit_file({"path": "w.txt", "old_string": "a\nb", "new_string": "x"}, container)
    assert plain.is_error and "CRLF" in plain.content
    assert container.read_bytes("w.txt", 100)[0] == b"a\r\nb\r\n"  # unchanged
    crlf = edit_file({"path": "w.txt", "old_string": "a\r\nb", "new_string": "x\r\ny"}, container)
    assert not crlf.is_error
    assert container.read_bytes("w.txt", 100)[0] == b"x\r\ny\r\n"


# --- run by hand -----------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
