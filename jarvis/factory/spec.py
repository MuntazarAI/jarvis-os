"""Strict, deterministic artifact specification loading."""

from __future__ import annotations

import json
import keyword
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import SpecError

ARTIFACT_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
FAMILY_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
MAX_SPEC_BYTES = 256 * 1024
MAX_ARTIFACT_NAME_LENGTH = 64
_ALLOWED_TOP_LEVEL = frozenset({"family", "name", "version", "config"})


def validate_artifact_name(value: str) -> str:
    """Validate an artifact name used as a generated module name."""
    if (
        not isinstance(value, str)
        or len(value) > MAX_ARTIFACT_NAME_LENGTH
        or not ARTIFACT_NAME_RE.fullmatch(value)
    ):
        raise SpecError(
            "artifact name must be lowercase snake_case "
            f"(max {MAX_ARTIFACT_NAME_LENGTH} characters)"
        )
    if keyword.iskeyword(value):
        raise SpecError("artifact name must not be a Python keyword")
    return value


def _check_json_value(value: Any, path: str) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SpecError(f"{path} must be a finite number")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_json_value(item, f"{path}[{index}]")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise SpecError(f"{path} keys must be strings")
            _check_json_value(item, f"{path}.{key}")
        return
    raise SpecError(f"{path} must contain JSON-compatible values")


def _copy_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _copy_json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_json_value(item) for item in value]
    return value


@dataclass(frozen=True)
class ArtifactSpec:
    """A validated artifact request: family, module name, version and config."""

    family: str
    name: str
    version: str
    config: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.family, str) or not FAMILY_NAME_RE.fullmatch(self.family):
            raise SpecError("family must be lowercase snake_case")
        validate_artifact_name(self.name)
        if not isinstance(self.version, str) or not SEMVER_RE.fullmatch(self.version):
            raise SpecError("version must be semantic version MAJOR.MINOR.PATCH")
        if not isinstance(self.config, Mapping):
            raise SpecError("config must be a mapping")
        _check_json_value(self.config, "config")
        object.__setattr__(self, "config", _copy_json_value(self.config))

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> ArtifactSpec:
        """Build a spec from a decoded JSON object."""
        if not isinstance(payload, Mapping):
            raise SpecError("artifact spec must be a JSON object")
        unknown = sorted(str(key) for key in payload if key not in _ALLOWED_TOP_LEVEL)
        if unknown:
            raise SpecError(f"unknown top-level field(s): {', '.join(unknown)}")
        missing = sorted(_ALLOWED_TOP_LEVEL.difference(payload))
        if missing:
            raise SpecError(f"missing top-level field(s): {', '.join(missing)}")
        return cls(
            family=payload["family"],
            name=payload["name"],
            version=payload["version"],
            config=payload["config"],
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a detached JSON-compatible copy of this spec."""
        return {
            "family": self.family,
            "name": self.name,
            "version": self.version,
            "config": _copy_json_value(self.config),
        }


def load_spec_file(path: str | Path) -> ArtifactSpec:
    """Read and validate a JSON artifact spec with a bounded file size."""
    spec_path = Path(path)
    try:
        raw = spec_path.read_bytes()
    except OSError as exc:
        raise SpecError(f"cannot read spec file: {exc}") from exc
    if len(raw) > MAX_SPEC_BYTES:
        raise SpecError(f"spec file exceeds {MAX_SPEC_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SpecError("spec file must be UTF-8") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SpecError(
            f"invalid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}"
        ) from exc
    except RecursionError as exc:
        raise SpecError("spec JSON is nested too deeply") from exc
    return ArtifactSpec.from_dict(payload)
