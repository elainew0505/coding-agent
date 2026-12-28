"""
test_file_tools.py - the file tools (SPEC.md § File tools, T1-T6).
Unit tests only: a fake sandbox, no Docker, no API.

Run them like any test:
  uv run pytest tests/test_file_tools.py -v

Or by hand:
  uv run python tests/test_file_tools.py             # every test, verbose
  uv run python tests/test_file_tools.py binary      # only tests whose name matches
  uv run python tests/test_file_tools.py --list      # list the test names
"""

import sys

import pytest

from coding_agent import file_tools
from coding_agent.config import (
    EDIT_CONTEXT_LINES,
    FILE_LINE_CHARS,
    FILE_MAX_BYTES,
    FILE_MAX_WRITE_BYTES,
    FILE_OUTPUT_CHARS,
)
from coding_agent.file_tools import (
    EDIT_FILE_SCHEMA,
    EDIT_FILE_TOOL,
    READ_FILE_SCHEMA,
    READ_FILE_TOOL,
    WRITE_FILE_SCHEMA,
    WRITE_FILE_TOOL,
    EditFileInput,
    ReadFileInput,
    WriteFileInput,
    edit_file,
    read_file,
    write_file,
)
from coding_agent.sandbox import SandboxError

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


def test_asking_for_a_huge_range_does_not_get_around_the_output_cap():
    tool_input = {"path": "big.txt", "start_line": 1, "end_line": 5_000}
    out, _ = read({"big.txt": lines_file(5_000)}, tool_input)
    body, footer = out.content.rsplit("\n", 1)
    assert len(body) <= FILE_OUTPUT_CHARS
    assert "continue with start_line=" in footer


def test_windows_line_endings_are_shown():
    # edit_file matches exactly, so Claude has to see the \r to put it in old_string.
    out, _ = read({"a.txt": b"one\r\ntwo\r\n"}, {"path": "a.txt"})
    assert out.content == "     1\tone\r\n     2\ttwo\r\n[lines 1-2 of 2]"


def test_a_file_longer_than_the_read_cap_says_so_and_points_to_run_command(monkeypatch):
    monkeypatch.setattr(file_tools, "FILE_MAX_BYTES", 20)
    # 20 bytes hold "line 1\nline 2\nline 3": line 3 has no newline yet, so it is cut in half.
    out, _ = read({"big": lines_file(5)}, {"path": "big"})
    assert out.content.startswith("     1\tline 1\n     2\tline 2\n[lines 1-2;")
    assert "only the first 20 bytes" in out.content
    assert "sed -n '3,102p' big" in out.content
    assert "line 3" not in out.content  # the half line at the cut is dropped


def test_cut_means_claude_got_less_than_it_asked_for(monkeypatch):
    def cut(content, **lines):
        return read_file({"path": "a", **lines}, FakeSandbox(files={"a": content})).cut

    assert not cut(b"one\ntwo\nthree\n")
    assert not cut(b"one\ntwo\nthree\n", end_line=2)  # it asked for only two lines
    assert cut(b"x" * 80 + b"\n" + b"y" * (FILE_LINE_CHARS + 1))  # one long line
    assert cut(b"some words\n" * FILE_OUTPUT_CHARS)  # the output cap
    monkeypatch.setattr(file_tools, "FILE_MAX_BYTES", 12)
    assert cut(b"one\ntwo\nthree\nfour\n")  # the read cap
    assert cut(b"one\ntwo\nthree\nfour\n", end_line=4)
    assert not cut(b"one\ntwo\nthree\nfour\n", end_line=2)


def test_a_start_line_past_the_read_cap_is_not_reported_as_past_the_end(monkeypatch):
    monkeypatch.setattr(file_tools, "FILE_MAX_BYTES", 20)
    out, _ = read({"big": lines_file(5000)}, {"path": "big", "start_line": 50})
    assert out.is_error
    assert "past the 20 bytes that can be read" in out.content
    assert "sed -n '50,149p' big" in out.content
    assert "past the end" not in out.content


def test_a_single_line_longer_than_the_read_cap_is_shown_not_dropped(monkeypatch):
    monkeypatch.setattr(file_tools, "FILE_MAX_BYTES", 50)
    out, _ = read({"one": b"a" * 200}, {"path": "one"})
    assert not out.is_error
    assert out.content.startswith("     1\t" + "a" * 50)


