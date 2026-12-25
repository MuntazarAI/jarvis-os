"""Deterministic offline tests for issue #176 model-proposed tool use."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from jarvis.agents.agents import AgentRegistry, Planner
from jarvis.agents.blackboard import Blackboard
from jarvis.agents.orchestrator import (
    Budgets,
    Orchestrator,
    OrchestratorContext,
)
from jarvis.agents.tool_using_reasoning import (
    ModelToolProposal,
    ModelToolProposalError,
    classify_model_tool_response,
    parse_model_tool_proposal,
    run_model_tool_loop,
)
from jarvis.core.config import JarvisConfig
from jarvis.policy.policy import PolicyEngine
from jarvis.tools.tools import default_registry


def _reply(text: str) -> dict[str, Any]:
    return {"ok": True, "text": text}


def _json_proposal(tool: str, **args: Any) -> str:
    return json.dumps({"tool": tool, "args": args})


class ScriptedComplete:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self.replies:
            raise AssertionError("unexpected model call")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeRouter:
    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def complete(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if not self.replies:
            raise AssertionError("unexpected model call")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _config(
    tmp_path: Path, *, approval_threshold: float = 0.5
) -> JarvisConfig:
    cfg = JarvisConfig()
    cfg.paths.home = tmp_path
    cfg.policy.local_only = True
    cfg.policy.require_approval_above_risk = approval_threshold
    cfg.models.cloud_enabled = False
    cfg.models.ollama_enabled = False
    return cfg


def _orchestrator(
    tmp_path: Path,
    *,
    router: Any = None,
    grants: tuple[tuple[str, str], ...] = (),
    approval_threshold: float = 0.5,
) -> tuple[Orchestrator, PolicyEngine]:
    policy = PolicyEngine(_config(tmp_path, approval_threshold=approval_threshold))
    for actor, permission in grants:
        policy.grant(actor, permission)
    ctx = OrchestratorContext(
        registry=AgentRegistry(),
        planner=Planner(),
        policy=policy,
        tools=default_registry(),
        model_router=router,
    )
    return Orchestrator(ctx), policy


def _spy_tool_calls(orch: Orchestrator) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []
    registry = orch.ctx.tools
    original = registry.call

    def spy(name: str, **kwargs: Any) -> Any:
        calls.append((name, kwargs))
        return original(name, **kwargs)

    registry.call = spy
    return calls


def _run_reasoning(
    orch: Orchestrator,
    goal: str = "answer the question",
    *,
    state: dict[str, Any] | None = None,
    budgets: Budgets | None = None,
) -> tuple[Any, dict[str, Any], Blackboard]:
    board = Blackboard(goal=goal)
    if state is None:
        state = {"tool_calls": 0}
    result = orch._h_reasoning(
        orch.cards["reasoning"],
        goal,
        board,
        "task-1",
        state,
        budgets or Budgets(),
    )
    return result, state, board


# -- proposal parsing -------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected_tool", "expected_args"),
    [
        pytest.param(
            _json_proposal("filesystem_read", path="/tmp/a.txt"),
            "filesystem_read",
            {"path": "/tmp/a.txt"},
            id="minimal-read",
        ),
        pytest.param(
            " \n" + _json_proposal(
                "filesystem_read", path="/tmp/a.txt", max_bytes=128
            ) + "\n ",
            "filesystem_read",
            {"path": "/tmp/a.txt", "max_bytes": 128},
            id="optional-args-and-whitespace",
        ),
        pytest.param(
            _json_proposal(
                "filesystem_write",
                path="/tmp/out.txt",
                content="hello",
                create_dirs=True,
            ),
            "filesystem_write",
            {
                "path": "/tmp/out.txt",
                "content": "hello",
                "create_dirs": True,
            },
            id="write-with-boolean",
        ),
        pytest.param(
            _json_proposal("terminal_run", command="echo hi", timeout=1.5),
            "terminal_run",
            {"command": "echo hi", "timeout": 1.5},
            id="number-arg",
        ),
        pytest.param(
            _json_proposal("git_status"),
            "git_status",
            {},
            id="no-required-args",
        ),
    ],
)
def test_parse_accepts_valid_proposals(
    payload: str, expected_tool: str, expected_args: dict[str, Any]
) -> None:
    proposal = parse_model_tool_proposal(payload)
    assert isinstance(proposal, ModelToolProposal)
    assert proposal.tool == expected_tool
    assert proposal.args == expected_args


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("plain prose", id="prose"),
        pytest.param("", id="empty"),
        pytest.param(
            "```json\n" + _json_proposal("git_status") + "\n```",
            id="fenced-json",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":{"path":"/tmp/a"',
            id="malformed-json",
        ),
        pytest.param(
            '{"tool":"filesystem_read","tool":"git_status","args":{}}',
            id="duplicate-top-key",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":{"path":"/tmp/a","path":"/tmp/b"}}',
            id="duplicate-arg-key",
        ),
        pytest.param("[]", id="json-array"),
        pytest.param("123", id="json-number"),
        pytest.param(
            '{"tool":"filesystem_read","args":{"path":"/tmp/a"},"extra":1}',
            id="extra-top-key",
        ),
        pytest.param(
            '{"tool":"filesystem_read"}',
            id="missing-args-key",
        ),
        pytest.param(
            '{"args":{"path":"/tmp/a"}}',
            id="missing-tool-key",
        ),
        pytest.param(
            '{"tool":"shell_exec","args":{"command":"echo hi"}}',
            id="non-allowlisted-tool",
        ),
        pytest.param(
            '{"tool":"","args":{}}',
            id="empty-tool-name",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":{}}',
            id="missing-required-arg",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":{"path":"/tmp/a","bogus":1}}',
            id="extra-arg",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":{"path":123}}',
            id="wrong-string-type",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":{"path":"/tmp/a","max_bytes":"10"}}',
            id="wrong-integer-type",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":{"path":"/tmp/a","max_bytes":true}}',
            id="bool-as-integer",
        ),
        pytest.param(
            '{"tool":"filesystem_write","args":{"path":"/tmp/a","content":"x","create_dirs":"yes"}}',
            id="wrong-boolean-type",
        ),
        pytest.param(
            '{"tool":"terminal_run","args":{"command":"echo hi","timeout":true}}',
            id="bool-as-number",
        ),
        pytest.param(
            '{"tool":"terminal_run","args":{"command":"echo hi","timeout":NaN}}',
            id="non-finite-number",
        ),
    ],
)
def test_parse_rejects_invalid_proposals(payload: str) -> None:
    with pytest.raises(ModelToolProposalError):
        parse_model_tool_proposal(payload)


def test_parse_rejects_non_string_input() -> None:
    with pytest.raises(ModelToolProposalError):
        parse_model_tool_proposal(None)  # type: ignore[arg-type]


def test_parse_proposal_does_not_execute(tmp_path: Path) -> None:
    target = tmp_path / "never-created.txt"
    proposal = parse_model_tool_proposal(
        _json_proposal(
            "filesystem_write",
            path=str(target),
            content="must not be written",
        )
    )
    assert proposal.tool == "filesystem_write"
    assert not target.exists()


# -- response classification ------------------------------------------------


def test_classify_prose_is_final() -> None:
    assert classify_model_tool_response("  the answer is 42 \n") == (
        "final",
        "the answer is 42",
    )


def test_classify_raw_proposal_is_tool() -> None:
    kind, payload = classify_model_tool_response(_json_proposal("git_status"))
    assert kind == "tool"
    assert payload == ModelToolProposal(tool="git_status", args={})


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(
            "```json\n" + _json_proposal("git_status") + "\n```",
            id="fenced-json",
        ),
        pytest.param(
            '{"tool":"filesystem_read","args":',
            id="malformed-starting-brace",
        ),
        pytest.param(
            _json_proposal("not_allowlisted"),
            id="invalid-tool",
        ),
        pytest.param("[1, 2, 3]", id="array-json"),
        pytest.param("", id="empty"),
    ],
)
def test_classify_invalid_shapes(text: str) -> None:
    kind, message = classify_model_tool_response(text)
    assert kind == "invalid"
    assert isinstance(message, str)
    assert message


def test_classify_non_string_is_invalid() -> None:
    kind, message = classify_model_tool_response(None)  # type: ignore[arg-type]
    assert kind == "invalid"
    assert "string" in message


# -- bounded model tool loop ------------------------------------------------


def test_run_loop_executes_proposals_until_final_and_is_bounded() -> None:
    complete = ScriptedComplete(
        [
            _reply(_json_proposal("filesystem_read", path="/tmp/a")),
            _reply(_json_proposal("filesystem_read", path="/tmp/b")),
            _reply("finished after two reads"),
        ]
    )
    executed: list[ModelToolProposal] = []

    def execute(proposal: ModelToolProposal) -> dict[str, Any]:
        executed.append(proposal)
        return {
            "ok": True,
            "output": {"text": f"contents of {proposal.args['path']}"},
        }

    result = run_model_tool_loop(
        complete,
        "inspect both files",
        execute,
        max_steps=4,
        context="evidence: alpha",
    )

    assert result["ok"] is True
    assert result["stop_reason"] == "final"
    assert result["final"] == "finished after two reads"
    assert result["tool_calls"] == 2
    assert len(result["steps"]) == 2
    assert len(executed) == 2
    assert len(complete.calls) == 3
    assert len(complete.calls) <= 4

    assert complete.calls[0]["task"] == "reasoning"
    assert "filesystem_read" in complete.calls[0]["system"]
    first_prompt = complete.calls[0]["prompt"]
    assert "Goal: inspect both files" in first_prompt
    assert "Context:\nevidence: alpha" in first_prompt
    assert "Prior observations:\n(none yet)" in first_prompt

    second_prompt = complete.calls[1]["prompt"]
    assert "contents of /tmp/a" in second_prompt
    assert 'filesystem_read({"path": "/tmp/a"}) ->' in second_prompt
    assert result["observations"][0] == (
        'filesystem_read({"path": "/tmp/a"}) -> {"text": "contents of /tmp/a"}'
    )


def test_run_loop_stops_at_step_limit() -> None:
    complete = ScriptedComplete(
        [_reply(_json_proposal("filesystem_read", path="/tmp/a")) for _ in range(5)]
    )
    executed: list[ModelToolProposal] = []

    def execute(proposal: ModelToolProposal) -> dict[str, Any]:
        executed.append(proposal)
        return {"ok": True, "output": "ok"}

    result = run_model_tool_loop(
        complete, "loop forever", execute, max_steps=2
    )

    assert result["ok"] is True
    assert result["stop_reason"] == "step_limit"
    assert result["tool_calls"] == 2
    assert len(result["steps"]) == 2
    assert len(complete.calls) == 2
    assert len(executed) == 2


def test_run_loop_stops_on_tool_failure() -> None:
    complete = ScriptedComplete(
        [
            _reply(_json_proposal("filesystem_read", path="/tmp/a")),
            _reply("must never be reached"),
        ]
    )
    executed: list[ModelToolProposal] = []

    def execute(proposal: ModelToolProposal) -> dict[str, Any]:
        executed.append(proposal)
        return {"ok": False, "error": "read failed"}

    result = run_model_tool_loop(complete, "read", execute)

    assert result["ok"] is False
    assert result["stop_reason"] == "tool_failed"
    assert result["error"] == "read failed"
    assert result["tool_calls"] == 1
    assert len(result["steps"]) == 1
    assert result["steps"][0]["ok"] is False
    assert result["steps"][0]["output"] == "read failed"
    assert len(executed) == 1
    assert len(complete.calls) == 1


@pytest.mark.parametrize(
    ("reply", "expected_reason"),
    [
        pytest.param(
            _reply('{"tool":"filesystem_read","args":'),
            "invalid_proposal",
            id="malformed-json",
        ),
        pytest.param(
            _reply(
                "```json\n"
                + _json_proposal("filesystem_read", path="/tmp/a")
                + "\n```"
            ),
            "invalid_proposal",
            id="fenced-json",
        ),
        pytest.param(
            _reply(_json_proposal("shell_exec", command="echo hi")),
            "invalid_proposal",
            id="non-allowlisted-tool",
        ),
        pytest.param(
            {"ok": False, "error": "model offline"},
            "model_error",
            id="model-not-ok",
        ),
        pytest.param(RuntimeError("router down"), "model_error", id="model-raises"),
        pytest.param("not a response dict", "model_error", id="non-dict-response"),
    ],
)
def test_run_loop_stops_without_execute_on_invalid_or_model_error(
    reply: Any, expected_reason: str
) -> None:
    complete = ScriptedComplete([reply])
    executed: list[ModelToolProposal] = []

    def execute(proposal: ModelToolProposal) -> dict[str, Any]:
        executed.append(proposal)
        return {"ok": True, "output": "unexpected"}

    result = run_model_tool_loop(complete, "read", execute)

    assert result["ok"] is False
    assert result["stop_reason"] == expected_reason
    assert result["tool_calls"] == 0
    assert result["steps"] == []
    assert result["error"]
    assert executed == []
    assert len(complete.calls) == 1


@pytest.mark.parametrize("max_steps", [0, -1])
def test_run_loop_rejects_nonpositive_max_steps(max_steps: int) -> None:
    complete = ScriptedComplete([])
    executed: list[ModelToolProposal] = []

    def execute(proposal: ModelToolProposal) -> dict[str, Any]:
        executed.append(proposal)
        return {"ok": True}

    result = run_model_tool_loop(
        complete, "read", execute, max_steps=max_steps
    )

    assert result["ok"] is False
    assert result["stop_reason"] == "invalid_max_steps"
    assert result["tool_calls"] == 0
    assert result["steps"] == []
    assert result["observations"] == []
    assert result["error"] == "max_steps must be at least 1"
    assert complete.calls == []
    assert executed == []


# -- orchestrator integration ----------------------------------------------


def test_reasoning_executes_gated_read_and_returns_observation(
    tmp_path: Path,
) -> None:
    target = tmp_path / "note.txt"
    target.write_text("gateway payload", encoding="utf-8")
    router = FakeRouter(
        [
            _reply(_json_proposal("filesystem_read", path=str(target))),
            _reply("The note contains gateway payload."),
        ]
    )
    orch, _ = _orchestrator(
        tmp_path, router=router, grants=(("reasoning", "fs.read"),)
    )
    calls = _spy_tool_calls(orch)

    result, state, board = _run_reasoning(orch, "read the note")

    assert result.success is True
    assert result.output["final"] == "The note contains gateway payload."
    assert len(result.output["tool_steps"]) == 1
    step = result.output["tool_steps"][0]
    assert step["tool"] == "filesystem_read"
    assert step["ok"] is True
    assert step["output"]["text"] == "gateway payload"
    assert "gateway payload" in json.dumps(result.output)
    assert state["tool_calls"] == 1
    assert calls == [("filesystem_read", {"path": str(target)})]
    assert len(router.calls) == 2
    assert "gateway payload" in router.calls[1]["prompt"]
    assert result.assumptions == [
        "model-proposed tool calls validated and policy-gated"
    ]
    assert "alternatives not exhaustively explored" in result.uncertainties
    assert board.read("decisions")


@pytest.mark.parametrize(
    "router_reply",
    [
        pytest.param(
            _reply(_json_proposal("shell_exec", command="touch pwned")),
            id="non-allowlisted-tool",
        ),
        pytest.param(
            _reply('{"tool":"filesystem_read","args":{'),
            id="malformed-json",
        ),
        pytest.param(
            _reply("Here is my answer without any tools."),
            id="prose",
        ),
    ],
)
def test_reasoning_never_executes_invalid_or_non_allowlisted_reply(
    tmp_path: Path, router_reply: dict[str, Any]
) -> None:
    target = tmp_path / "never.txt"
    router = FakeRouter([router_reply])
    orch, _ = _orchestrator(
        tmp_path, router=router, grants=(("reasoning", "fs.read"),)
    )
    calls = _spy_tool_calls(orch)

    result, state, _ = _run_reasoning(orch, f"read {target}")

    assert calls == []
    assert state["tool_calls"] == 0
    assert not target.exists()
    assert len(router.calls) == 1
    assert result.success is True
    assert "tool_steps" not in result.output
    assert result.assumptions == ["single-pass heuristic reasoning"]
    assert result.uncertainties == ["alternatives not exhaustively explored"]


def test_reasoning_policy_denial_blocks_before_execution(
    tmp_path: Path,
) -> None:
    target = tmp_path / "note.txt"
    target.write_text("private", encoding="utf-8")
    router = FakeRouter(
        [_reply(_json_proposal("filesystem_read", path=str(target)))]
    )
    orch, _ = _orchestrator(tmp_path, router=router)
    calls = _spy_tool_calls(orch)

    result, state, _ = _run_reasoning(orch, f"read {target}")

    assert result.success is False
    assert any("blocked by policy" in error for error in result.errors)
    assert state["tool_calls"] == 0
    assert calls == []
    assert len(router.calls) == 1


def test_reasoning_budget_exhaustion_blocks_before_execution(
    tmp_path: Path,
) -> None:
    target = tmp_path / "note.txt"
    target.write_text("hello", encoding="utf-8")
    router = FakeRouter(
        [
            _reply(_json_proposal("filesystem_read", path=str(target))),
            _reply("must never be reached"),
        ]
    )
    orch, _ = _orchestrator(
        tmp_path, router=router, grants=(("reasoning", "fs.read"),)
    )
    calls = _spy_tool_calls(orch)
    state = {"tool_calls": 1}

    result, state, _ = _run_reasoning(
        orch,
        f"read {target}",
        state=state,
        budgets=Budgets(max_tool_calls=1),
    )

    assert result.success is False
    assert any("tool budget 1 exhausted" in error for error in result.errors)
    assert state["tool_calls"] == 1
    assert calls == []
    assert len(router.calls) == 1


def test_reasoning_loop_guard_stops_after_budget_one(
    tmp_path: Path,
) -> None:
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("A", encoding="utf-8")
    second.write_text("B", encoding="utf-8")
    router = FakeRouter(
        [
            _reply(_json_proposal("filesystem_read", path=str(first))),
            _reply(_json_proposal("filesystem_read", path=str(second))),
            _reply("unreachable final"),
        ]
    )
    orch, _ = _orchestrator(
        tmp_path, router=router, grants=(("reasoning", "fs.read"),)
    )
    calls = _spy_tool_calls(orch)

    result, state, _ = _run_reasoning(
        orch, "read both files", budgets=Budgets(max_tool_calls=1)
    )

    assert result.success is False
    assert any("tool budget 1 exhausted" in error for error in result.errors)
    assert state["tool_calls"] == 1
    assert calls == [("filesystem_read", {"path": str(first)})]
    assert len(router.calls) == 2


def test_reasoning_approval_hold_blocks_write_before_execution(
    tmp_path: Path,
) -> None:
    target = tmp_path / "out.txt"
    router = FakeRouter(
        [
            _reply(
                _json_proposal(
                    "filesystem_write",
                    path=str(target),
                    content="not yet",
                )
            )
        ]
    )
    orch, policy = _orchestrator(
        tmp_path,
        router=router,
        grants=(("reasoning", "fs.write"),),
        approval_threshold=0.3,
    )
    calls = _spy_tool_calls(orch)

    result, state, _ = _run_reasoning(orch, "write the output file")

    assert result.success is False
    assert any("needs approval" in error for error in result.errors)
    assert not target.exists()
    assert state["tool_calls"] == 0
    assert calls == []
    assert len(policy.approvals) == 1
    assert len(router.calls) == 1


def test_gated_write_after_approval_is_bound_single_use(
    tmp_path: Path,
) -> None:
    target = tmp_path / "out.txt"
    args = {"path": str(target), "content": "approved content"}
    description = "model-proposed filesystem_write"
    orch, policy = _orchestrator(
        tmp_path,
        grants=(("reasoning", "fs.write"),),
        approval_threshold=0.3,
    )
    calls = _spy_tool_calls(orch)
    state = {"tool_calls": 0}
    budgets = Budgets()

    hold = orch._gated_tool(
        "reasoning",
        "filesystem_write",
        dict(args),
        state,
        budgets,
        description,
    )

    assert hold.success is False
    assert any("needs approval" in error for error in hold.errors)
    assert not target.exists()
    assert state["tool_calls"] == 0
    assert calls == []
    assert len(policy.approvals) == 1
    token = next(iter(policy.approvals))
    action = f"filesystem_write {description}".strip()

    # Pending tokens cannot be peeked or redeemed.
    assert policy.peek_approval(token, "reasoning", action, args) is False
    assert policy.redeem(token, "reasoning", action, args) is False

    assert policy.approve(token, by="operator") is True
    assert policy.peek_approval(token, "reasoning", action, args) is True

    # The token is bound to actor, action and arguments.
    assert policy.peek_approval(token, "coder", action, args) is False
    assert policy.peek_approval(token, "reasoning", "other action", args) is False
    assert (
        policy.peek_approval(
            token, "reasoning", action, {**args, "content": "changed"}
        )
        is False
    )
    assert policy.redeem(token, "coder", action, args) is False
    assert policy.redeem(token, "reasoning", "other action", args) is False
    assert (
        policy.redeem(
            token, "reasoning", action, {**args, "content": "changed"}
        )
        is False
    )
    assert policy.peek_approval(token, "reasoning", action, args) is True

    resumed = orch._gated_tool(
        "reasoning",
        "filesystem_write",
        dict(args),
        state,
        budgets,
        description,
        approval=token,
    )

    assert resumed.success is True
    assert target.read_text(encoding="utf-8") == "approved content"
    assert state["tool_calls"] == 1
    assert calls == [("filesystem_write", args)]
    assert policy.peek_approval(token, "reasoning", action, args) is False
    assert policy.redeem(token, "reasoning", action, args) is False

    # Reusing the spent token must not write again or consume budget.
    replay = orch._gated_tool(
        "reasoning",
        "filesystem_write",
        {**args, "content": "changed"},
        state,
        budgets,
        description,
        approval=token,
    )

    assert replay.success is False
    assert any("needs approval" in error for error in replay.errors)
    assert target.read_text(encoding="utf-8") == "approved content"
    assert state["tool_calls"] == 1
    assert len(calls) == 1
    assert len(policy.approvals) >= 2


@pytest.mark.parametrize(
    "router",
    [
        pytest.param(None, id="no-router"),
        pytest.param(FakeRouter([RuntimeError("router down")]), id="router-raises"),
        pytest.param(
            FakeRouter([{"ok": False, "error": "backend unavailable"}]),
            id="model-error",
        ),
        pytest.param(FakeRouter([_reply("plain prose")]), id="prose-no-tools"),
    ],
)
def test_heuristic_fallback_fields_preserved(tmp_path: Path, router: Any) -> None:
    orch, _ = _orchestrator(tmp_path, router=router)
    calls = _spy_tool_calls(orch)

    result, state, board = _run_reasoning(orch, "think about it")

    assert calls == []
    assert state["tool_calls"] == 0
    assert result.success is True
    assert set(result.output) == {"trace"}
    assert "evidence items" in result.output["trace"]
    assert result.assumptions == ["single-pass heuristic reasoning"]
    assert result.uncertainties == ["alternatives not exhaustively explored"]
    assert board.read("decisions")
