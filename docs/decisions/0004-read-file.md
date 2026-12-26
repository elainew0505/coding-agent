# 0004: `read_file`

- **Status:** accepted; implemented 2026-12-26 in PR [#11](https://github.com/elainew0505/coding-agent/pull/11)
- **Rules:** [SPEC.md](../SPEC.md) § File tools (T3)
- **Code:** `src/coding_agent/file_tools.py`
- **Tests:** `tests/test_file_tools.py`, `tests/e2e/test_tools_e2e.py`

## Questions decided

| Question | Decision | Why |
|---|---|---|
| What if a file is too long to show at once? | Show the first part, and end with the lines shown and where to continue | Claude gets something useful from the first call. The CodeCrafters agent refuses instead, because a cut result can pass for the whole file; the closing line answers that. Check in the eval's trajectories that Claude doesn't overlook it |
| How does Claude ask for part of a file? | First and last line, both included | It matches how the footer reports a result ("lines 1-273"). The CodeCrafters agent takes a first line and a count, which suits "found it at 412, show the next 40"; both work, so there was no reason to switch |
| Why does reading stop at the first 1,000,000 bytes? | It keeps the harness's memory bounded, because the file is held there | Files that big are rare in a repo, and the footer says how to read later lines with `run_command` |
| Why does a result stop at 10,000 characters? | No reason was recorded; it is the same size as `run_command`'s output cap | Probably too small: a 1,000-line file (about 37,000 characters with its line numbers) took 4 reads, against 1 in the CodeCrafters agent, whose limit is 100,000 bytes. Bigger reads fill the context faster, so the eval decides |
| What if Claude copies `read_file`'s line numbers into an edit? | Both descriptions warn that they aren't part of the file; `edit_file` doesn't strip them | Stripping is a guess that could damage real text starting with a number and a tab. Added after comparing with the CodeCrafters agent |
| What if a file is binary, or past the size limit? | An error or footer that says what to do with `run_command` instead | Claude is never stuck where bash would work. The other file tools do the same |
| What if a file is named `-`? | The path is sent as `./-` | `head` reads standard input for `-`, so the file looked empty. Found in review |

## Compared with the CodeCrafters agent

Checked on 2026-12-26 against every point in that repo's note, `notes/decisions/005-read-line-numbers-and-ranges.md`. The choices above aren't repeated.

| Point in its note | `read_file` | Why |
|---|---|---|
| Limit the result or the file? | The result, plus the 1,000,000-byte stop | A big file stays readable in parts, and asking for a huge range can't get around the limit |
| What counts toward the limit? | The numbered lines; not the footer | The line numbers cost context too |
| Limit in bytes or characters? | Characters for the result, bytes for the file | Characters are only a rough guide to cost for non-English text; the result limit is small enough for that not to matter |
| Number every read, or only parts? | Every read | One format, and Claude always knows where it is |
| How are lines counted? | From 1, split only on `\n` | The numbers agree with `grep -n`, so a search result can be passed straight in |
| A range past the end of the file | Shows the lines that exist | It usually means "the rest" |
| A start past the end, below 1, or after the end line | An error that says what is wrong | Claude can correct it in one step |
| An empty file | `(empty file)` | It can't be mistaken for a failed call |
| One very long line | Cut at 2,000 characters, with its length. That repo returns an error | The rest of the file still shows |
| Windows line endings | The `\r` is kept. That repo hides it | `edit_file` matches exactly, so Claude needs to see it |
| Text that isn't UTF-8 | Shown, with `�` for what can't be decoded. That repo returns an error | Most of the file is still useful, and `edit_file` refuses to change it |
| Should searching be part of reading? | No, use `grep` through `run_command` | Finding and fetching are different jobs |

## Known limitations

All shared with that repo: the output doesn't show whether the file ends with a newline; an invisible marker at the start of some Windows files (a BOM) shows up in line 1; and each call has its own limit, so many reads in one turn can still add up.

## What the first real run showed

Haiku 5.5 read the code with `cat`, although the prompt says to use `read_file`. One run is too few to conclude anything, so check this in the eval.