def test_the_path_in_the_sed_hint_is_shell_quoted(monkeypatch):
    monkeypatch.setattr(file_tools, "FILE_MAX_BYTES", 20)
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


# --- write_file (T4) -----------------------------------------------------------


def write(tool_input, **kwargs):
    sb = FakeSandbox(**kwargs)
    return write_file(tool_input, sb), sb


def test_content_and_path_reach_the_sandbox_exactly():
    content = '"; touch /tmp/pwned; $(id) `id`\n\u00e9\r\n'
    out, sb = write({"path": "a b/c.txt", "content": content})
    assert sb.writes == [("a b/c.txt", content.encode())]
    assert not out.is_error


@pytest.mark.parametrize(
    "content, said",
    [
        ("one\ntwo\n", "Wrote 2 lines to a.txt"),
        ("one\ntwo", "Wrote 2 lines to a.txt"),  # a last line without a newline still counts
        ("one\n", "Wrote 1 line to a.txt"),
        ("", "Wrote 0 lines to a.txt"),
    ],
)
def test_the_result_says_how_many_lines_were_written(content, said):
    out, _ = write({"path": "a.txt", "content": content})
    assert out.content == said


def test_content_of_exactly_the_cap_is_written():
    out, sb = write({"path": "a", "content": "x" * FILE_MAX_WRITE_BYTES})
    assert not out.is_error
    assert len(sb.writes[0][1]) == FILE_MAX_WRITE_BYTES


@pytest.mark.parametrize("content", ["x" * (FILE_MAX_WRITE_BYTES + 1), "\u00e9" * 500_001])
def test_content_over_the_cap_is_refused_in_bytes_and_nothing_is_written(content):
    out, sb = write({"path": "a", "content": content})
    assert out.is_error
    assert "1,000,000 bytes" in out.content
    assert sb.writes == []


def test_content_that_cannot_be_encoded_is_an_error_not_a_crash():
    out, sb = write({"path": "a", "content": "half a pair: \ud800"})
    assert out.is_error
    assert "UTF-8" in out.content
    assert sb.writes == []


@pytest.mark.parametrize(
    "tool_input",
    [
        {},
        {"path": "a"},
        {"content": "x"},
        {"path": "", "content": "x"},
        {"path": "a\x00b", "content": "x"},
        {"path": "a", "content": 5},
        {"path": "a", "content": "x", "mode": "0755"},
    ],
)
def test_write_with_invalid_input_is_an_error_and_nothing_is_written(tool_input):
    out, sb = write(tool_input)
    assert out.is_error
    assert out.content.startswith("Invalid input: ")
    assert sb.writes == []


def test_a_write_failure_is_an_error_with_the_reason_not_a_crash():
    out, _ = write(
        {"path": "sub", "content": "x"},
        error=SandboxError("sh: 1: cannot create sub: Is a directory"),
    )
    assert out.is_error
    assert "Cannot write sub" in out.content
    assert "Is a directory" in out.content


def test_write_ctrl_c_is_not_swallowed():
    with pytest.raises(KeyboardInterrupt):
        write_file({"path": "a", "content": "x"}, FakeSandbox(error=KeyboardInterrupt()))


def test_write_file_schema_agrees_with_the_model():
    generated = WriteFileInput.model_json_schema()
    props = WRITE_FILE_SCHEMA["properties"]
    assert WRITE_FILE_SCHEMA["required"] == generated["required"] == ["path", "content"]
    assert props.keys() == generated["properties"].keys()
    assert props["path"]["minLength"] == generated["properties"]["path"]["minLength"]
    assert props["content"]["type"] == generated["properties"]["content"]["type"] == "string"
    assert WRITE_FILE_SCHEMA["additionalProperties"] is generated["additionalProperties"] is False


def test_write_file_tool_definition_shape():
    assert WRITE_FILE_TOOL["name"] == "write_file"
    assert WRITE_FILE_TOOL["input_schema"] is WRITE_FILE_SCHEMA
    description = WRITE_FILE_TOOL.get("description", "")
    assert description.strip()
    assert "/workspace" not in description  # mode-neutral: the folder is in the first message


def test_claude_is_told_to_change_part_of_a_file_with_edit_file():
    # Rewriting a whole file to change one line is slow and can alter other lines.
    assert "To change part of a file, use edit_file" in WRITE_FILE_TOOL.get("description", "")


