"""Error types for the deterministic code-generation factory."""

from __future__ import annotations


class FactoryError(ValueError):
    """Base error for factory operations."""


class SpecError(FactoryError):
    """Raised when an artifact specification is malformed or unsupported."""


class GenerationError(FactoryError):
    """Raised when a family cannot validate or render a specification."""


class CheckError(FactoryError):
    """Raised when generated output fails static verification."""
