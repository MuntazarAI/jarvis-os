"""Safe artifact builder and deterministic file writer for the factory."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .artifacts import GeneratedFile
from .checks import check_generated
from .errors import CheckError, GenerationError, SpecError
from .families import FAMILIES, Family
from .spec import ArtifactSpec


@dataclass(frozen=True)
class WriteReport:
    """Summary of a safe artifact write."""

    written: tuple[str, ...]
    unchanged: tuple[str, ...]


def build_artifact(
    spec: ArtifactSpec,
    *,
    families: Mapping[str, Family] | None = None,
) -> tuple[GeneratedFile, ...]:
    """Validate, render and statically check an artifact specification."""
    registry = FAMILIES if families is None else families
    family = registry.get(spec.family)
    if family is None:
        available = ", ".join(sorted(registry))
        raise SpecError(f"unknown family: {spec.family} (available: {available})")
    family.validate(spec.name, spec.config)
    files = tuple(family.render(spec))
    report = check_generated(files)
    if not report.ok:
        raise CheckError("; ".join(report.errors))
    return files


def _plan_targets(
    root: Path, files: Sequence[GeneratedFile], *, force: bool
) -> list[tuple[GeneratedFile, Path, bool]]:
    plan: list[tuple[GeneratedFile, Path, bool]] = []
    for generated in files:
        parts = generated.path.split("/")
        current = root
        for part in parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise GenerationError(
                    f"refusing to write through symlinked directory: {generated.path}"
                )
        target = current / parts[-1]
        if target.is_symlink():
            raise GenerationError(
                f"refusing to write through symlink: {generated.path}"
            )
        try:
            resolved_parent = target.parent.resolve(strict=False)
            resolved_parent.relative_to(root)
        except ValueError as exc:
            raise GenerationError(
                f"generated path escapes output directory: {generated.path}"
            ) from exc
        if target.exists():
            if not target.is_file():
                raise GenerationError(
                    f"generated target is not a regular file: {generated.path}"
                )
            existing = target.read_bytes()
            desired = generated.content.encode("utf-8")
            if existing == desired:
                plan.append((generated, target, False))
                continue
            if not force:
                raise GenerationError(
                    f"refusing to overwrite differing file without force: {generated.path}"
                )
        plan.append((generated, target, True))
    return plan


def _atomic_write(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(temp_name, target)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def write_artifact(
    files: Sequence[GeneratedFile],
    out_dir: str | Path,
    *,
    force: bool = False,
) -> WriteReport:
    """Atomically write checked files under *out_dir* without escaping it."""
    if not files:
        raise GenerationError("no generated files to write")
    report = check_generated(files)
    if not report.ok:
        raise CheckError("; ".join(report.errors))
    root = Path(out_dir).expanduser().resolve(strict=False)
    if root.exists() and not root.is_dir():
        raise GenerationError(f"output path is not a directory: {root}")
    plan = _plan_targets(root, files, force=force)
    root.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    unchanged: list[str] = []
    for generated, target, should_write in plan:
        if should_write:
            _atomic_write(target, generated.content)
            written.append(generated.path)
        else:
            unchanged.append(generated.path)
    return WriteReport(written=tuple(written), unchanged=tuple(unchanged))