# --- edit_file (T5) ------------------------------------------------------------


def edit(files, tool_input, **kwargs):
    sb = FakeSandbox(files=files, **kwargs)
    return edit_file(tool_input, sb), sb


def test_a_unique_match_is_replaced_and_the_edit_is_shown_with_its_line_number():
    out, sb = edit(
        {"a.py": b"x = 1\ny = 2\nz = 3\n"},
        {"path": "a.py", "old_string": "x = 1", "new_string": "x = 10"},
    )
    assert sb.writes == [("a.py", b"x = 10\ny = 2\nz = 3\n")]
    assert (
        out.content
        == "Edited a.py (line 1).\n     1\tx = 10\n     2\ty = 2\n     3\tz = 3\n[lines 1-3 of 3]"
    )
    assert not out.is_error


def test_the_edit_is_shown_with_three_lines_of_context_each_side():
    assert EDIT_CONTEXT_LINES == 3
    out, _ = edit(
        {"a.txt": lines_file(20)},
        {"path": "a.txt", "old_string": "line 10\n", "new_string": "TEN\n"},
    )
    assert out.content.startswith("Edited a.txt (line 10).\n     7\tline 7\n")
    assert "    10\tTEN\n" in out.content
    assert out.content.endswith("    13\tline 13\n[lines 7-13 of 20]")


def test_context_stops_at_the_start_and_the_end_of_the_file():
    first, _ = edit(
        {"a": lines_file(20)}, {"path": "a", "old_string": "line 2\n", "new_string": "TWO\n"}
    )
    assert first.content.endswith("     5\tline 5\n[lines 1-5 of 20]")
    last, _ = edit(
        {"a": lines_file(20)}, {"path": "a", "old_string": "line 20\n", "new_string": "END\n"}
    )
    assert last.content.startswith("Edited a (line 20).\n    17\tline 17\n")
    assert last.content.endswith("    20\tEND\n[lines 17-20 of 20]")


def test_an_edit_that_adds_lines_shows_the_new_numbers_and_the_new_total():
    out, _ = edit(
        {"a": lines_file(10)},
        {"path": "a", "old_string": "line 5\n", "new_string": "five a\nfive b\nfive c\n"},
    )
    assert "     5\tfive a\n     6\tfive b\n     7\tfive c\n     8\tline 6\n" in out.content
    assert out.content.endswith("[lines 2-10 of 12]")  # new lines 5-7, and 3 lines each side


def test_an_edit_that_removes_lines_shows_the_join_and_the_new_total():
    out, sb = edit(
        {"a": lines_file(10)}, {"path": "a", "old_string": "line 5\nline 6\n", "new_string": ""}
    )
    assert sb.writes[0][1] == b"line 1\nline 2\nline 3\nline 4\nline 7\nline 8\nline 9\nline 10\n"
    assert out.content.startswith("Edited a (line 5).\n     2\tline 2\n")
    assert "     5\tline 7\n" in out.content
    assert out.content.endswith("[lines 2-8 of 8]")


def test_a_multi_line_old_string_matches_across_lines():
    out, sb = edit(
        {"a": b"def f():\n    return 1\n"},
        {
            "path": "a",
            "old_string": "def f():\n    return 1",
            "new_string": "def f():\n    return 2",
        },
    )
    assert sb.writes[0][1] == b"def f():\n    return 2\n"
    assert not out.is_error


def test_deleting_everything_says_the_file_is_empty():
    out, sb = edit({"a": b"gone\n"}, {"path": "a", "old_string": "gone\n", "new_string": ""})
    assert sb.writes == [("a", b"")]
    assert out.content == "Edited a: the file is now empty."


def test_the_shown_edit_stops_at_the_output_cap_and_says_where_to_read_on():
    big = "".join(f"new {i}\n" for i in range(5_000))
    out, _ = edit({"a": b"old\n"}, {"path": "a", "old_string": "old\n", "new_string": big})
    body, footer = out.content.rsplit("\n", 1)
    assert len(body) <= FILE_OUTPUT_CHARS + 100
    assert "read_file" in footer and "start_line=" in footer


