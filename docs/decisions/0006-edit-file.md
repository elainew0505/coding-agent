# 0006: `edit_file`

- **Status:** accepted; implemented 2026-12-26 in PR [#11](https://github.com/elainew0505/coding-agent/pull/11)
- **Rules:** [SPEC.md](../SPEC.md) § File tools (T5)
- **Code:** `src/coding_agent/file_tools.py`
- **Tests:** `tests/test_file_tools.py`, `tests/e2e/test_tools_e2e.py`

## Questions decided

| Question | Decision | Why |
|---|---|---|
| How does Claude say what to change? | The exact old text and the new text | The most common shape in coding agents, and it still works when lines have moved |
| Where is the replacement done? | In the program's memory, then the whole file is written back | The container only needs `head`, `cat` and `sh`, so it works in every eval image, and it can be tested without Docker |
| What does `edit_file` return? | The edited lines with 3 lines of context each side | Claude can spot a wrong place or bad indentation without a second read, and it stays cheap |
| What if `old_string` appears more than once? | An error with the line numbers of the first 10 matches | "More than one match" alone makes Claude guess which one it meant |
| Near matches | Never used; the text must match exactly | Guessing can quietly change the wrong place |
| Empty `old_string` | An error | Creating files is `write_file`'s job |
| Empty `new_string` | Deletes the text, and the description says so | Claude shouldn't have to guess |
| `replace_all` | Suggested only if every match should change | As an equal choice it is an easy way past the error, and edits too much |
| Windows line endings | Kept exactly, and a failed match explains them | Nothing Claude didn't target is changed |
| An LF line added to a Windows file | The edit is kept, with a warning | Converting silently would be a guess |
| Must Claude read a file before editing it? | No | Needs memory between calls. In the backlog |
| Several edits in one call | No | In the backlog |

## Left out for now

To revisit after the first eval run: a closest-match suggestion when `edit_file` finds no match (it needs a similarity search), and post-edit syntax or lint checks (they need tools in every task image, and the container has no network). The CRLF hint and the line numbers of non-unique matches cover the common cases; the trajectories, which hold every tool result, will show how often an edit fails and whether more is needed.
