"""Record family: immutable validated records with JSON adapters and tests."""

from __future__ import annotations

import keyword
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..artifacts import GeneratedFile
from ..errors import GenerationError
from ..spec import ArtifactSpec
from .common import (
    IDENTIFIER_RE,
    check_identifier,
    check_keys,
    check_list,
    check_mapping,
    generated_header,
    snake_to_pascal,
)

_TYPES = frozenset({"str", "int", "float", "bool", "list[str]", "list[int]"})
_REQUIRED_KEYS = frozenset({"name", "type"})
_OPTIONAL_KEYS = frozenset({"required", "default", "min_length", "max_length", "choices"})
_RESERVED_FIELDS = frozenset({"from_dict", "to_dict", "self"})
_MAX_FIELDS = 64
_MAX_CHOICES = 64


@dataclass(frozen=True)
class _Field:
    name: str
    kind: str
    required: bool
    default: Any
    has_default: bool
    min_length: int | None
    max_length: int | None
    choices: tuple[Any, ...] | None


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _matches_type(value: Any, kind: str) -> bool:
    if kind == "str":
        return isinstance(value, str)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "float":
        return _is_number(value)
    if kind == "bool":
        return isinstance(value, bool)
    item_kind = "str" if kind == "list[str]" else "int"
    return isinstance(value, list) and all(
        _matches_type(item, item_kind) for item in value
    )


def _check_value(value: Any, field: _Field) -> str | None:
    if not _matches_type(value, field.kind):
        return f"must be of type {field.kind}"
    if field.choices is not None and value not in field.choices:
        return "must be one of the configured choices"
    if field.kind in ("str", "list[str]", "list[int]"):
        length = len(value)
        if field.min_length is not None and length < field.min_length:
            return f"length must be at least {field.min_length}"
        if field.max_length is not None and length > field.max_length:
            return f"length must be at most {field.max_length}"
    return None


def _parse_field(raw: Mapping[str, Any], index: int) -> _Field:
    label = f"fields[{index}]"
    check_keys(raw, required=_REQUIRED_KEYS, optional=_OPTIONAL_KEYS, label=label)
    name = check_identifier(raw["name"], label=f"{label}.name")
    if name in _RESERVED_FIELDS:
        raise GenerationError(f"{label}.name uses reserved identifier: {name}")
    kind = raw["type"]
    if not isinstance(kind, str) or kind not in _TYPES:
        raise GenerationError(
            f"{label}.type must be one of: {', '.join(sorted(_TYPES))}"
        )
    required = raw.get("required", True)
    if not isinstance(required, bool):
        raise GenerationError(f"{label}.required must be a boolean")
    min_length = raw.get("min_length")
    max_length = raw.get("max_length")
    if min_length is not None or max_length is not None:
        if kind not in ("str", "list[str]", "list[int]"):
            raise GenerationError(
                f"{label} length limits are only valid for str and list types"
            )
        for key, value in (("min_length", min_length), ("max_length", max_length)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise GenerationError(f"{label}.{key} must be a non-negative integer")
        if (
            min_length is not None
            and max_length is not None
            and min_length > max_length
        ):
            raise GenerationError(f"{label}.min_length cannot exceed max_length")
    choices_raw = raw.get("choices")
    choices: tuple[Any, ...] | None = None
    if choices_raw is not None:
        if kind not in ("str", "int"):
            raise GenerationError(f"{label}.choices is only valid for str and int")
        choices_list = check_list(
            choices_raw, label=f"{label}.choices", min_items=1, max_items=_MAX_CHOICES
        )
        seen: set[Any] = set()
        for choice in choices_list:
            if not _matches_type(choice, kind):
                raise GenerationError(f"{label}.choices entries must match {kind}")
            if choice in seen:
                raise GenerationError(f"{label}.choices must be unique")
            seen.add(choice)
        choices = tuple(choices_list)
    has_default = "default" in raw
    default = raw.get("default")
    if has_default:
        if required:
            raise GenerationError(f"{label}.default is not allowed on required fields")
        candidate = _Field(
            name=name,
            kind=kind,
            required=required,
            default=default,
            has_default=True,
            min_length=min_length,
            max_length=max_length,
            choices=choices,
        )
        error = _check_value(default, candidate)
        if error is not None:
            raise GenerationError(f"{label}.default {error}")
    return _Field(
        name=name,
        kind=kind,
        required=required,
        default=default,
        has_default=has_default,
        min_length=min_length,
        max_length=max_length,
        choices=choices,
    )


def _parse_config(config: Mapping[str, Any]) -> tuple[_Field, ...]:
    top = check_mapping(config, label="record config")
    check_keys(top, required=frozenset({"fields"}), label="record config")
    raw_fields = check_list(
        top["fields"], label="record config.fields", min_items=1, max_items=_MAX_FIELDS
    )
    fields: list[_Field] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_fields):
        mapping = check_mapping(raw, label=f"fields[{index}]")
        field = _parse_field(mapping, index)
        if field.name in seen:
            raise GenerationError(f"duplicate field name: {field.name}")
        seen.add(field.name)
        fields.append(field)
    return tuple(fields)


