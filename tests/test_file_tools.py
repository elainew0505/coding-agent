"""
test_file_tools.py - the file tools (SPEC.md § File tools, T1-T6).
Unit tests use a fake sandbox; the Docker test at the end uses a real container.

Run them like any test:
  uv run pytest tests/test_file_tools.py -v

Or by hand:
  uv run python tests/test_file_tools.py            # every test, verbose
  uv run python tests/test_file_tools.py binary     # only tests whose name matches
  uv run python tests/test_file_tools.py --list     # list the test names
"""

import sys

import pytest

from coding_agent import tools
from coding_agent.config import FILE_LINE_CHARS, FILE_MAX_BYTES, FILE_OUTPUT_CHARS
from coding_agent.sandbox import Sandbox, SandboxError
from coding_agent.tools import READ_FILE_SCHEMA, READ_FILE_TOOL, ReadFileInput, read_file

from fakes import FakeSandbox  # tests/fakes.py


def lines_file(n):
    return "".join(f"line {i}\n" for i in range(1, n + 1)).encode()


def read(files, tool_input):
    sb = FakeSandbox(files=files)
    return read_file(tool_input, sb), sb


# --- read_file (T3) ------------------------------------------------------------


def test_lines_are_numbered_like_cat_n_with_a_footer():
    out, sb = read({"a.txt": b"one\ntwo\n"}, {"path": "a.txt"})
    assert out.content == "     1\tone\n     2\ttwo\n[lines 1-2 of 2]"
    assert not out.is_error
    assert sb.reads == [("a.txt", FILE_MAX_BYTES)]


def test_a_last_line_without_a_newline_is_still_a_line():
    out, _ = read({"a.txt": b"one\ntwo"}, {"path": "a.txt"})
    assert out.content == "     1\tone\n     2\ttwo\n[lines 1-2 of 2]"


def test_a_line_range_says_where_to_continue():
    out, _ = read({"a.txt": lines_file(10)}, {"path": "a.txt", "start_line": 3, "end_line": 5})
    assert out.content == (
        "     3\tline 3\n     4\tline 4\n     5\tline 5\n[lines 3-5 of 10; continue with start_line=6]"
    )


def test_an_end_line_past_the_end_stops_at_the_last_line():
    out, _ = read({"a.txt": lines_file(10)}, {"path": "a.txt", "start_line": 9, "end_line": 99})
    assert out.content.endswith("[lines 9-10 of 10]")
    assert not out.is_error


def test_an_empty_file_is_a_result_not_an_error():
    out, _ = read({"a.txt": b""}, {"path": "a.txt"})
    assert out.content == "(empty file)"
    assert not out.is_error


def test_a_start_line_past_the_end_is_an_error_that_says_how_long_the_file_is():
    out, _ = read({"a.txt": lines_file(10)}, {"path": "a.txt", "start_line": 11})
    assert out.is_error
    assert "past the end" in out.content
    assert "10 lines" in out.content


def test_a_missing_file_is_an_error_with_the_reason():
    out, _ = read({}, {"path": "nope.txt"})
    assert out.is_error
    assert "nope.txt" in out.content
    assert "No such file" in out.content


def test_a_binary_file_is_an_error_that_points_to_run_command():
    out, _ = read({"b.bin": b"\x89PNG\r\n\x1a\n\x00\x00data"}, {"path": "b.bin"})
    assert out.is_error
    assert "binary" in out.content
    assert "run_command" in out.content


def test_a_nul_byte_after_the_first_8000_bytes_is_not_binary():
    data = b"a" * 8_000 + b"\n" + b"\x00\n"
    out, _ = read({"x": data}, {"path": "x"})
    assert not out.is_error


def test_a_file_that_is_not_utf8_is_still_readable():
    out, _ = read({"latin.txt": "caf\xe9\n".encode("latin-1")}, {"path": "latin.txt"})
    assert not out.is_error
    assert out.content.startswith("     1\tcaf")


def test_a_very_long_line_is_cut_and_says_so():
    out, _ = read({"min.js": b"x" * 5_000 + b"\nshort\n"}, {"path": "min.js"})
    first = out.content.split("\n")[0]
    assert first.startswith("     1\t" + "x" * FILE_LINE_CHARS)
    assert "x" * (FILE_LINE_CHARS + 1) not in first
    assert "5000 chars" in first
    assert "     2\tshort" in out.content


