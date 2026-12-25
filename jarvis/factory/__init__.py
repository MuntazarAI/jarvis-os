"""Deterministic, spec-driven code generation factory."""

from __future__ import annotations

from .artifacts import GeneratedFile
from .builder import WriteReport, build_artifact, write_artifact
from .checks import CheckReport, check_generated
from .errors import CheckError, FactoryError, GenerationError, SpecError
from .families import FAMILIES, Family, family_names, get_family
from .spec import ArtifactSpec, load_spec_file

__all__ = [
    "FAMILIES",
    "ArtifactSpec",
    "CheckError",
    "CheckReport",
    "FactoryError",
    "Family",
    "GeneratedFile",
    "GenerationError",
    "SpecError",
    "WriteReport",
    "build_artifact",
    "check_generated",
    "family_names",
    "get_family",
    "load_spec_file",
    "write_artifact",
]