def _schema(fields: tuple[_Field, ...]) -> dict[str, dict[str, Any]]:
    schema: dict[str, dict[str, Any]] = {}
    for item in fields:
        schema[item.name] = {
            "type": item.kind,
            "required": item.required,
            **({"min_length": item.min_length} if item.min_length is not None else {}),
            **({"max_length": item.max_length} if item.max_length is not None else {}),
            **({"choices": list(item.choices)} if item.choices is not None else {}),
        }
    return schema


def _literal(value: Any) -> str:
    if value is None or isinstance(value, (bool, int, float, str)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_literal(item) for item in value) + "]"
    if isinstance(value, Mapping):
        return (
            "{"
            + ", ".join(f"{_literal(str(key))}: {_literal(item)}" for key, item in value.items())
            + "}"
        )
    raise GenerationError(f"unsupported literal value: {value!r}")


def _sample_value(field: _Field) -> Any:
    if field.choices is not None:
        return field.choices[0]
    if field.kind == "str":
        minimum = field.min_length or 0
        upper = field.max_length if field.max_length is not None else 4
        length = max(minimum, min(4, upper))
        return "x" * length
    if field.kind == "int":
        return 7
    if field.kind == "float":
        return 1.5
    if field.kind == "bool":
        return True
    minimum = field.min_length or 0
    upper = field.max_length if field.max_length is not None else 2
    length = max(minimum, min(2, upper))
    if field.kind == "list[str]":
        return ["item"] * length
    return [1] * length


def _wrong_type_value(kind: str) -> Any:
    return {
        "str": 12345,
        "int": "not-an-int",
        "float": "not-a-number",
        "bool": "not-a-bool",
        "list[str]": "not-a-list",
        "list[int]": "not-a-list",
    }[kind]


def _constraint_violation(field: _Field) -> Any | None:
    if field.choices is not None:
        if field.kind == "str":
            return "__invalid_choice__"
        candidate = max(int(item) for item in field.choices) + 1
        return candidate
    if field.min_length is not None and field.min_length > 0:
        length = field.min_length - 1
    elif field.max_length is not None:
        length = field.max_length + 1
    else:
        return None
    if field.kind == "str":
        return "x" * length
    if field.kind == "list[str]":
        return ["item"] * length
    return [1] * length


