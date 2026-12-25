"""Family interface implemented by each built-in generator."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from ..artifacts import GeneratedFile
from ..spec import ArtifactSpec


class Family(Protocol):
    """A generator family with strict config validation and rendering."""

    name: str
    description: str

    def validate(self, name: str, config: Mapping[str, Any]) -> None:
        """Reject an invalid config with GenerationError."""
        ...

    def render(self, spec: ArtifactSpec) -> tuple[GeneratedFile, ...]:
        """Render deterministic source and test files."""
        ...