def test_no_match_is_an_error_that_says_what_to_check_and_changes_nothing():
    out, sb = edit({"a": b"hello\n"}, {"path": "a", "old_string": "helo", "new_string": "x"})
    assert out.is_error
    assert "not found" in out.content
    assert "read_file" in out.content  # re-read: it may have changed or differ in whitespace
    assert sb.writes == []


def test_no_match_on_a_crlf_file_names_the_line_endings():
    files = {"w.txt": b"a\r\nb\r\n"}
    out, sb = edit(files, {"path": "w.txt", "old_string": "a\nb", "new_string": "x"})
    assert out.is_error
    assert "CRLF" in out.content and "\\r\\n" in out.content and "write_file" in out.content
    assert sb.writes == []


def test_a_crlf_old_string_edits_a_crlf_file():
    out, sb = edit(
        {"w.txt": b"a\r\nb\r\n"}, {"path": "w.txt", "old_string": "a\r\nb", "new_string": "x\r\ny"}
    )
    assert not out.is_error
    assert sb.writes == [("w.txt", b"x\r\ny\r\n")]


def test_several_matches_are_an_error_that_lists_their_line_numbers():
    out, sb = edit({"a": b"x\ny\nx\nz\nx\n"}, {"path": "a", "old_string": "x", "new_string": "w"})
    assert out.is_error
    assert "3 times" in out.content
    assert "lines 1, 3, 5" in out.content
    assert "surrounding" in out.content
    assert sb.writes == []


def test_only_the_first_ten_matches_are_listed():
    out, _ = edit({"a": b"x\n" * 14}, {"path": "a", "old_string": "x", "new_string": "w"})
    assert "14 times" in out.content
    assert "lines 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 and 4 more" in out.content


def test_several_matches_error_offers_replace_all():
    out, _ = edit({"a": b"x\nx\n"}, {"path": "a", "old_string": "x", "new_string": "w"})
    assert out.is_error and "replace_all" in out.content


def test_replace_all_replaces_every_match_and_says_how_many():
    out, sb = edit(
        {"a": b"x\ny\nx\nz\nx\n"},
        {"path": "a", "old_string": "x", "new_string": "w", "replace_all": True},
    )
    assert not out.is_error
    assert sb.writes == [("a", b"w\ny\nw\nz\nw\n")]
    assert out.content.startswith("Edited a: 3 places replaced.\n")
    assert "     1\tw\n     2\ty\n     3\tw\n     4\tz\n     5\tw" in out.content
    assert out.content.endswith("[the file now has 5 lines]")


def test_replace_all_with_one_match_works_like_a_plain_edit():
    out, sb = edit(
        {"a": b"x\ny\n"}, {"path": "a", "old_string": "x", "new_string": "w", "replace_all": True}
    )
    assert sb.writes == [("a", b"w\ny\n")]
    assert out.content.startswith("Edited a (line 1).")


def test_replace_all_with_no_match_is_still_an_error():
    out, sb = edit(
        {"a": b"x\n"}, {"path": "a", "old_string": "q", "new_string": "w", "replace_all": True}
    )
    assert out.is_error and "not found" in out.content
    assert sb.writes == []


def test_replace_all_shows_separate_windows_for_far_apart_matches():
    text = "x\n" + "pad\n" * 20 + "x\n"
    out, _ = edit(
        {"a": text.encode()},
        {"path": "a", "old_string": "x", "new_string": "w", "replace_all": True},
    )
    shown = [line.split("\t")[0].strip() for line in out.content.splitlines() if "\t" in line]
    assert shown == ["1", "2", "3", "4", "19", "20", "21", "22"]
    assert "..." in out.content


def test_replace_all_numbers_later_windows_by_the_new_file():
    # each replacement adds a line, so the second match moves from line 12 to line 13
    text = "x\n" + "pad\n" * 10 + "x\n"
    out, _ = edit(
        {"a": text.encode()},
        {"path": "a", "old_string": "x", "new_string": "w\nv", "replace_all": True},
    )
    assert "    13\tw\n    14\tv" in out.content


def test_replace_all_stops_at_the_output_cap_and_lists_the_matches_not_shown():
    text = ("x\n" + "pad\n" * 10) * 400
    out, _ = edit(
        {"a": text.encode()},
        {"path": "a", "old_string": "x", "new_string": "w", "replace_all": True},
    )
    assert "400 places replaced" in out.content
    assert len(out.content) <= FILE_OUTPUT_CHARS + 500
    footer = out.content.rsplit("\n", 1)[1]
    assert "more edits at lines" in footer and "and " in footer and "more" in footer


