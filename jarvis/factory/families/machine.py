"""State-machine family: deterministic validated finite-state transitions."""

from __future__ import annotations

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

_TOP_REQUIRED = frozenset({"initial", "states", "transitions"})
_TOP_OPTIONAL = frozenset({"final"})
_TRANSITION_KEYS = frozenset({"event", "source", "target"})
_MAX_STATES = 64
_MAX_TRANSITIONS = 128


@dataclass(frozen=True)
class _Transition:
    event: str
    source: str
    target: str


@dataclass(frozen=True)
class _Machine:
    initial: str
    states: tuple[str, ...]
    final: tuple[str, ...]
    transitions: tuple[_Transition, ...]


def _literal(value: Any) -> str:
    if value is None or isinstance(value, (bool, int, float, str)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "(" + ", ".join(_literal(item) for item in value) + ("," if len(value) == 1 else "") + ")" if isinstance(value, tuple) else "[" + ", ".join(_literal(item) for item in value) + "]"
    if isinstance(value, Mapping):
        return (
            "{"
            + ", ".join(f"{_literal(str(key))}: {_literal(item)}" for key, item in value.items())
            + "}"
        )
    raise GenerationError(f"unsupported literal value: {value!r}")


def _tree(transitions: tuple[_Transition, ...]) -> dict[str, dict[str, str]]:
    tree: dict[str, dict[str, str]] = {}
    for item in transitions:
        tree.setdefault(item.event, {})[item.source] = item.target
    return {
        event: dict(sorted(targets.items()))
        for event, targets in sorted(tree.items())
    }


def _paths_from(
    initial: str, transitions: tuple[_Transition, ...]
) -> dict[str, tuple[str, ...]]:
    by_event = _tree(transitions)
    paths: dict[str, tuple[str, ...]] = {initial: ()}
    queue: list[str] = [initial]
    while queue:
        state = queue.pop(0)
        for event, targets in by_event.items():
            target = targets.get(state)
            if target is not None and target not in paths:
                paths[target] = paths[state] + (event,)
                queue.append(target)
    return paths


def _parse_config(config: Mapping[str, Any]) -> _Machine:
    top = check_mapping(config, label="machine config")
    check_keys(
        top,
        required=_TOP_REQUIRED,
        optional=_TOP_OPTIONAL,
        label="machine config",
    )
    raw_states = check_list(
        top["states"],
        label="machine config.states",
        min_items=1,
        max_items=_MAX_STATES,
    )
    states: list[str] = []
    seen_states: set[str] = set()
    for index, raw in enumerate(raw_states):
        state = check_identifier(raw, label=f"states[{index}]")
        if state in seen_states:
            raise GenerationError(f"duplicate state: {state}")
        seen_states.add(state)
        states.append(state)
    initial = check_identifier(top["initial"], label="machine config.initial")
    if initial not in seen_states:
        raise GenerationError("machine config.initial must be a declared state")
    raw_transitions = check_list(
        top["transitions"],
        label="machine config.transitions",
        min_items=1,
        max_items=_MAX_TRANSITIONS,
    )
    transitions: list[_Transition] = []
    pairs: set[tuple[str, str]] = set()
    for index, raw in enumerate(raw_transitions):
        label = f"transitions[{index}]"
        mapping = check_mapping(raw, label=label)
        check_keys(mapping, required=_TRANSITION_KEYS, label=label)
        event = check_identifier(mapping["event"], label=f"{label}.event")
        source = check_identifier(mapping["source"], label=f"{label}.source")
        target = check_identifier(mapping["target"], label=f"{label}.target")
        if source not in seen_states:
            raise GenerationError(f"{label}.source is not a declared state: {source}")
        if target not in seen_states:
            raise GenerationError(f"{label}.target is not a declared state: {target}")
        pair = (event, source)
        if pair in pairs:
            raise GenerationError(
                f"duplicate transition for event {event} from state {source}"
            )
        pairs.add(pair)
        transitions.append(_Transition(event=event, source=source, target=target))
    paths = _paths_from(initial, tuple(transitions))
    unreachable = [state for state in states if state not in paths]
    if unreachable:
        raise GenerationError(
            f"unreachable state(s) from initial: {', '.join(unreachable)}"
        )
    final: tuple[str, ...] = ()
    if "final" in top:
        raw_final = check_list(
            top["final"],
            label="machine config.final",
            min_items=0,
            max_items=_MAX_STATES,
        )
        final_list: list[str] = []
        seen_final: set[str] = set()
        for index, raw in enumerate(raw_final):
            state = check_identifier(raw, label=f"final[{index}]")
            if state not in seen_states:
                raise GenerationError(f"final[{index}] is not a declared state: {state}")
            if state in seen_final:
                raise GenerationError(f"duplicate final state: {state}")
            seen_final.add(state)
            final_list.append(state)
        final = tuple(final_list)
    return _Machine(
        initial=initial,
        states=tuple(states),
        final=final,
        transitions=tuple(transitions),
    )


def _advance_lines(machine_var: str, path: tuple[str, ...]) -> list[str]:
    if not path:
        return []
    return [
        f"        for event in {list(path)!r}:",
        f"            {machine_var}.send(event)",
    ]


def _render_source(spec: ArtifactSpec, machine: _Machine) -> str:
    class_name = f"{snake_to_pascal(spec.name)}Machine"
    tree = _tree(machine.transitions)
    lines = [
        generated_header(
            spec, purpose="Generated deterministic finite-state machine."
        ).rstrip("\n"),
        "",
        "from __future__ import annotations",
        "",
        f"STATES: tuple[str, ...] = {_literal(machine.states)}",
        f"INITIAL_STATE = {machine.initial!r}",
        f"FINAL_STATES: frozenset[str] = frozenset({_literal(list(machine.final))})",
        f"TRANSITIONS: dict[str, dict[str, str]] = {_literal(tree)}",
        "",
        "",
        "class StateMachineError(ValueError):",
        '    """Raised when an event cannot be applied in the current state."""',
        "",
        "",
        f"class {class_name}:",
        '    """Mutable state machine whose transitions are declared up front."""',
        "",
        "    def __init__(self) -> None:",
        "        self._state = INITIAL_STATE",
        "        self._history: list[str] = []",
        "",
        "    @property",
        "    def state(self) -> str:",
        "        return self._state",
        "",
        "    @property",
        "    def history(self) -> tuple[str, ...]:",
        "        return tuple(self._history)",
        "",
        "    @property",
        "    def is_final(self) -> bool:",
        "        return self._state in FINAL_STATES",
        "",
        "    def available_events(self) -> tuple[str, ...]:",
        '        """Return events accepted from the current state."""',
        "        return tuple(",
        "            sorted(",
        "                event",
        "                for event, targets in TRANSITIONS.items()",
        "                if self._state in targets",
        "            )",
        "        )",
        "",
        "    def can(self, event: str) -> bool:",
        '        """Return whether an event is valid from the current state."""',
        "        targets = TRANSITIONS.get(event)",
        "        return targets is not None and self._state in targets",
        "",
        "    def send(self, event: str) -> str:",
        '        """Apply an event and return the resulting state."""',
        "        targets = TRANSITIONS.get(event)",
        "        if targets is None or self._state not in targets:",
        "            raise StateMachineError(",
        "                f\"event {event!r} is not valid from state {self._state!r}\"",
        "            )",
        "        self._state = targets[self._state]",
        "        self._history.append(event)",
        "        return self._state",
        "",
        "    def reset(self) -> None:",
        '        """Return to the initial state and clear transition history."""',
        "        self._state = INITIAL_STATE",
        "        self._history.clear()",
        "",
    ]
    return "\n".join(lines)


def _render_tests(spec: ArtifactSpec, machine: _Machine) -> str:
    class_name = f"{snake_to_pascal(spec.name)}Machine"
    tree = _tree(machine.transitions)
    paths = _paths_from(machine.initial, machine.transitions)
    sorted_transitions = sorted(
        machine.transitions, key=lambda item: (item.event, item.source)
    )
    lines = [
        generated_header(spec, purpose=f"Tests for {class_name}.").rstrip("\n"),
        "",
        "import unittest",
        "",
        "from "
        + spec.name
        + " import (",
        "    FINAL_STATES,",
        "    INITIAL_STATE,",
        "    STATES,",
        "    StateMachineError,",
        f"    {class_name},",
        ")",
        "",
        "",
        f"class Test{class_name}(unittest.TestCase):",
        "    def test_initial_state(self) -> None:",
        f"        machine = {class_name}()",
        "        self.assertEqual(machine.state, INITIAL_STATE)",
        "        self.assertEqual(machine.history, ())",
        "        self.assertEqual(machine.is_final, INITIAL_STATE in FINAL_STATES)",
        "        self.assertIn(INITIAL_STATE, STATES)",
        "",
        "    def test_available_events_from_each_state(self) -> None:",
        f"        machine = {class_name}()",
        "        cases = " + repr(
            [
                (
                    state,
                    list(paths[state]),
                    sorted(
                        event for event, targets in tree.items() if state in targets
                    ),
                )
                for state in machine.states
            ]
        ),
        "        for state, events_to_reach, expected in cases:",
        "            with self.subTest(state=state):",
        "                machine.reset()",
        "                for event in events_to_reach:",
        "                    machine.send(event)",
        "                self.assertEqual(machine.state, state)",
        "                self.assertEqual(list(machine.available_events()), expected)",
        "                for event in expected:",
        "                    self.assertTrue(machine.can(event))",
        "                self.assertFalse(machine.can('__unknown_event__'))",
        "",
        "    def test_unknown_event_is_rejected(self) -> None:",
        f"        machine = {class_name}()",
        "        with self.assertRaises(StateMachineError) as ctx:",
        "            machine.send('__unknown_event__')",
        "        self.assertIn('__unknown_event__', str(ctx.exception))",
        "",
    ]
    for item in sorted_transitions:
        path = paths[item.source]
        lines.extend(
            [
                f"    def test_transition_{item.event}_from_{item.source}(self) -> None:",
                f"        machine = {class_name}()",
                *_advance_lines("machine", path),
                f"        self.assertTrue(machine.can({item.event!r}))",
                f"        next_state = machine.send({item.event!r})",
                f"        self.assertEqual(next_state, {item.target!r})",
                f"        self.assertEqual(machine.state, {item.target!r})",
                f"        self.assertEqual(machine.history, {_literal(path + (item.event,))})",
                "",
            ]
        )
    invalid_pair = None
    for state in machine.states:
        for event in sorted(tree):
            if state not in tree[event]:
                invalid_pair = (state, event)
                break
        if invalid_pair is not None:
            break
    if invalid_pair is not None:
        state, event = invalid_pair
        lines.extend(
            [
                "    def test_invalid_transition_is_rejected(self) -> None:",
                f"        machine = {class_name}()",
                *_advance_lines("machine", paths[state]),
                f"        self.assertFalse(machine.can({event!r}))",
                "        with self.assertRaises(StateMachineError):",
                f"            machine.send({event!r})",
                "",
            ]
        )
    first = sorted_transitions[0]
    first_path = paths[first.source] + (first.event,)
    lines.extend(
        [
            "    def test_reset_restores_initial_state(self) -> None:",
            f"        machine = {class_name}()",
            *_advance_lines("machine", first_path),
            "        self.assertTrue(machine.history)",
            "        machine.reset()",
            "        self.assertEqual(machine.state, INITIAL_STATE)",
            "        self.assertEqual(machine.history, ())",
            "",
        ]
    )
    if machine.final:
        finals = [(state, list(paths[state])) for state in machine.final]
        lines.extend(
            [
                "    def test_declared_final_states_are_reachable(self) -> None:",
                f"        cases = {finals!r}",
                "        for state, events_to_reach in cases:",
                "            with self.subTest(state=state):",
                f"                machine = {class_name}()",
                "                for event in events_to_reach:",
                "                    machine.send(event)",
                "                self.assertEqual(machine.state, state)",
                "                self.assertTrue(machine.is_final)",
                "",
            ]
        )
    lines.extend(
        [
            "    def test_transition_targets_are_declared_states(self) -> None:",
            "        from " + spec.name + " import TRANSITIONS",
            "",
            "        for event, targets in TRANSITIONS.items():",
            "            for source, target in targets.items():",
            "                with self.subTest(event=event, source=source):",
            "                    self.assertIn(source, STATES)",
            "                    self.assertIn(target, STATES)",
            "",
            'if __name__ == "__main__":',
            "    unittest.main()",
            "",
        ]
    )
    return "\n".join(lines)


class MachineFamily:
    """Generate a validated finite-state machine with exhaustive transitions."""

    name = "machine"
    description = "Deterministic finite-state machine with validated transitions and tests"

    def validate(self, name: str, config: Mapping[str, Any]) -> None:
        check_identifier(name, label="artifact name")
        _parse_config(config)

    def render(self, spec: ArtifactSpec) -> tuple[GeneratedFile, ...]:
        machine = _parse_config(spec.config)
        return (
            GeneratedFile(
                path=f"{spec.name}.py",
                content=_render_source(spec, machine),
                role="source",
            ),
            GeneratedFile(
                path=f"test_{spec.name}.py",
                content=_render_tests(spec, machine),
                role="test",
            ),
        )