def _render_source(spec: ArtifactSpec, fields: tuple[_Field, ...]) -> str:
    class_name = snake_to_pascal(spec.name)
    schema = _schema(fields)
    lines = [
        generated_header(spec, purpose="Generated validated record.").rstrip("\n"),
        "",
        "from __future__ import annotations",
        "",
        "from collections.abc import Mapping",
        "from dataclasses import dataclass as _dataclass, field as _dataclass_field",
        "from typing import Any",
        "",
        f"RECORD_FIELDS: dict[str, dict[str, Any]] = {_literal(schema)}",
        "",
        "",
        "class RecordValidationError(ValueError):",
        '    """Raised when a payload does not match the generated record schema."""',
        "",
        "    def __init__(self, errors: Mapping[str, str]) -> None:",
        "        self.errors = dict(errors)",
        '        details = "; ".join(',
        '            f"{key}: {message}" for key, message in sorted(self.errors.items())',
        "        )",
        '        super().__init__(details or "invalid record payload")',
        "",
        "",
        "def _copy_json(value: Any) -> Any:",
        "    if isinstance(value, list):",
        "        return [_copy_json(item) for item in value]",
        "    if isinstance(value, dict):",
        "        return {key: _copy_json(item) for key, item in value.items()}",
        "    return value",
        "",
        "",
        "def _check_value(value: Any, spec: Mapping[str, Any]) -> str | None:",
        '    kind = spec["type"]',
        '    if kind == "str":',
        "        if not isinstance(value, str):",
        '            return "must be a string"',
        '        if "choices" in spec and value not in spec["choices"]:',
        '            allowed = ", ".join(repr(item) for item in spec["choices"])',
        "            return f\"must be one of: {allowed}\"",
        '        if "min_length" in spec and len(value) < spec["min_length"]:',
        '            return f"must have length at least {spec[\'min_length\']}"',
        '        if "max_length" in spec and len(value) > spec["max_length"]:',
        '            return f"must have length at most {spec[\'max_length\']}"',
        "        return None",
        '    if kind == "int":',
        "        if isinstance(value, bool) or not isinstance(value, int):",
        '            return "must be an integer"',
        '        if "choices" in spec and value not in spec["choices"]:',
        '            allowed = ", ".join(repr(item) for item in spec["choices"])',
        "            return f\"must be one of: {allowed}\"",
        "        return None",
        '    if kind == "float":',
        "        if isinstance(value, bool) or not isinstance(value, (int, float)):",
        '            return "must be a number"',
        "        return None",
        '    if kind == "bool":',
        '        return None if isinstance(value, bool) else "must be a boolean"',
        '    if kind in ("list[str]", "list[int]"):',
        "        if not isinstance(value, list):",
        '            return "must be a list"',
        '        if kind == "list[str]":',
        "            if any(not isinstance(item, str) for item in value):",
        '                return "must contain only strings"',
        "        elif any(isinstance(item, bool) or not isinstance(item, int) for item in value):",
        '            return "must contain only integers"',
        '        if "min_length" in spec and len(value) < spec["min_length"]:',
        '            return f"must have length at least {spec[\'min_length\']}"',
        '        if "max_length" in spec and len(value) > spec["max_length"]:',
        '            return f"must have length at most {spec[\'max_length\']}"',
        "        return None",
        '    return "unsupported field type"',
        "",
        "",
        "def _collect(data: Any) -> tuple[dict[str, Any], dict[str, str]]:",
        "    if not isinstance(data, Mapping):",
        '        return {}, {"_": "expected a mapping"}',
        "    errors: dict[str, str] = {}",
        "    values: dict[str, Any] = {}",
        "    for key in data:",
        "        if key not in RECORD_FIELDS:",
        '            errors[str(key)] = "unknown field"',
        "    for field_name, spec in RECORD_FIELDS.items():",
        "        if field_name in data:",
        "            value = data[field_name]",
        "            error = _check_value(value, spec)",
        "            if error is not None:",
        "                errors[field_name] = error",
        "            else:",
        '                if spec["type"] == "float":',
        "                    value = float(value)",
        "                values[field_name] = _copy_json(value)",
        '        elif spec["required"]:',
        '            errors[field_name] = "is required"',
        "    return values, errors",
        "",
        "",
        "def validate_payload(data: Mapping[str, Any]) -> dict[str, str]:",
        '    """Return field errors for a payload; empty when it is valid."""',
        "    _, errors = _collect(data)",
        "    return errors",
        "",
        "",
        "@_dataclass(frozen=True, kw_only=True)",
        f"class {class_name}:",
        '    """Immutable record generated from its validating schema."""',
        "",
    ]
    for item in fields:
        annotation = item.kind if item.required else f"{item.kind} | None"
        if item.required:
            lines.append(f"    {item.name}: {annotation}")
        elif item.has_default:
            if item.kind.startswith("list["):
                default_expr = (
                    f"_dataclass_field(default_factory=lambda: _copy_json({_literal(item.default)}))"
                )
            else:
                default_expr = _literal(item.default)
            lines.append(f"    {item.name}: {annotation} = {default_expr}")
        else:
            lines.append(f"    {item.name}: {annotation} = None")
    lines.extend(
        [
            "",
            "    @classmethod",
            f'    def from_dict(cls, data: Mapping[str, Any]) -> "{class_name}":',
            '        """Validate a mapping and build an immutable record."""',
            "        values, errors = _collect(data)",
            "        if errors:",
            "            raise RecordValidationError(errors)",
            "        return cls(**values)",
            "",
            "    def to_dict(self) -> dict[str, Any]:",
            '        """Return a detached JSON-compatible dictionary."""',
            "        return {",
        ]
    )
    for item in fields:
        lines.append(f'            "{item.name}": _copy_json(self.{item.name}),')
    lines.extend(["        }", ""])
    return "\n".join(lines)


