"""Deterministic tests for the spec-driven code-generation factory."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from jarvis.cli import main as cli_main
from jarvis.factory import (
    FAMILIES,
    ArtifactSpec,
    CheckError,
    CheckReport,
    GeneratedFile,
    GenerationError,
    SpecError,
    WriteReport,
    build_artifact,
    check_generated,
    family_names,
    load_spec_file,
    write_artifact,
)


def _spec(family: str, name: str, config: dict[str, Any], version: str = "1.0.0") -> ArtifactSpec:
    return ArtifactSpec(family=family, name=name, version=version, config=config)


RECORD_CONFIG: dict[str, Any] = {
    "fields": [
        {"name": "title", "type": "str", "min_length": 1, "max_length": 40},
        {"name": "count", "type": "int", "required": False, "default": 0},
        {"name": "score", "type": "float", "required": False, "default": 1.5},
        {"name": "active", "type": "bool", "required": False, "default": True},
        {"name": "tags", "type": "list[str]", "required": False, "default": ["a", "b"]},
        {"name": "levels", "type": "list[int]", "required": False, "default": []},
        {
            "name": "status",
            "type": "str",
            "required": False,
            "default": "new",
            "choices": ["new", "done"],
        },
    ]
}

CONNECTOR_CONFIG: dict[str, Any] = {
    "base_path": "/api/v1",
    "actions": [
        {
            "name": "get_item",
            "method": "GET",
            "path": "/items/{item_id}",
            "query": ["verbose"],
        },
        {
            "name": "create_item",
            "method": "POST",
            "path": "/items",
            "body": ["payload"],
        },
        {"name": "delete_item", "method": "DELETE", "path": "/items/{item_id}"},
    ],
}

MACHINE_CONFIG: dict[str, Any] = {
    "initial": "idle",
    "states": ["idle", "running", "paused", "done"],
    "final": ["done"],
    "transitions": [
        {"event": "start", "source": "idle", "target": "running"},
        {"event": "pause", "source": "running", "target": "paused"},
        {"event": "resume", "source": "paused", "target": "running"},
        {"event": "finish", "source": "running", "target": "done"},
        {"event": "cancel", "source": "paused", "target": "idle"},
    ],
}


def _run_generated_tests(directory: Path, name: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", f"test_{name}", "-v"],
        cwd=directory,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, (
        f"generated tests failed for {name}:\n{result.stdout}\n{result.stderr}"
    )


def _build_and_run(spec: ArtifactSpec, tmp_path: Path) -> tuple[GeneratedFile, ...]:
    files = build_artifact(spec)
    report = write_artifact(files, tmp_path)
    assert set(report.written) == {generated.path for generated in files}
    assert report.unchanged == ()
    _run_generated_tests(tmp_path, spec.name)
    return files


# --- spec loading and validation ---


def test_registry_has_three_built_in_families() -> None:
    assert family_names() == ("connector", "machine", "record")
    assert set(FAMILIES) == {"connector", "machine", "record"}
    for family in FAMILIES.values():
        assert isinstance(family.name, str) and family.description


def test_spec_round_trip_is_deterministic_and_detached() -> None:
    payload = {
        "family": "record",
        "name": "order_item",
        "version": "2.3.4",
        "config": {"fields": [{"name": "sku", "type": "str"}]},
    }
    spec = ArtifactSpec.from_dict(payload)
    assert spec.to_dict() == payload
    copied = spec.to_dict()
    copied["config"]["fields"].append({"name": "extra", "type": "str"})
    assert spec.to_dict() == payload
    assert spec != ArtifactSpec.from_dict(
        {**payload, "config": {"fields": []}}
    )


@pytest.mark.parametrize(
    "payload, error",
    [
        ([], "JSON object"),
        ({"family": "record", "name": "x", "version": "1.0.0"}, "missing"),
        (
            {"family": "record", "name": "x", "version": "1.0.0", "config": {}, "extra": 1},
            "unknown",
        ),
        ({"family": "Bad-Family", "name": "x", "version": "1.0.0", "config": {}}, "family"),
        ({"family": "record", "name": "BadName", "version": "1.0.0", "config": {}}, "name"),
        ({"family": "record", "name": "class", "version": "1.0.0", "config": {}}, "keyword"),
        ({"family": "record", "name": "x", "version": "1.0", "config": {}}, "semantic"),
        ({"family": "record", "name": "x", "version": "1.0.0", "config": []}, "mapping"),
        (
            {"family": "record", "name": "x", "version": "1.0.0", "config": {"bad": float("nan")}},
            "finite",
        ),
    ],
)
def test_spec_rejects_invalid_payload(payload: Any, error: str) -> None:
    with pytest.raises(SpecError, match=error):
        ArtifactSpec.from_dict(payload)


def test_load_spec_file_valid_and_errors(tmp_path: Path) -> None:
    good = tmp_path / "spec.json"
    good.write_text(
        json.dumps(
            {
                "family": "record",
                "name": "note",
                "version": "0.1.0",
                "config": {"fields": [{"name": "body", "type": "str"}]},
            }
        ),
        encoding="utf-8",
    )
    spec = load_spec_file(good)
    assert spec.name == "note" and spec.version == "0.1.0"

    with pytest.raises(SpecError, match="cannot read"):
        load_spec_file(tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{", encoding="utf-8")
    with pytest.raises(SpecError, match="invalid JSON"):
        load_spec_file(bad_json)

    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe")
    with pytest.raises(SpecError, match="UTF-8"):
        load_spec_file(binary)

    huge = tmp_path / "huge.json"
    huge.write_text(" " * (256 * 1024 + 1), encoding="utf-8")
    with pytest.raises(SpecError, match="exceeds"):
        load_spec_file(huge)


# --- generated file / static check primitives ---


@pytest.mark.parametrize(
    "kwargs",
    [
        {"path": "/abs.py", "content": "x = 1", "role": "source"},
        {"path": "../escape.py", "content": "x = 1", "role": "source"},
        {"path": "nested//x.py", "content": "x = 1", "role": "source"},
        {"path": "data.txt", "content": "x = 1", "role": "source"},
        {"path": "ok.py", "content": "x = 1", "role": "unknown"},
        {"path": "ok.py", "content": "   ", "role": "source"},
    ],
)
def test_generated_file_rejects_unsafe_values(kwargs: dict[str, str]) -> None:
    with pytest.raises(SpecError):
        GeneratedFile(**kwargs)


def test_check_generated_reports_every_problem() -> None:
    good_source = GeneratedFile("pkg/app.py", "x = 1\n", "source")
    good_test = GeneratedFile("pkg/test_app.py", "import unittest\n", "test")
    assert check_generated([good_source, good_test]) == CheckReport(True, ())
    assert good_source.sha256 != good_test.sha256

    report = check_generated([])
    assert not report.ok and "no files" in report.errors[0]

    broken = GeneratedFile("bad.py", "def broken(:\n", "source")
    report = check_generated([broken, broken, good_source])
    assert not report.ok
    assert any("duplicate" in item for item in report.errors)
    assert any("invalid Python" in item for item in report.errors)
    assert any("test file" in item for item in report.errors)

    only_tests = [good_test, GeneratedFile("test_two.py", "x = 1\n", "test")]
    report = check_generated(only_tests)
    assert not report.ok and any("source file" in item for item in report.errors)


# --- built-in families: build, write, and execute generated tests ---


def test_record_family_generates_passing_tests(tmp_path: Path) -> None:
    spec = _spec("record", "order_item", RECORD_CONFIG)
    files = _build_and_run(spec, tmp_path)
    assert [generated.path for generated in files] == [
        "order_item.py",
        "test_order_item.py",
    ]
    source = (tmp_path / "order_item.py").read_text(encoding="utf-8")
    assert "Generated by jarvis.factory family=record name=order_item version=1.0.0." in source
    assert "class OrderItem" in source and "RecordValidationError" in source

    rebuilt = build_artifact(spec)
    assert [(item.path, item.sha256) for item in rebuilt] == [
        (item.path, item.sha256) for item in files
    ]


def test_record_family_validates_configuration() -> None:
    bad_configs: list[tuple[dict[str, Any], str]] = [
        ({}, "missing"),
        ({"fields": []}, "must contain 1..64"),
        ({"fields": [{"name": "Bad", "type": "str"}]}, "snake_case"),
        ({"fields": [{"name": "from_dict", "type": "str"}]}, "reserved"),
        ({"fields": [{"name": "x", "type": "bytes"}]}, "must be one of"),
        (
            {"fields": [{"name": "x", "type": "str"}, {"name": "x", "type": "int"}]},
            "duplicate",
        ),
        ({"fields": [{"name": "x", "type": "str", "unknown": 1}]}, "unknown"),
        ({"fields": [{"name": "x", "type": "str", "min_length": 2, "max_length": 1}]}, "min_length"),
        ({"fields": [{"name": "x", "type": "int", "choices": ["a"]}]}, "choices"),
    ]
    for config, message in bad_configs:
        with pytest.raises(GenerationError, match=message):
            build_artifact(_spec("record", "bad_record", config))


def test_connector_family_generates_passing_tests(tmp_path: Path) -> None:
    spec = _spec("connector", "catalog_client", CONNECTOR_CONFIG)
    files = _build_and_run(spec, tmp_path)
    assert [generated.path for generated in files] == [
        "catalog_client.py",
        "test_catalog_client.py",
    ]
    source = (tmp_path / "catalog_client.py").read_text(encoding="utf-8")
    assert "class CatalogClientConnector" in source
    assert "BASE_PATH = '/api/v1'" in source
    assert "ACTIONS" in source and "ConnectorError" in source


def test_connector_family_validates_configuration() -> None:
    bad_configs: list[tuple[dict[str, Any], str]] = [
        ({}, "missing"),
        ({"actions": []}, "must contain 1..32"),
        ({"actions": [{"name": "a", "method": "GET", "path": "no-slash"}]}, "starting with '/'"),
        ({"actions": [{"name": "a", "method": "FETCH", "path": "/x"}]}, "method must be one of"),
        ({"actions": [{"name": "a", "method": "GET", "path": "/x", "body": ["b"]}]}, "not valid"),
        (
            {
                "actions": [
                    {"name": "a", "method": "GET", "path": "/x/{id}", "query": ["Bad"]}
                ]
            },
            "snake_case",
        ),
        ({"actions": [{"name": "a", "method": "GET", "path": "/x/{self}"}]}, "reserved"),
        (
            {
                "actions": [
                    {"name": "a", "method": "GET", "path": "/x/{id}", "query": ["id"]}
                ]
            },
            "duplicate",
        ),
        (
            {
                "actions": [
                    {"name": "a", "method": "GET", "path": "/a"},
                    {"name": "a", "method": "POST", "path": "/b"},
                ]
            },
            "duplicate action",
        ),
        ({"base_path": "no-slash", "actions": [{"name": "a", "method": "GET", "path": "/a"}]}, "base_path"),
    ]
    for config, message in bad_configs:
        with pytest.raises(GenerationError, match=message):
            build_artifact(_spec("connector", "bad_connector", config))


def test_machine_family_generates_passing_tests(tmp_path: Path) -> None:
    spec = _spec("machine", "task_flow", MACHINE_CONFIG)
    files = _build_and_run(spec, tmp_path)
    assert [generated.path for generated in files] == [
        "task_flow.py",
        "test_task_flow.py",
    ]
    source = (tmp_path / "task_flow.py").read_text(encoding="utf-8")
    assert "class TaskFlowMachine" in source
    assert "INITIAL_STATE = 'idle'" in source
    assert "FINAL_STATES" in source and "StateMachineError" in source
    test_source = (tmp_path / "test_task_flow.py").read_text(encoding="utf-8")
    assert "test_transition_start_from_idle" in test_source


def test_machine_family_validates_configuration() -> None:
    base: dict[str, Any] = {
        "initial": "idle",
        "states": ["idle", "done"],
        "transitions": [{"event": "go", "source": "idle", "target": "done"}],
    }
    bad_configs: list[tuple[dict[str, Any], str]] = [
        ({}, "missing"),
        ({**base, "states": ["idle", "idle"], "transitions": [{"event": "go", "source": "idle", "target": "idle"}]}, "duplicate state"),
        ({**base, "initial": "missing"}, "initial must be a declared state"),
        ({**base, "states": ["idle", "orphan", "done"]}, "unreachable state"),
        ({**base, "transitions": [{"event": "go", "source": "idle", "target": "ghost"}]}, "not a declared state"),
        (
            {
                **base,
                "transitions": [
                    {"event": "go", "source": "idle", "target": "done"},
                    {"event": "go", "source": "idle", "target": "idle"},
                ],
            },
            "duplicate transition",
        ),
        ({**base, "final": ["ghost"]}, "not a declared state"),
        ({**base, "final": ["done", "done"]}, "duplicate final"),
    ]
    for config, message in bad_configs:
        with pytest.raises(GenerationError, match=message):
            build_artifact(_spec("machine", "bad_machine", config))


def test_unknown_family_is_rejected() -> None:
    with pytest.raises(SpecError, match="unknown family"):
        build_artifact(_spec("mystery", "thing", {}))


def test_check_failure_blocks_build_and_write() -> None:
    class BrokenFamily:
        name = "broken"
        description = "returns invalid Python"

        def validate(self, name: str, config: dict[str, Any]) -> None:
            return None

        def render(self, spec: ArtifactSpec) -> tuple[GeneratedFile, ...]:
            return (
                GeneratedFile("broken.py", "def oops(:\n", "source"),
                GeneratedFile("test_broken.py", "x = 1\n", "test"),
            )

    with pytest.raises(CheckError, match="invalid Python"):
        build_artifact(
            _spec("broken", "broken", {}),
            families={"broken": BrokenFamily()},
        )


# --- safe writer behavior ---


def test_writer_is_idempotent_and_requires_force_for_changes(tmp_path: Path) -> None:
    spec = _spec("record", "note", {"fields": [{"name": "body", "type": "str"}]})
    files = build_artifact(spec)
    first = write_artifact(files, tmp_path)
    assert isinstance(first, WriteReport)
    assert len(first.written) == 2 and first.unchanged == ()

    second = write_artifact(files, tmp_path)
    assert second == WriteReport(written=(), unchanged=("note.py", "test_note.py"))

    changed_spec = _spec(
        "record",
        "note",
        {"fields": [{"name": "body", "type": "str"}, {"name": "extra", "type": "int"}]},
    )
    changed = build_artifact(changed_spec)
    with pytest.raises(GenerationError, match="without force"):
        write_artifact(changed, tmp_path)

    forced = write_artifact(changed, tmp_path, force=True)
    assert set(forced.written) == {"note.py", "test_note.py"}
    _run_generated_tests(tmp_path, "note")


def test_writer_refuses_symlinks_and_bad_roots(tmp_path: Path) -> None:
    files = (
        GeneratedFile("pkg/app.py", "x = 1\n", "source"),
        GeneratedFile("pkg/test_app.py", "x = 2\n", "test"),
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    (root / "pkg").symlink_to(outside, target_is_directory=True)
    with pytest.raises(GenerationError, match="symlink"):
        write_artifact(files, root)
    assert list(outside.iterdir()) == []

    root2 = tmp_path / "root2"
    root2.mkdir()
    target = outside / "target.py"
    target.write_text("original\n", encoding="utf-8")
    (root2 / "pkg").mkdir()
    (root2 / "pkg" / "app.py").symlink_to(target)
    with pytest.raises(GenerationError, match="symlink"):
        write_artifact(files, root2)
    assert target.read_text(encoding="utf-8") == "original\n"

    not_dir = tmp_path / "file.txt"
    not_dir.write_text("x", encoding="utf-8")
    with pytest.raises(GenerationError, match="not a directory"):
        write_artifact(files, not_dir)

    with pytest.raises(GenerationError, match="no generated files"):
        write_artifact((), tmp_path)


def test_writer_refuses_target_directory_collision(tmp_path: Path) -> None:
    files = (
        GeneratedFile("pkg/app.py", "x = 1\n", "source"),
        GeneratedFile("pkg/test_app.py", "x = 2\n", "test"),
    )
    (tmp_path / "pkg" / "app.py").mkdir(parents=True)
    with pytest.raises(GenerationError, match="not a regular file"):
        write_artifact(files, tmp_path)


# --- CLI ---


def test_cli_factory_build_json_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "family": "machine",
                "name": "toggle",
                "version": "1.0.0",
                "config": {
                    "initial": "off",
                    "states": ["off", "on"],
                    "transitions": [
                        {"event": "flip", "source": "off", "target": "on"},
                        {"event": "flip", "source": "on", "target": "off"},
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = cli_main(
        ["factory", "build", "--spec", str(spec_path), "--out", str(out), "--json"]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["family"] == "machine" and payload["name"] == "toggle"
    assert payload["written"] == ["toggle.py", "test_toggle.py"]
    assert payload["unchanged"] == []
    assert all(len(item["sha256"]) == 64 for item in payload["files"])
    _run_generated_tests(out, "toggle")

    code = cli_main(
        ["factory", "build", "--spec", str(spec_path), "--out", str(out), "--json"]
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["unchanged"] == [
        "toggle.py",
        "test_toggle.py",
    ]

    code = cli_main(
        [
            "factory",
            "build",
            "--spec",
            str(tmp_path / "missing.json"),
            "--out",
            str(out),
            "--json",
        ]
    )
    assert code == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    code = cli_main(["factory"])
    assert code == 2
    assert "usage: jarvis factory build" in capsys.readouterr().err


def test_cli_factory_build_human_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "family": "record",
                "name": "item",
                "version": "0.2.0",
                "config": {"fields": [{"name": "name", "type": "str"}]},
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    assert cli_main(["factory", "build", "--spec", str(spec_path), "--out", str(out)]) == 0
    stdout = capsys.readouterr().out
    assert "built record artifact item 0.2.0" in stdout
    assert "item.py (source, written)" in stdout
    assert "test_item.py (test, written)" in stdout
