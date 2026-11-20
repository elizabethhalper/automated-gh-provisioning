"""Formatting and ordering for problems (the non-fatal findings). Pure."""

from __future__ import annotations

from collections.abc import Sequence

from ghprov.models import Problem, Severity

_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}


def has_errors(problems: Sequence[Problem]) -> bool:
    return any(problem.severity == Severity.ERROR for problem in problems)


def sort_problems(problems: Sequence[Problem]) -> list[Problem]:
    """Errors first, then warnings, then info. Stable within each severity."""
    return sorted(problems, key=lambda problem: _ORDER[problem.severity])


def problem_text(problem: Problem) -> str:
    where = f"{problem.org}: " if problem.org else ""
    return f"{where}{problem.code}: {problem.message}"


def problem_line(problem: Problem) -> str:
    return f"[{problem.severity}] {problem_text(problem)}"