def _render_tests(spec: ArtifactSpec, fields: tuple[_Field, ...]) -> str:
    class_name = snake_to_pascal(spec.name)
    sample = {item.name: _sample_value(item) for item in fields}
    required_fields = [item.name for item in fields if item.required]
    optional_fields = [item for item in fields if not item.required]
    first_field = fields[0]
    wrong_payload = dict(sample)
    wrong_payload[first_field.name] = _wrong_type_value(first_field.kind)
    constrained = next(
        (
            (item, value)
            for item in fields
            if (value := _constraint_violation(item)) is not None
        ),
        None,
    )
    lines = [
        generated_header(spec, purpose=f"Tests for {class_name}.").rstrip("\n"),
        "",
        "import unittest",
        "",
        f"from {spec.name} import (",
        f"    {class_name},",
        "    RecordValidationError,",
        "    validate_payload,",
        ")",
        "",
        f"SAMPLE = {_literal(sample)}",
        "",
        "",
        f"class Test{class_name}(unittest.TestCase):",
        "    def test_valid_payload_round_trips(self) -> None:",
        "        record = " + class_name + ".from_dict(SAMPLE)",
        "        self.assertEqual(record.to_dict(), SAMPLE)",
        "        self.assertEqual(validate_payload(SAMPLE), {})",
        "",
        "    def test_unknown_field_is_rejected(self) -> None:",
        "        payload = dict(SAMPLE)",
        '        payload["unexpected_extra"] = 1',
        "        with self.assertRaises(RecordValidationError) as ctx:",
        "            " + class_name + ".from_dict(payload)",
        '        self.assertIn("unexpected_extra", ctx.exception.errors)',
        "",
        "    def test_wrong_type_is_rejected(self) -> None:",
        f"        payload = {_literal(wrong_payload)}",
        "        with self.assertRaises(RecordValidationError) as ctx:",
        "            " + class_name + ".from_dict(payload)",
        f"        self.assertIn({first_field.name!r}, ctx.exception.errors)",
        "",
    ]
    if required_fields:
        missing_field = required_fields[0]
        missing_payload = dict(sample)
        missing_payload.pop(missing_field)
        lines.extend(
            [
                "    def test_missing_required_field_is_rejected(self) -> None:",
                f"        payload = {_literal(missing_payload)}",
                "        with self.assertRaises(RecordValidationError) as ctx:",
                "            " + class_name + ".from_dict(payload)",
                f"        self.assertIn({missing_field!r}, ctx.exception.errors)",
                "",
            ]
        )
        if len(required_fields) > 1:
            missing_payload = dict(sample)
            missing_payload.pop(missing_field)
            lines.extend(
                [
                    "    def test_required_fields_are_checked_independently(self) -> None:",
                    f"        payload = {_literal(missing_payload)}",
                    "        self.assertEqual(validate_payload(payload), {",
                    f'            {missing_field!r}: "is required",',
                    "        })",
                    "",
                ]
            )
    if constrained is not None:
        item, invalid = constrained
        invalid_payload = dict(sample)
        invalid_payload[item.name] = invalid
        lines.extend(
            [
                "    def test_constraint_violation_is_rejected(self) -> None:",
                f"        payload = {_literal(invalid_payload)}",
                "        with self.assertRaises(RecordValidationError) as ctx:",
                "            " + class_name + ".from_dict(payload)",
                f"        self.assertIn({item.name!r}, ctx.exception.errors)",
                "",
            ]
        )
    if optional_fields:
        minimal = {name: sample[name] for name in required_fields}
        resolved: dict[str, Any] = {name: sample[name] for name in required_fields}
        for item in optional_fields:
            resolved[item.name] = item.default if item.has_default else None
        lines.extend(
            [
                "    def test_optional_defaults_are_applied(self) -> None:",
                f"        record = {class_name}.from_dict({_literal(minimal)})",
                f"        self.assertEqual(record.to_dict(), {_literal(resolved)})",
                "",
            ]
        )
    lines.append("")
    lines.append('if __name__ == "__main__":')
    lines.append("    unittest.main()")
    lines.append("")
    return "\n".join(lines)


class RecordFamily:
    """Generate immutable validated records with adapters and tests."""

    name = "record"
    description = "Validated immutable record with mapping/JSON adapters and tests"

    def validate(self, name: str, config: Mapping[str, Any]) -> None:
        if not IDENTIFIER_RE.fullmatch(name) or keyword.iskeyword(name):
            raise GenerationError("artifact name must be a safe module name")
        _parse_config(config)

    def render(self, spec: ArtifactSpec) -> tuple[GeneratedFile, ...]:
        fields = _parse_config(spec.config)
        return (
            GeneratedFile(
                path=f"{spec.name}.py",
                content=_render_source(spec, fields),
                role="source",
            ),
            GeneratedFile(
                path=f"test_{spec.name}.py",
                content=_render_tests(spec, fields),
                role="test",
            ),
        )
