# 0006: `write_file`

- **Status:** accepted; implemented 2026-12-26 in PR [#11](https://github.com/elainew0505/coding-agent/pull/11)
- **Rules:** [SPEC.md](../SPEC.md) § File tools (T4)
- **Code:** `src/coding_agent/file_tools.py`
- **Tests:** `tests/test_file_tools.py`, `tests/e2e/test_tools_e2e.py`

## Questions decided

| Question | Decision | Why |
|---|---|---|
| Is the write limit in characters or bytes? | Bytes, after UTF-8 encoding | Bytes are what is actually written |
| How do the path and content get into the container? | The path as its own argument, the content on standard input | Neither is ever read as shell text. Tests try quotes, `$(…)` and backticks |

## Compared with the CodeCrafters agent

Checked on 2026-12-26. That repo has no note for its Write tool; the points come from its code, its Edit note (`004-edit-tool.md`) and its backlog.

| Point | `write_file` | Why |
|---|---|---|
| Which tool for a small change? | The description points to `edit_file` | Rewriting a whole file to change one line is slower, and Claude can alter other lines by accident. Added after this comparison |
| The folder doesn't exist | Created. That repo returns an error | The error only costs a second call; a mistyped folder shows up in the diff |
| The file already exists | Replaced, and the description says so. Its permissions are kept, so a script stays executable | One tool both creates and replaces |
| What Claude hears back | The number of lines written | A quick check that all the content arrived |
| Text encoding and line endings | Always UTF-8, and written exactly as given. That repo uses the computer's default encoding | The same result on every machine |
| Safe if interrupted halfway? | No, the same as that repo | Only the copy in the container can be left half-written, and the diff shows it. In the backlog |