def test_output_stops_at_the_cap_and_continuing_covers_every_line_once():
    files = {"big.txt": lines_file(5_000)}
    seen, start = [], 1
    while start:
        out, _ = read(files, {"path": "big.txt", "start_line": start})
        body, footer = out.content.rsplit("\n", 1)
        assert len(body) <= FILE_OUTPUT_CHARS
        seen += [int(row.split("\t")[0]) for row in body.split("\n")]
        start = int(footer.split("start_line=")[1].rstrip("]")) if "continue" in footer else 0
    assert seen == list(range(1, 5_001))


def test_a_file_longer_than_the_read_cap_says_so_and_points_to_run_command(monkeypatch):
    monkeypatch.setattr(tools, "FILE_MAX_BYTES", 20)
    # 20 bytes hold "line 1\nline 2\nline 3": line 3 has no newline yet, so it is cut in half.
    out, _ = read({"big": lines_file(5)}, {"path": "big"})
    assert out.content.startswith("     1\tline 1\n     2\tline 2\n[lines 1-2;")
    assert "only the first 20 bytes" in out.content
    assert "sed -n '3,102p' big" in out.content
    assert "line 3" not in out.content  # the half line at the cut is dropped


def test_a_start_line_past_the_read_cap_is_not_reported_as_past_the_end(monkeypatch):
    monkeypatch.setattr(tools, "FILE_MAX_BYTES", 20)
    out, _ = read({"big": lines_file(5000)}, {"path": "big", "start_line": 50})
    assert out.is_error
    assert "past the 20 bytes that can be read" in out.content
    assert "sed -n '50,149p' big" in out.content
    assert "past the end" not in out.content


def test_a_single_line_longer_than_the_read_cap_is_shown_not_dropped(monkeypatch):
    monkeypatch.setattr(tools, "FILE_MAX_BYTES", 50)
    out, _ = read({"one": b"a" * 200}, {"path": "one"})
    assert not out.is_error
    assert out.content.startswith("     1\t" + "a" * 50)


def test_the_path_in_the_sed_hint_is_shell_quoted(monkeypatch):
    monkeypatch.setattr(tools, "FILE_MAX_BYTES", 20)
    out, _ = read({"my file; x": lines_file(5)}, {"path": "my file; x"})
    assert "sed -n '3,102p' 'my file; x'" in out.content


@pytest.mark.parametrize(
    "tool_input",
    [
        {},
        {"path": ""},
        {"path": "a\x00b"},
        {"path": 5},
        {"path": "a", "start_line": 0},
        {"path": "a", "end_line": 0},
        {"path": "a", "start_line": 5, "end_line": 2},
        {"path": "a", "encoding": "latin-1"},
    ],
)
def test_invalid_input_is_an_error_and_nothing_is_read(tool_input):
    out, sb = read({"a": b"x"}, tool_input)
    assert out.is_error
    assert out.content.startswith("Invalid input: ")
    assert "errors.pydantic.dev" not in out.content
    assert sb.reads == []


def test_a_sandbox_failure_is_an_error_not_a_crash():
    out = read_file({"path": "a"}, FakeSandbox(error=SandboxError("docker exec failed")))
    assert out.is_error
    assert "docker exec failed" in out.content


def test_ctrl_c_is_not_swallowed():
    with pytest.raises(KeyboardInterrupt):
        read_file({"path": "a"}, FakeSandbox(error=KeyboardInterrupt()))


def test_read_file_schema_agrees_with_the_model():
    generated = ReadFileInput.model_json_schema()
    props = READ_FILE_SCHEMA["properties"]
    assert READ_FILE_SCHEMA["required"] == generated["required"] == ["path"]
    assert props.keys() == generated["properties"].keys()
    assert props["path"]["minLength"] == generated["properties"]["path"]["minLength"]
    for name in ("start_line", "end_line"):
        integer = next(a for a in generated["properties"][name]["anyOf"] if a["type"] == "integer")
        assert props[name]["minimum"] == integer["minimum"]
    assert READ_FILE_SCHEMA["additionalProperties"] is generated["additionalProperties"] is False


def test_read_file_tool_definition_shape():
    assert READ_FILE_TOOL["name"] == "read_file"
    assert READ_FILE_TOOL["input_schema"] is READ_FILE_SCHEMA
    description = READ_FILE_TOOL.get("description", "")
    assert description.strip()
    assert "/workspace" not in description  # mode-neutral: the folder is in the first message


# --- real container ------------------------------------------------------------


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


# --- run by hand -----------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
