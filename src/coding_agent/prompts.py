"""
prompts.py - the text sent to the model. The system prompts and tool descriptions
never change between requests, so prompt caching keeps hitting (CLAUDE.md § Claude
API conventions); what differs by mode or task goes in the first message.
"""

from coding_agent.config import (
    EDIT_CONTEXT_LINES,
    FILE_LINE_CHARS,
    FILE_MAX_BYTES,
    FILE_MAX_WRITE_BYTES,
    FILE_OUTPUT_CHARS,
    NORMAL,
)

# SPEC.md § System prompt: one per tool set (T1). They name no folder and say
# nothing about git or who checks the work: first_message() does, because those
# facts differ by mode and these texts are shared by every mode.
_SYSTEM_PROMPT = """\
You are a coding agent working on a repo inside a container with no network. \
{tools}

- Explore before editing: {explore}.
- After a change, run the repo's tests if it has them.
- End with a short summary of what you changed and how you checked it.\
"""

SYSTEM_PROMPTS = {
    "bash": _SYSTEM_PROMPT.format(
        tools="You have one tool, run_command.",
        explore="read the relevant files with ls, cat and grep",
    ),
    "all": _SYSTEM_PROMPT.format(
        tools="Read and edit files with read_file, write_file and edit_file, and use "
        "run_command for everything else.",
        explore="find the relevant files with ls and grep, and read them with read_file",
    ),
}


def first_message(task):
    """The first user message of a `coding-agent` run: the facts of this mode,
    then the task as typed (SPEC.md § First message)."""
    return f"""\
The repo is a copy of the user's repo at {NORMAL.workdir}, your working folder.

- {NORMAL.workdir} is not a git repo and must not become one: don't run `git init` \
anywhere in it. The harness tracks your changes itself.
- When you finish, the user reviews a diff of every change you made, so keep \
changes focused on the task.

The task:

{task}"""


def eval_first_message(issue, workdir):
    """The first user message of an eval run (docs/decisions/0008-eval.md, A4)."""
    return f"""\
The project is at {workdir}, your working folder, and its Python environment is active.

- {workdir} is a git repo, at a commit that still has the issue below. You can \
look at its history, but don't commit, stash or check out anything.
- Reproduce the problem before you fix it.
- Change the project's source files only, not its tests or configuration.
- Delete any scratch files you made.

Fix this issue:

{issue}"""


# What the model is told about run_command (SPEC.md § The run_command tool), one per tool set.
_RUN_COMMAND_DESCRIPTION = """\
Run one bash command in the working folder and get back its exit code and \
combined stdout and stderr.

- Each call starts a fresh shell in the working folder: `cd` and variables \
don't carry over, so chain steps with `&&`.
- There is no network: `pip install`, `curl` and `git clone` won't work.
- {editing}
- Long output is cut to its first and last 5,000 characters.\
"""

RUN_COMMAND_DESCRIPTIONS = {
    "bash": _RUN_COMMAND_DESCRIPTION.format(
        editing="Edit files with heredocs (`cat <<'EOF' > file`), `sed -i` or a short "
        "Python script."
    ),
    "all": _RUN_COMMAND_DESCRIPTION.format(
        editing="To read and edit files, use read_file, write_file and edit_file. Use this "
        "tool for everything else: searching (`grep`, `find`), tests, scripts, git and "
        "package tools."
    ),
}

# What the model is told about read_file (SPEC.md T3). It names no folder: the
# working folder comes in the first message, so the text is the same in every mode.
READ_FILE_DESCRIPTION = f"""\
Read a text file and get its lines back, each with its line number.

- `path` is relative to the working folder, or absolute.
- `start_line` and `end_line` (1-based, inclusive) read part of a file. The \
result ends with a footer that gives the lines shown and the `start_line` to \
continue from.
- The line number and tab before each line are not part of the file: leave them \
out of edit_file's `old_string` and `new_string`.
- A result stops at {FILE_OUTPUT_CHARS:,} characters, and a line at \
{FILE_LINE_CHARS:,}.
- Only the first {FILE_MAX_BYTES:,} bytes of a file can be read: use run_command \
for later lines. Binary files can't be read.\
"""

# What the model is told about write_file (SPEC.md T4). Like read_file's, it names no folder.
WRITE_FILE_DESCRIPTION = f"""\
Write a whole file: create it, with any missing folders, or replace it with `content`.

- `path` is relative to the working folder, or absolute.
- An existing file is replaced entirely, so `content` must be all of the new \
file. To change part of a file, use edit_file instead.
- `content` is at most {FILE_MAX_WRITE_BYTES:,} bytes.\
"""

# What the model is told about edit_file (SPEC.md T5). Like the others, it names no folder.
EDIT_FILE_DESCRIPTION = f"""\
Replace one exact piece of text in an existing file, and see the result.

- `path` is relative to the working folder, or absolute. The file must exist: \
use write_file to create one.
- `old_string` must match the file exactly, including whitespace and \
indentation, and must appear once. If it appears more than once, add \
surrounding lines to make it unique; set `replace_all` only if every one should change.
- The line number and tab that read_file shows before each line are not part of \
the file: leave them out of `old_string` and `new_string`.
- The result shows the edited lines with {EDIT_CONTEXT_LINES} lines of context on each side, \
numbered.
- A file over {FILE_MAX_BYTES:,} bytes, or one that isn't UTF-8, can't be edited: \
use run_command (`sed -i`, or a short Python script).\
"""