def test_a_replace_all_result_over_the_write_cap_is_refused_before_it_is_built():
    # built, this would be 200 MB; the size is worked out from the match count instead
    files = {"a": b"a" * 200_000}
    out, sb = edit(
        files, {"path": "a", "old_string": "a", "new_string": "b" * 1_000, "replace_all": True}
    )
    assert out.is_error and "run_command" in out.content
    assert sb.writes == []


def test_an_edit_that_changes_nothing_is_an_error():
    out, sb = edit({"a": b"x\n"}, {"path": "a", "old_string": "x", "new_string": "x"})
    assert out.is_error
    assert "same" in out.content
    assert sb.reads == [] and sb.writes == []


def test_a_file_that_is_not_utf8_points_to_run_command():
    out, sb = edit(
        {"a": "caf\xe9\n".encode("latin-1")}, {"path": "a", "old_string": "x", "new_string": "y"}
    )
    assert out.is_error
    assert "UTF-8" in out.content and "run_command" in out.content
    assert sb.writes == []


def test_a_file_over_the_read_cap_points_to_run_command(monkeypatch):
    monkeypatch.setattr(file_tools, "FILE_MAX_BYTES", 20)
    out, sb = edit({"big": b"a" * 21}, {"path": "big", "old_string": "a", "new_string": "b"})
    assert out.is_error
    assert "20 bytes" in out.content and "run_command" in out.content
    assert sb.writes == []


def test_a_file_of_exactly_the_read_cap_can_be_edited(monkeypatch):
    monkeypatch.setattr(file_tools, "FILE_MAX_BYTES", 20)
    out, sb = edit({"f": b"a" * 19 + b"b"}, {"path": "f", "old_string": "b", "new_string": "c"})
    assert not out.is_error
    assert sb.writes == [("f", b"a" * 19 + b"c")]


def test_a_result_over_the_write_cap_points_to_run_command_and_writes_nothing(monkeypatch):
    monkeypatch.setattr(file_tools, "FILE_MAX_WRITE_BYTES", 30)
    out, sb = edit({"a": b"aaaa\n"}, {"path": "a", "old_string": "aaaa", "new_string": "b" * 40})
    assert out.is_error
    assert "30 bytes" in out.content and "run_command" in out.content
    assert sb.writes == []


def test_a_new_string_that_cannot_be_encoded_is_an_error_not_a_crash():
    out, sb = edit(
        {"a": b"x\n"}, {"path": "a", "old_string": "x", "new_string": "half a pair: \ud800"}
    )
    assert out.is_error
    assert "UTF-8" in out.content
    assert sb.writes == []


def test_editing_a_missing_file_is_an_error_with_the_reason():
    out, _ = edit({}, {"path": "nope.py", "old_string": "x", "new_string": "y"})
    assert out.is_error
    assert "Cannot edit nope.py" in out.content
    assert "No such file" in out.content


@pytest.mark.parametrize(
    "tool_input",
    [
        {},
        {"path": "a", "new_string": "y"},
        {"path": "a", "old_string": "x"},
        {"path": "a", "old_string": "", "new_string": "y"},  # would match everywhere
        {"path": "", "old_string": "x", "new_string": "y"},
        {"path": "a\x00b", "old_string": "x", "new_string": "y"},
        {"path": "a", "old_string": "x", "new_string": 5},
        {"path": "a", "old_string": "x", "new_string": "y", "mode": "0755"},
    ],
)
def test_edit_with_invalid_input_is_an_error_and_nothing_is_read_or_written(tool_input):
    out, sb = edit({"a": b"x\n"}, tool_input)
    assert out.is_error
    assert out.content.startswith("Invalid input: ")
    assert sb.reads == [] and sb.writes == []


def test_a_failed_write_is_an_error_with_the_reason():
    out, _ = edit(
        {"a": b"x\n"},
        {"path": "a", "old_string": "x", "new_string": "y"},
        write_error=SandboxError("sh: 1: cannot create a: Read-only file system"),
    )
    assert out.is_error
    assert "Cannot write a" in out.content and "Read-only" in out.content


