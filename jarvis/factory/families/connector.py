"""Connector family: validated action adapters over an injected transport."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..artifacts import GeneratedFile
from ..errors import GenerationError
from ..spec import ArtifactSpec
from .common import (
    check_identifier,
    check_keys,
    check_list,
    check_mapping,
    generated_header,
    snake_to_pascal,
)

_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_ACTION_KEYS = frozenset({"name", "method", "path"})
_ACTION_OPTIONAL = frozenset({"query", "body"})
_TOP_REQUIRED = frozenset({"actions"})
_TOP_OPTIONAL = frozenset({"base_path"})
_MAX_ACTIONS = 32
_MAX_PARAMS = 24
_MAX_PATH_LENGTH = 200
_BASE_PATH_RE = re.compile(r"^(/[a-z0-9][a-z0-9_-]*)*$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_PLACEHOLDER_RE = re.compile(r"^\{([a-z][a-z0-9]*(?:_[a-z0-9]+)*)\}$")
_RESERVED_PARAMS = frozenset({"self", "action_name"})


@dataclass(frozen=True)
class _Action:
    name: str
    method: str
    path: str
    path_params: tuple[str, ...]
    query: tuple[str, ...]
    body: tuple[str, ...]


def _literal(value: Any) -> str:
    if value is None or isinstance(value, (bool, int, float, str)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_literal(item) for item in value) + "]"
    if isinstance(value, Mapping):
        return (
            "{"
            + ", ".join(f"{_literal(str(key))}: {_literal(item)}" for key, item in value.items())
            + "}"
        )
    raise GenerationError(f"unsupported literal value: {value!r}")


def _parse_path(raw: Any, *, label: str) -> tuple[str, tuple[str, ...]]:
    if not isinstance(raw, str) or not raw.startswith("/") or len(raw) > _MAX_PATH_LENGTH:
        raise GenerationError(f"{label} must be a string path starting with '/'")
    if raw == "/":
        return raw, ()
    params: list[str] = []
    for segment in raw[1:].split("/"):
        if segment in {"", ".", ".."}:
            raise GenerationError(f"{label} has an empty or unsafe segment")
        placeholder = _PLACEHOLDER_RE.fullmatch(segment)
        if placeholder is not None:
            param = placeholder.group(1)
            if param in _RESERVED_PARAMS:
                raise GenerationError(f"{label} uses reserved parameter name: {param}")
            if param in params:
                raise GenerationError(f"{label} repeats path parameter: {param}")
            params.append(param)
        elif not _SEGMENT_RE.fullmatch(segment):
            raise GenerationError(f"{label} contains an unsupported path segment: {segment}")
    return raw, tuple(params)


def _parse_param_list(
    raw: Any,
    *,
    label: str,
    seen: set[str],
) -> tuple[str, ...]:
    items = check_list(raw, label=label, min_items=0, max_items=_MAX_PARAMS)
    params: list[str] = []
    for index, item in enumerate(items):
        name = check_identifier(item, label=f"{label}[{index}]")
        if name in _RESERVED_PARAMS:
            raise GenerationError(f"{label} uses reserved parameter name: {name}")
        if name in seen:
            raise GenerationError(f"{label} contains duplicate parameter: {name}")
        seen.add(name)
        params.append(name)
    return tuple(params)


def _parse_action(raw: Any, index: int, names: set[str]) -> _Action:
    label = f"actions[{index}]"
    mapping = check_mapping(raw, label=label)
    check_keys(
        mapping,
        required=_ACTION_KEYS,
        optional=_ACTION_OPTIONAL,
        label=label,
    )
    name = check_identifier(mapping["name"], label=f"{label}.name")
    if name in names:
        raise GenerationError(f"duplicate action name: {name}")
    names.add(name)
    method = mapping["method"]
    if not isinstance(method, str) or method not in _METHODS:
        raise GenerationError(
            f"{label}.method must be one of: {', '.join(sorted(_METHODS))}"
        )
    path, path_params = _parse_path(mapping["path"], label=f"{label}.path")
    seen = set(path_params)
    query: tuple[str, ...] = ()
    if "query" in mapping:
        query = _parse_param_list(
            mapping["query"], label=f"{label}.query", seen=seen
        )
    body: tuple[str, ...] = ()
    if "body" in mapping:
        if method not in _BODY_METHODS:
            raise GenerationError(f"{label}.body is not valid for {method}")
        body = _parse_param_list(
            mapping["body"], label=f"{label}.body", seen=seen
        )
    if len(path_params) + len(query) + len(body) > _MAX_PARAMS:
        raise GenerationError(f"{label} has too many parameters")
    return _Action(
        name=name,
        method=method,
        path=path,
        path_params=path_params,
        query=query,
        body=body,
    )


def _parse_config(config: Mapping[str, Any]) -> tuple[str, tuple[_Action, ...]]:
    top = check_mapping(config, label="connector config")
    check_keys(
        top,
        required=_TOP_REQUIRED,
        optional=_TOP_OPTIONAL,
        label="connector config",
    )
    base_path = top.get("base_path", "")
    if (
        not isinstance(base_path, str)
        or len(base_path) > _MAX_PATH_LENGTH
        or not _BASE_PATH_RE.fullmatch(base_path)
    ):
        raise GenerationError("connector config.base_path must be a clean path prefix")
    raw_actions = check_list(
        top["actions"],
        label="connector config.actions",
        min_items=1,
        max_items=_MAX_ACTIONS,
    )
    actions: list[_Action] = []
    names: set[str] = set()
    for index, raw in enumerate(raw_actions):
        actions.append(_parse_action(raw, index, names))
    return base_path, tuple(actions)


def _action_spec(action: _Action) -> dict[str, Any]:
    return {
        "method": action.method,
        "path": action.path,
        "path_params": list(action.path_params),
        "query": list(action.query),
        "body": list(action.body),
    }


def _render_source(
    spec: ArtifactSpec, base_path: str, actions: tuple[_Action, ...]
) -> str:
    class_name = f"{snake_to_pascal(spec.name)}Connector"
    action_table = {action.name: _action_spec(action) for action in actions}
    lines = [
        generated_header(
            spec, purpose="Generated connector with strict action validation."
        ).rstrip("\n"),
        "",
        "from __future__ import annotations",
        "",
        "from collections.abc import Callable, Mapping",
        "from typing import Any",
        "from urllib.parse import quote",
        "",
        f"BASE_PATH = {base_path!r}",
        f"ACTIONS: dict[str, dict[str, Any]] = {_literal(action_table)}",
        "",
        "_Transport = Callable[",
        "    [str, str, Mapping[str, Any] | None, Mapping[str, Any] | None], Any",
        "]",
        "",
        "",
        "class ConnectorError(ValueError):",
        '    """Raised when an action name or its parameters are invalid."""',
        "",
        "    def __init__(self, message: str, *, action: str | None = None) -> None:",
        "        self.action = action",
        '        super().__init__(f"{action}: {message}" if action else message)',
        "",
        "",
        f"class {class_name}:",
        '    """Call configured API actions through an injected transport."""',
        "",
        "    def __init__(self, transport: _Transport) -> None:",
        "        if not callable(transport):",
        '            raise TypeError("transport must be callable")',
        "        self._transport = transport",
        "",
        "    def available_actions(self) -> tuple[str, ...]:",
        '        """Return every configured action name in sorted order."""',
        "        return tuple(sorted(ACTIONS))",
        "",
        "    def request(self, action_name: str, **params: Any) -> Any:",
        '        """Validate parameters and send one action through the transport."""',
        "        spec = ACTIONS.get(action_name)",
        "        if spec is None:",
        "            raise ConnectorError(f\"unknown action: {action_name}\")",
        "        allowed = (",
        '            set(spec["path_params"]) | set(spec["query"]) | set(spec["body"])',
        "        )",
        "        unknown = sorted(key for key in params if key not in allowed)",
        "        if unknown:",
        "            raise ConnectorError(",
        "                f\"unknown parameter(s): {', '.join(unknown)}\",",
        "                action=action_name,",
        "            )",
        "        missing = [name for name in spec[\"path_params\"] if name not in params]",
        "        if missing:",
        "            raise ConnectorError(",
        "                f\"missing parameter(s): {', '.join(missing)}\",",
        "                action=action_name,",
        "            )",
        "        rendered: dict[str, str] = {}",
        '        for name in spec["path_params"]:',
        "            value = params[name]",
        "            if (",
        "                isinstance(value, bool)",
        "                or not isinstance(value, (str, int))",
        "                or str(value) == \"\"",
        "            ):",
        "                raise ConnectorError(",
        "                    f\"path parameter {name} must be a non-empty string or integer\",",
        "                    action=action_name,",
        "                )",
        "            rendered[name] = quote(str(value), safe=\"\")",
        "        path = BASE_PATH + spec[\"path\"].format(**rendered)",
        "        query = {name: params[name] for name in spec[\"query\"] if name in params}",
        "        body = {name: params[name] for name in spec[\"body\"] if name in params}",
        "        return self._transport(",
        "            spec[\"method\"],",
        "            path,",
        "            query or None,",
        "            body or None,",
        "        )",
        "",
    ]
    return "\n".join(lines)


def _render_tests(
    spec: ArtifactSpec, base_path: str, actions: tuple[_Action, ...]
) -> str:
    class_name = f"{snake_to_pascal(spec.name)}Connector"
    first = actions[0]
    sorted_names = sorted(action.name for action in actions)
    lines = [
        generated_header(spec, purpose=f"Tests for {class_name}.").rstrip("\n"),
        "",
        "import unittest",
        "",
        f"from {spec.name} import ACTIONS, BASE_PATH, ConnectorError, {class_name}",
        "",
        "",
        "class _Transport:",
        "    def __init__(self) -> None:",
        "        self.calls: list[tuple[str, str, object, object]] = []",
        "",
        "    def __call__(self, method: str, path: str, query: object, body: object) -> object:",
        "        self.calls.append((method, path, query, body))",
        '        return {"ok": True}',
        "",
        "",
        f"class Test{class_name}(unittest.TestCase):",
        "    def test_available_actions_are_sorted(self) -> None:",
        "        connector = " + class_name + "(_Transport())",
        f"        self.assertEqual(connector.available_actions(), {tuple(sorted_names)!r})",
        "",
    ]

    def sample_params(action: _Action) -> dict[str, Any]:
        params: dict[str, Any] = {}
        for index, name in enumerate(action.path_params):
            params[name] = "value with space" if index == 0 else "value"
        for name in action.query:
            params[name] = f"query-{name}"
        for name in action.body:
            params[name] = {"field": "value"}
        return params

    def expected_path(action: _Action) -> str:
        path = action.path
        for index, name in enumerate(action.path_params):
            value = "value%20with%20space" if index == 0 else "value"
            path = path.replace("{" + name + "}", value)
        return base_path + path

    for action in actions:
        params = sample_params(action)
        query = {name: params[name] for name in action.query} or None
        body = {name: params[name] for name in action.body} or None
        kwargs = ", ".join(f"{key}={value!r}" for key, value in params.items())
        call = (
            f"connector.request({action.name!r}, {kwargs})"
            if kwargs
            else f"connector.request({action.name!r})"
        )
        lines.extend(
            [
                f"    def test_action_{action.name}(self) -> None:",
                "        transport = _Transport()",
                f"        connector = {class_name}(transport)",
                f"        result = {call}",
                '        self.assertEqual(result, {"ok": True})',
                "        self.assertEqual(",
                "            transport.calls,",
                "            [(",
                f"                {action.method!r},",
                f"                {expected_path(action)!r},",
                f"                {query!r},",
                f"                {body!r},",
                "            )],",
                "        )",
                "",
            ]
        )

    lines.extend(
        [
            "    def test_unknown_action_is_rejected(self) -> None:",
            f"        connector = {class_name}(_Transport())",
            "        with self.assertRaises(ConnectorError) as ctx:",
            '            connector.request("missing_action")',
            '        self.assertIn("unknown action", str(ctx.exception))',
            "",
            "    def test_unknown_parameter_is_rejected(self) -> None:",
            f"        connector = {class_name}(_Transport())",
            "        with self.assertRaises(ConnectorError) as ctx:",
            f"            connector.request({first.name!r}, **{{'unexpected-extra': 1}})",
            '        self.assertIn("unknown parameter", str(ctx.exception))',
            "",
        ]
    )
    if first.path_params:
        missing = first.path_params[0]
        lines.extend(
            [
                "    def test_missing_path_parameter_is_rejected(self) -> None:",
                f"        connector = {class_name}(_Transport())",
                "        with self.assertRaises(ConnectorError) as ctx:",
                f"            connector.request({first.name!r})",
                f"        self.assertIn({missing!r}, str(ctx.exception))",
                "",
            ]
        )
    any_path = next((action for action in actions if action.path_params), None)
    if any_path is not None:
        bad = any_path.path_params[0]
        lines.extend(
            [
                "    def test_empty_path_parameter_is_rejected(self) -> None:",
                f"        connector = {class_name}(_Transport())",
                "        with self.assertRaises(ConnectorError) as ctx:",
                f"            connector.request({any_path.name!r}, {bad}='')",
                f"        self.assertIn({bad!r}, str(ctx.exception))",
                "",
            ]
        )
    lines.extend(
        [
            "    def test_non_callable_transport_is_rejected(self) -> None:",
            "        with self.assertRaises(TypeError):",
            f"            {class_name}(None)  # type: ignore[arg-type]",
            "",
            'if __name__ == "__main__":',
            "    unittest.main()",
            "",
        ]
    )
    return "\n".join(lines)


class ConnectorFamily:
    """Generate an injected-transport connector with validation and tests."""

    name = "connector"
    description = "Validated action connector over an injected transport with tests"

    def validate(self, name: str, config: Mapping[str, Any]) -> None:
        check_identifier(name, label="artifact name")
        _parse_config(config)

    def render(self, spec: ArtifactSpec) -> tuple[GeneratedFile, ...]:
        base_path, actions = _parse_config(spec.config)
        return (
            GeneratedFile(
                path=f"{spec.name}.py",
                content=_render_source(spec, base_path, actions),
                role="source",
            ),
            GeneratedFile(
                path=f"test_{spec.name}.py",
                content=_render_tests(spec, base_path, actions),
                role="test",
            ),
        )
