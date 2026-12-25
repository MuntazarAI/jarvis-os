"""Static verification of generated Python artifacts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .artifacts import GeneratedFile


@dataclass(frozen=True)
class CheckReport:
    """Outcome of static checks over an artifact's generated files."""

    ok: bool
    errors: tuple[str, ...]


def check_generated(files: Sequence[GeneratedFile]) -> CheckReport:
    """Compile every generated file and require both source and test output."""
    errors: list[str] = []
    seen_paths: set[str] = set()
    roles: set[str] = set()
    if not files:
        errors.append("artifact produced no files")
    for generated in files:
        if generated.path in seen_paths:
            errors.append(f"duplicate generated path: {generated.path}")
        seen_paths.add(generated.path)
        roles.add(generated.role)
        try:
            compile(generated.content, generated.path, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as exc:
            errors.append(f"{generated.path}: invalid Python: {exc}")
    if "source" not in roles:
        errors.append("artifact must include at least one source file")
    if "test" not in roles:
        errors.append("artifact must include at least one test file")
    return CheckReport(ok=not errors, errors=tuple(errors))