def test_edit_ctrl_c_is_not_swallowed():
    with pytest.raises(KeyboardInterrupt):
        edit_file(
            {"path": "a", "old_string": "x", "new_string": "y"},
            FakeSandbox(error=KeyboardInterrupt()),
        )


def test_edit_file_schema_agrees_with_the_model():
    generated = EditFileInput.model_json_schema()
    props = EDIT_FILE_SCHEMA["properties"]
    assert (
        EDIT_FILE_SCHEMA["required"]
        == generated["required"]
        == ["path", "old_string", "new_string"]
    )
    assert props["replace_all"]["type"] == "boolean"
    assert EditFileInput.model_fields["replace_all"].default is False
    assert props.keys() == generated["properties"].keys()
    for name in ("path", "old_string"):
        assert props[name]["minLength"] == generated["properties"][name]["minLength"] == 1
    assert props["new_string"]["type"] == generated["properties"]["new_string"]["type"] == "string"
    assert EDIT_FILE_SCHEMA["additionalProperties"] is generated["additionalProperties"] is False


def test_edit_file_tool_definition_shape():
    assert EDIT_FILE_TOOL["name"] == "edit_file"
    assert EDIT_FILE_TOOL["input_schema"] is EDIT_FILE_SCHEMA
    description = EDIT_FILE_TOOL.get("description", "")
    assert description.strip()
    assert "/workspace" not in description  # mode-neutral: the folder is in the first message


MIXED = "now has both CRLF and LF line endings"


@pytest.mark.parametrize("replace_all", [False, True])
def test_adding_an_lf_line_to_a_crlf_file_is_done_but_warned_about(replace_all):
    sb = FakeSandbox(files={"a": b"one\r\ntwo\r\ntwo!\r\n"})
    old = "two" if replace_all else "one"
    tool_input = {"path": "a", "old_string": old, "new_string": "x\ny", "replace_all": replace_all}
    out = edit_file(tool_input, sb)
    assert not out.is_error
    assert sb.writes[0][1].count(b"x\ny") == (2 if replace_all else 1)
    assert MIXED in out.content
    assert "\\r\\n in new_string" in out.content


@pytest.mark.parametrize(
    "data, old, new",
    [
        (b"one\r\ntwo\r\n", "one", "x\r\ny"),  # the added line is CRLF too
        (b"one\r\ntwo\r\n", "one", "x"),  # no line added
        (b"one\ntwo\n", "one", "x\ny"),  # an LF file
        (b"one\r\ntwo\n", "one", "x\ny"),  # mixed before the edit
        (b"one\r\ntwo", "\r\n", "\n"),  # every ending converted: nothing is mixed
    ],
)
def test_no_line_ending_warning_when_the_edit_did_not_mix_them(data, old, new):
    sb = FakeSandbox(files={"a": data})
    out = edit_file({"path": "a", "old_string": old, "new_string": new}, sb)
    assert not out.is_error
    assert MIXED not in out.content


def test_replace_all_is_only_suggested_when_every_match_should_change():
    # Offered as an equal choice, it is an easy way past the error that edits too much.
    sb = FakeSandbox(files={"a": b"x\nx\n"})
    out = edit_file({"path": "a", "old_string": "x", "new_string": "y"}, sb)
    assert "Only if every one should change" in out.content
    assert "only if every one should change" in EDIT_FILE_TOOL.get("description", "")


def test_claude_is_told_that_an_empty_new_string_deletes_the_text():
    assert "empty to delete" in EDIT_FILE_SCHEMA["properties"]["new_string"]["description"]


@pytest.mark.parametrize("tool", [READ_FILE_TOOL, EDIT_FILE_TOOL], ids=lambda t: t["name"])
def test_claude_is_warned_that_line_numbers_are_not_part_of_the_file(tool):
    # edit_file doesn't strip a copied number, so both descriptions have to warn about it.
    description = tool.get("description", "")
    assert "line number and tab" in description
    assert "not part of the file" in description
    # In old_string a copied number fails the edit; in new_string it ends up in the file.
    assert "`old_string` and `new_string`" in description


# --- run by hand -----------------------------------------------------------------

if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["--list"]:
        sys.exit(pytest.main([__file__, "--collect-only", "-q"]))
    selection = ["-k", " or ".join(args)] if args else []
    sys.exit(pytest.main([__file__, "-v", *selection]))
