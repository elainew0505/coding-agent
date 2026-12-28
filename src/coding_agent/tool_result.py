"""
tool_result.py - what every tool hands back to the loop, and the error for bad input.
Shared by tools.py and file_tools.py.
"""

from dataclasses import dataclass


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    # For the trajectory's steps only; Claude is sent just the two above.
    exit_code: int | None = None  # run_command, when the command ran
    cut: bool = False  # Claude got less than it asked for, because of a size limit


def invalid_input(error):
    """A short is_error result for input that failed validation (no docs links)."""
    problems = "; ".join(
        f"{'.'.join(str(part) for part in err['loc']) or 'input'}: {err['msg']}"
        for err in error.errors(include_url=False)
    )
    return ToolResult(f"Invalid input: {problems}", is_error=True)
