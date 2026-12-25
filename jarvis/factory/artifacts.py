"""Generated artifact file values."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath

from .errors import SpecError

_ALLOWED_ROLES = frozenset({"source", "test"})


@dataclass(frozen=True)
class GeneratedFile:
    """One generated Python file with a safe relative path and SHA-256."""

    path: str
    content: str
    role: str

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path or self.path.startswith("/"):
            raise SpecError("generated file path must be relative")
        if "\\" in self.path or "\x00" in self.path:
            raise SpecError("generated file path must be a clean POSIX path")
        posix = PurePosixPath(self.path)
        if posix.as_posix() != self.path or any(part in {"", ".", ".."} for part in posix.parts):
            raise SpecError(f"unsafe generated file path: {self.path!r}")
        if posix.suffix != ".py":
            raise SpecError(f"generated file must be Python: {self.path!r}")
        if self.role not in _ALLOWED_ROLES:
            raise SpecError(f"unknown generated file role: {self.role!r}")
        if not isinstance(self.content, str) or not self.content.strip():
            raise SpecError(f"generated file is empty: {self.path!r}")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()
