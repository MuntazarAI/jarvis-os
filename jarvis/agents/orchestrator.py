"""Agent Intelligence 2.0 — orchestrator, hierarchy, teams, tracing.

One controlled cognitive system with specialized roles, not 30 LLMs
talking to each other. Roles are logical (see contract.py); execution is
sequential and bounded by default, every tool call passes PolicyEngine,
and every run leaves a trace + blackboard behind.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..core.logging import get_module_logger, trace_operation
from ..core.types import new_id, now
from .blackboard import Blackboard
from .bus import AgentMessage, Classification, MessageBus, MessageType
from .contract import AgentCard, AgentResult, SkillRegistry, VerificationStatus, role_cards
from .tool_using_reasoning import MODEL_TOOL_MAX_STEPS, run_model_tool_loop

#: Caps for the in-memory run records and trace lists.
MAX_RUNS = 200
MAX_TRACES = 200
log = get_module_logger(__name__)


@dataclass
class Budgets:
    max_depth: int = 3
    max_agents: int = 8
    max_runtime_s: float = 120.0
    max_tool_calls: int = 15
    max_cost: float = 0.0  # reserved for metered backends; 0 = local-only

    def to_dict(self) -> dict[str, Any]:
        return {"max_depth": self.max_depth, "max_agents": self.max_agents,
                "max_runtime_s": self.max_runtime_s,
                "max_tool_calls": self.max_tool_calls, "max_cost": self.max_cost}


@dataclass
class TraceEvent:
    task_id: str
    agent: str
    role: str
    parent: str = ""
    event: str = "start"
    model: str = ""
    tools: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    detail: str = ""
    timestamp: float = field(default_factory=now)
    # 2.1 structured fields (all optional → old traces stay valid)
    run_id: str = ""
    status: str = ""
    tool_calls: int = 0
    budgets: dict[str, Any] = field(default_factory=dict)
    evidence_refs: list[str] = field(default_factory=list)
    board_changes: int = 0
    policy: dict[str, Any] = field(default_factory=dict)
    outcome: str = ""
    failure: str = ""

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class RunRecord:
    """One orchestrated run, machine-readable and persistable."""
    run_id: str = field(default_factory=lambda: new_id("run"))
    task_id: str = ""
    parent_id: str = ""
    goal: str = ""
    depth: int = 0
    team: str = ""
    status: str = "running"  # running | ok | failed | cancelled | timeout
    started_at: float = field(default_factory=now)
    ended_at: float = 0.0
    roles: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    tool_calls: int = 0
    budgets: dict[str, Any] = field(default_factory=dict)
    evidence_refs: list[str] = field(default_factory=list)
    fallbacks: list[str] = field(default_factory=list)
    policy_decisions: list[dict[str, Any]] = field(default_factory=list)
    outcome: str = ""
    failure: str = ""
    board_summary: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> float:
        end = self.ended_at or now()
        return round((end - self.started_at) * 1000, 1)

    def to_dict(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data["duration_ms"] = self.duration_ms
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunRecord":
        data = {k: v for k, v in dict(data).items() if k != "duration_ms"}
        return cls(**data)


def _trace_dir(home: str | None) -> Path | None:
    if not home:
        return None
    target = Path(home) / "traces"
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return target


@dataclass
class OrchestratorContext:
    """Injected subsystems. Anything None degrades honestly, never fakes."""

    registry: Any = None
    planner: Any = None
    policy: Any = None
    tools: Any = None
    model_router: Any = None
    palace: Any = None
    graph: Any = None
    tracker: Any = None
    world_query: Any = None
    research: Any = None
    browser: Any = None
    computer: Any = None
    voice: Any = None
    vision: Any = None
    bus: MessageBus | None = None
    skills: Any = None
    home: str | None = None  # state dir; enables trace persistence
    world_registry: Any = None  # WorldRegistry 2.2; handlers degrade if None


# role → fallback role when the primary handler fails
FALLBACKS = {
    "research": "knowledge",
    "coder": "reasoning",
    "debugger": "coder",
    "computer": "reasoning",
    "browser": "research",
    "vision": "reasoning",
    "voice": "communication",
}

# Reusable team strategies: ordered (role, purpose) stages.
TEAMS: dict[str, list[tuple[str, str]]] = {
    "research": [("research", "gather"), ("reasoning", "extract"),
                 ("critic", "challenge"), ("verifier", "check"),
                 ("communication", "synthesize")],
    "coding": [("planner", "architect"), ("coder", "implement"),
               ("verifier", "test"), ("reviewer", "review"),
               ("security", "scan"), ("verifier", "confirm")],
    "debugging": [("debugger", "reproduce"), ("reasoning", "root-cause"),
                  ("coder", "fix"), ("verifier", "regress"),
                  ("reviewer", "review")],
    "computer": [("vision", "observe"), ("planner", "plan"),
                 ("security", "policy-check"), ("computer", "execute"),
                 ("verifier", "state-check")],
    "decision": [("research", "evidence"), ("reasoning", "analyze"),
                 ("critic", "red-team"), ("knowledge-gap", "uncertainty"),
                 ("communication", "synthesize")],
    "daily": [("executive", "triage"), ("memory", "recall"),
              ("world", "situate"), ("planner", "plan"),
              ("coder", "execute"), ("verifier", "confirm")],
    "security": [("security", "scope"), ("code-security", "code"),
                 ("config-security", "config"),
                 ("dependency-security", "dependencies"),
                 ("secrets-exposure", "secrets"),
                 ("remediation-verifier", "validate"),
                 ("security-report", "report")],
}


class Orchestrator:
    """JARVIS → Orchestrator → role DAG → verified result. Bounded always."""

    def __init__(self, ctx: OrchestratorContext,
                 budgets: Budgets | None = None) -> None:
        self.ctx = ctx
        self.budgets = budgets or Budgets()
        self.bus = ctx.bus or MessageBus()
        self.cards: dict[str, AgentCard] = {c.role_id: c for c in role_cards()}
        self.skills = ctx.skills if ctx.skills is not None else SkillRegistry()
        self.traces: dict[str, list[TraceEvent]] = {}
        self.runs: dict[str, RunRecord] = {}
        #: Both grow per run; a long-lived process must not grow forever.
        self.max_traces = MAX_TRACES
        self.max_runs = MAX_RUNS
        self.boards: dict[str, dict[str, Any]] = {}
        self._cancelled: set[str] = set()
        self.bus.subscribe("broadcast", self._on_cancel)
        self._handlers: dict[str, Callable[..., AgentResult]] = {}
        self._register_default_handlers()

    # -- trace persistence -------------------------------------------------
    def _persist(self, record: RunRecord) -> None:
        target = _trace_dir(self.ctx.home)
        if target is None:
            return
        try:
            (target / f"{record.run_id}.json").write_text(
                json.dumps(record.to_dict(), default=str))
        except OSError:
            pass

    def load_trace(self, task_id: str) -> RunRecord | None:
        """Fetch a run record: memory first, then persisted traces."""
        if task_id in self.runs:
            return self.runs[task_id]
        target = _trace_dir(self.ctx.home)
        if target is None:
            return None
        for path in sorted(target.glob("run-*.json")):
            try:
                record = RunRecord.from_dict(json.loads(path.read_text()))
            except (OSError, ValueError, TypeError):
                continue
            if record.task_id == task_id or record.run_id == task_id:
                self.runs[record.run_id] = record
                return record
        return None

    def recent_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        records = sorted(self.runs.values(),
                         key=lambda r: r.started_at, reverse=True)
        return [{"run_id": r.run_id, "task_id": r.task_id, "goal": r.goal,
                 "status": r.status, "duration_ms": r.duration_ms,
                 "roles": r.roles} for r in records[:limit]]

    # -- lifecycle ---------------------------------------------------------
    def _on_cancel(self, message: AgentMessage) -> None:
        if message.type == MessageType.CANCEL and message.task_id:
            self._cancelled.add(message.task_id)

    def cancel(self, task_id: str) -> None:
        self.bus.publish(AgentMessage(
            type=MessageType.CANCEL, sender="orchestrator",
            recipient="broadcast", task_id=task_id))

    def _trace(self, task_id: str, **kw: Any) -> None:
        events = self.traces.setdefault(task_id, [])
        events.append(TraceEvent(task_id=task_id, **kw))
        if len(events) > self.max_traces:
            del events[:-self.max_traces]

    def explain(self, task_id: str) -> str:
        """Reconstruct request → decision → roles → evidence → actions →
        verification → result. Secrets and sensitive tool arguments are
        redacted, never displayed."""
        record = self.runs.get(task_id) or self.load_trace(task_id)
        events = self.traces.get(task_id, [])
        if record is None and not events:
            return f"task {task_id}: no trace"
        goal = record.goal if record else "?"
        lines = [f"request: {self._redact(goal)}"]
        if record is not None:
            lines.append(
                f"orchestration: depth={record.depth}"
                + (f" team={record.team}" if record.team else "")
                + f" status={record.status}"
                + f" duration={record.duration_ms}ms")
            lines.append(f"roles: {', '.join(record.roles) or '(none ran)'}")
        by_role: dict[str, list[TraceEvent]] = {}
        for event in events:
            by_role.setdefault(event.role, []).append(event)
        board = self.boards.get(task_id, {})
        entries = {e.get("entry_id"): e for e in board.get("entries", [])}
        for role, role_events in by_role.items():
            if role == "orchestrator":
                for event in role_events:
                    if event.event in ("fallback", "stage"):
                        lines.append(f"  ! {self._redact(event.detail)}")
                continue
            lat = sum(e.latency_ms for e in role_events)
            failed = any(e.event == "failed" for e in role_events)
            lines.append(f"  [{role}] {'failed' if failed else 'done'}"
                         f" ({lat:.0f}ms)")
        if board:
            for entry in board.get("entries", []):
                if entry.get("section") in ("evidence", "verification",
                                            "answer", "decisions"):
                    lines.append(
                        f"  {entry['section']}: "
                        f"{self._redact(str(entry['content'])[:160])} "
                        f"(by {entry.get('author', '?')}, "
                        f"confidence {entry.get('confidence', '?')})")
        if record is not None:
            if record.failure:
                lines.append(f"failure: {self._redact(record.failure)}")
            lines.append(f"result: {record.status}"
                         + (f" — {self._redact(record.outcome[:160])}"
                            if record.outcome else ""))
        return "\n".join(lines)

    @staticmethod
    def _redact(text: str) -> str:
        """Strip secret-looking key=value pairs and long tokens."""
        import re
        redacted = re.sub(
            r"(?i)\b(password|passwd|secret|token|api[_-]?key|auth)\b\s*[:=]\s*\S+",
            r"\1=[redacted]", text)
        return re.sub(r"\b[A-Za-z0-9_-]{40,}\b", "[redacted-token]", redacted)

    # -- adaptive depth ------------------------------------------------------
    # Act-based (via DialogueRouter), not keyword soup: the conversation
    # layer already classifies intents, so depth follows dialogue acts.
    # Small word-boundary checks remain only for the verify/complexity
    # bumps, which are cross-cutting modifiers, not primary routing.
    _ACT_DEPTH = {
        "greeting": 0, "identity": 0, "capability": 0, "conversation": 0,
        "confirmation": 0, "cancellation": 0, "unknown": 0,
        "clarification": 0, "knowledge": 0,
        "memory_query": 1, "memory_write": 1,
        "task": 1, "tool_action": 1, "computer_action": 1,
        "project": 2, "system": 2,
        "research": 3, "coding": 3,
    }

    @staticmethod
    def depth_for(goal: str, explicit: int | None = None) -> int:
        if explicit is not None:
            return max(0, min(5, explicit))
        import re
        try:
            from ..cognition.dialogue import DialogueRouter
            act = DialogueRouter().route(goal, "").act.value
        except Exception:
            act = "unknown"
        depth = Orchestrator._ACT_DEPTH.get(act, 1)
        low = goal.lower()
        if re.search(r"\b(verify|check|confirm|test|review)\b", low):
            depth = max(depth, 2)  # verification intent → + verifier
        if re.search(r"\b(and then|after|plan|compare|investigate|build|"
                     r"migrate|deploy)\b", low):
            depth = min(4, depth + 1)  # multi-step → deeper, never auto-5
        return depth

    # -- main entry ------------------------------------------------------------
    def run(self, goal: str, depth: int | None = None,
            team: str | None = None, task_id: str = "",
            budgets: Budgets | None = None,
            parent_id: str = "",
            roles: list[tuple[str, str]] | None = None
            ) -> dict[str, Any]:
        """Execute a goal. Returns blackboard summary + trace + result."""
        task_id = task_id or new_id("orch")
        budgets = budgets or self.budgets
        level = self.depth_for(goal, depth)
        record = RunRecord(task_id=task_id, parent_id=parent_id, goal=goal,
                           depth=level, team=team or "",
                           budgets=budgets.to_dict())
        self.runs[record.run_id] = record
        if len(self.runs) > self.max_runs:
            # Insertion order is age order: drop the oldest first. The
            # persisted traces stay on disk.
            for run_id in list(self.runs)[:len(self.runs) - self.max_runs]:
                self.runs.pop(run_id, None)
        board = Blackboard(goal=goal)
        board.write("goal", goal, author="orchestrator", provenance="user",
                    confidence=1.0)
        deadline = time.monotonic() + budgets.max_runtime_s
        state: dict[str, Any] = {"agents_used": 0, "tool_calls": 0,
                                 "depth": 0, "cancelled": False,
                                 "run_id": record.run_id,
                                 "task_id": task_id}
        self._trace(task_id, agent="orchestrator", role="orchestrator",
                    event="start", detail=f"depth={level}"
                    + (f" team={team}" if team else ""),
                    run_id=record.run_id, status="running",
                    budgets=budgets.to_dict())
        log.info("Orchestrator run started", task_id=task_id, run_id=record.run_id,
                 goal=goal[:100], depth=level, team=team, max_agents=budgets.max_agents)

        stages = list(roles) if roles else (
            TEAMS.get(team or "", []) if team else [])
        if level == 0 and not stages:
            result = self._run_role("communication", goal, board, task_id,
                                    state, budgets, deadline, depth=0)
            return self._finish(task_id, board, result, state, record)
        if not stages:
            stages = self._stages_for(goal, level)
        final: AgentResult | None = None
        for role_id, purpose in stages:
            if self._stop(task_id, state, budgets, deadline):
                break
            self._trace(task_id, agent="orchestrator", role="orchestrator",
                        event="stage", detail=f"{role_id}:{purpose}",
                        run_id=record.run_id)
            result = self._run_role(role_id, goal, board, task_id, state,
                                    budgets, deadline, depth=1,
                                    purpose=purpose)
            final = result
            if record and role_id not in record.roles:
                record.roles.append(role_id)
            if not result.success and role_id in ("verifier", "critic"):
                board.write("verification",
                            {"subject": goal, "verdict": "failed",
                             "reason": "; ".join(result.errors)},
                            author=role_id, provenance="orchestrator",
                            confidence=result.confidence)
                record.failure = f"{role_id}: " + "; ".join(result.errors)
                break
        return self._finish(task_id, board, final, state, record)

    def run_role(self, role_id: str, goal: str, *,
                 purpose: str = "", depth: int | None = None,
                 task_id: str = "",
                 budgets: Budgets | None = None) -> dict[str, Any]:
        """Run exactly one declared role.

        Used by the named-AI roster for focused work. The role card is the
        allow-list: an unknown role fails closed before any handler runs.
        """
        card = self.cards.get(role_id)
        if card is None:
            raise ValueError(f"unknown role: {role_id}")
        return self.run(goal, depth=depth, task_id=task_id,
                        budgets=budgets,
                        roles=[(role_id, purpose or card.role)])

    def _stages_for(self, goal: str, level: int) -> list[tuple[str, str]]:
        low = goal.lower()
        if level >= 4:
            if any(w in low for w in ("code", "bug", "fix", "implement", "refactor")):
                return TEAMS["coding"]
            if any(w in low for w in ("research", "compare", "investigate", "find")):
                return TEAMS["research"]
            return TEAMS["decision"]
        if level == 3:
            return [("planner", "plan"), ("reasoning", "execute"),
                    ("verifier", "confirm")]
        if level == 2:
            return [("reasoning", "execute"), ("verifier", "confirm")]
        return [("reasoning", "execute")]

    def _stop(self, task_id: str, state: dict[str, Any],
              budgets: Budgets, deadline: float) -> bool:
        if task_id in self._cancelled:
            state["cancelled"] = True
            return True
        if time.monotonic() > deadline:
            state["timeout"] = True
            return True
        if state["agents_used"] >= budgets.max_agents:
            state["capped"] = True
            return True
        return False

    def _record_policy(self, state: dict[str, Any], tool_name: str,
                         decision: Any) -> None:
        """Attach a policy decision to the active run + trace. Advisory only."""
        run = self.runs.get(state.get("run_id", "")) if isinstance(state, dict) else None
        entry = {"tool": tool_name,
                 "allow": bool(getattr(decision, "allow", False)),
                 "requires_approval": bool(getattr(decision, "requires_approval", False)),
                 "reasons": list(getattr(decision, "reasons", []) or [])}
        if run is not None:
            run.policy_decisions.append(entry)
            if tool_name not in run.tools:
                run.tools.append(tool_name)
        task_id = state.get("task_id", "") if isinstance(state, dict) else ""
        if task_id:
            self._trace(task_id, agent="policy", role="security",
                        event="policy", run_id=run.run_id if run else "",
                        policy=entry,
                        detail=f"{tool_name}: "
                               f"{'allow' if entry['allow'] else 'deny'}"
                               f"{' +approval' if entry['requires_approval'] else ''}")

    def _finish(self, task_id: str, board: Blackboard,
                final: AgentResult | None,
                state: dict[str, Any],
                record: RunRecord | None = None) -> dict[str, Any]:
        ok = bool(final and final.success)
        status = "ok" if ok else "cancelled" if state.get("cancelled") else \
            "timeout" if state.get("timeout") else "failed"
        failure = "" if ok else (
            "; ".join(final.errors) if final and final.errors
            else state.get("failure", "no result produced"))
        if record is not None:
            record.status = status
            record.ended_at = now()
            record.failure = failure
            record.tool_calls = state.get("tool_calls", 0)
            record.outcome = str(final.output)[:500] if final else ""
            record.board_summary = board.summary()
            record.evidence_refs = [
                e.entry_id for e in board.read("evidence")]
            self._persist(record)
        self.boards[task_id] = board.to_dict()
        while len(self.boards) > 20:
            self.boards.pop(next(iter(self.boards)))
        self._trace(task_id, agent="orchestrator", role="orchestrator",
                    event="done", status=status, outcome=str(ok),
                    failure=failure, tool_calls=state.get("tool_calls", 0),
                    budgets=record.budgets if record else {},
                    detail=f"ok={ok}")
        log.info("Orchestrator run completed", task_id=task_id,
                 run_id=record.run_id if record else "", status=status,
                 ok=ok, tool_calls=state.get("tool_calls", 0),
                 agents_used=state.get("agents_used", 0),
                 failure=failure[:200] if failure else None)
        return {"task_id": task_id, "ok": ok,
                "run_id": record.run_id if record else "",
                "result": final.to_dict() if final else None,
                "blackboard": board.to_dict(),
                "conflicts": board.conflicts(),
                "trace": [e.to_dict() for e in self.traces.get(task_id, [])],
                "state": state,
                "failure": failure}

    # -- role execution ----------------------------------------------------------
    def _run_role(self, role_id: str, goal: str, board: Blackboard,
                  task_id: str, state: dict[str, Any], budgets: Budgets,
                  deadline: float, depth: int, purpose: str = "") -> AgentResult:
        card = self.cards.get(role_id)
        if card is None:
            return AgentResult.failure(role_id, f"unknown role: {role_id}")
        if depth > budgets.max_depth:
            return AgentResult.failure(
                role_id, f"max depth {budgets.max_depth} exceeded")
        if state["agents_used"] >= budgets.max_agents:
            return AgentResult.failure(
                role_id, f"max agents {budgets.max_agents} reached")
        if time.monotonic() > deadline:
            return AgentResult.failure(role_id, "deadline exceeded")
        state["agents_used"] += 1
        chain = state.setdefault("chain", [])
        chain.append(role_id)
        if chain.count(role_id) > 2:
            return AgentResult.failure(
                role_id, "role revisited twice (loop guard)")
        handler = self._handlers.get(role_id, self._default_handler)
        started = time.monotonic()
        self._trace(task_id, agent=card.executor or role_id, role=role_id,
                    event="start", model=card.model_requirements)
        self.bus.publish(AgentMessage(
            type=MessageType.REQUEST, sender="orchestrator", recipient=role_id,
            task_id=task_id, payload={"goal": goal, "purpose": purpose},
            provenance="orchestrator", priority=5))
        try:
            result = handler(card, goal, board, task_id, state, budgets,
                             deadline, depth, purpose)
        except Exception as exc:  # failure isolation per role
            result = AgentResult.failure(
                role_id, f"{type(exc).__name__}: {exc}")
        elapsed_ms = (time.monotonic() - started) * 1000
        result.ended_at = now()
        result.usage["elapsed_ms"] = round(elapsed_ms, 1)
        self._trace(task_id, agent=card.executor or role_id, role=role_id,
                    event="done" if result.success else "failed",
                    model=card.model_requirements,
                    tools=result.actions_taken, latency_ms=elapsed_ms,
                    detail=f"confidence={result.confidence}")
        self.bus.publish(AgentMessage(
            type=MessageType.COMPLETION if result.success else MessageType.FAILURE,
            sender=role_id, recipient="orchestrator", task_id=task_id,
            payload=result.to_dict(), provenance=role_id,
            confidence=result.confidence))
        if not result.success and role_id in FALLBACKS and depth < budgets.max_depth:
            self._trace(task_id, agent="orchestrator", role="orchestrator",
                        event="fallback",
                        detail=f"{role_id}→{FALLBACKS[role_id]}")
            return self._run_role(FALLBACKS[role_id], goal, board, task_id,
                                  state, budgets, deadline, depth + 1, purpose)
        return result

    def spawn(self, parent_task: str, role_id: str, goal: str,
              depth: int) -> AgentResult:
        """Sub-agents exist only through here: depth-capped, budgeted."""
        if depth + 1 > self.budgets.max_depth:
            return AgentResult.failure(role_id, "spawning denied: max depth")
        board = Blackboard(goal=goal)
        state: dict[str, Any] = {"agents_used": 0, "tool_calls": 0,
                                 "depth": depth + 1, "cancelled": False}
        result = self._run_role(role_id, goal, board, parent_task, state,
                                self.budgets,
                                time.monotonic() + min(
                                    60.0, self.budgets.max_runtime_s),
                                depth + 1)
        result.parent_task_id = parent_task
        return result

    # -- handlers ------------------------------------------------------------------
    def _register_default_handlers(self) -> None:
        self._handlers.update({
            "executive": self._h_executive,
            "perception": self._h_perception,
            "world": self._h_world,
            "memory": self._h_memory,
            "knowledge": self._h_knowledge,
            "research": self._h_research,
            "reasoning": self._h_reasoning,
            "critic": self._h_critic,
            "verifier": self._h_verifier,
            "planner": self._h_planner,
            "tester": self._h_tester,
            "coder": self._h_coder,
            "debugger": self._h_debugger,
            "reviewer": self._h_reviewer,
            "security": self._h_security,
            "code-security": self._h_security_specialist,
            "dependency-security": self._h_security_specialist,
            "config-security": self._h_security_specialist,
            "web-security": self._h_security_specialist,
            "secrets-exposure": self._h_security_specialist,
            "remediation-verifier": self._h_security_specialist,
            "security-report": self._h_security_specialist,
            "computer": self._h_computer,
            "browser": self._h_browser,
            "devops": self._h_devops,
            "system": self._h_system,
            "communication": self._h_communication,
            "goal": self._h_goal,
            "forecast": self._h_forecast,
            "knowledge-gap": self._h_gap,
            "simulation": self._h_simulation,
            "reflection": self._h_reflection,
        })

    def _ok(self, role: str, task_id: str, output: Any,
            evidence: list[str] | None = None, confidence: float = 0.6,
            **kw: Any) -> AgentResult:
        return AgentResult(success=True, role=role, output=output,
                           evidence=evidence or [], confidence=confidence,
                           ended_at=now(), parent_task_id=task_id, **kw)

    def _need(self, name: str) -> Any:
        subsystem = getattr(self.ctx, name, None)
        return subsystem

    def _tool_in_role(self, role_id: str, tool_name: str) -> bool:
        """Capability pre-check shared by handlers: the tool must be in
        the role's declared skills, or every permission it requires
        must be in the role's declared permissions (covers
        permissionless observables like system_probe). PolicyEngine
        still authorizes every actual call."""
        card = self.cards.get(role_id)
        if card is None:
            return True
        allowed: set[str] = set()
        if card.skills:
            for skill_name in card.skills:
                skill = self.skills.get(skill_name)
                if skill is not None:
                    allowed.update(skill.tools)
            if tool_name in allowed:
                return True
        tool = self.ctx.tools.get(tool_name) \
            if self.ctx.tools is not None else None
        required = list(getattr(getattr(tool, "spec", None),
                                "required_permissions", []) or [])
        if not required:
            return True
        return all(p in (card.permissions or []) for p in required)

    def _gated_tool(self, actor: str, tool_name: str,
                    args: dict[str, Any], state: dict[str, Any],
                    budgets: Budgets, description: str,
                    approval: str = "") -> AgentResult:
        """Every tool call passes PolicyEngine. No exceptions, no bypasses.

        Least privilege is enforced first: the tool must belong to one
        of the acting role's declared skills (when a skill registry is
        bound). PolicyEngine remains the authorization authority."""
        if self.ctx.tools is None or self.ctx.policy is None:
            return AgentResult.failure(actor, "no tools/policy bound")
        card = self.cards.get(actor)
        if card is not None and card.skills and \
                not self._tool_in_role(actor, tool_name):
            return AgentResult.failure(
                actor, f"tool '{tool_name}' not in role "
                       f"capabilities {sorted(card.skills)}")
        if state["tool_calls"] >= budgets.max_tool_calls:
            return AgentResult.failure(
                actor, f"tool budget {budgets.max_tool_calls} exhausted")
        tool = self.ctx.tools.get(tool_name)
        if tool is None:
            return AgentResult.failure(actor, f"unknown tool: {tool_name}")
        from ..core.types import ActionPlan
        plan = ActionPlan(
            action=f"{tool_name} {description}".strip(), args=args,
            required_permissions=list(tool.spec.required_permissions),
            risk=tool.spec.risk)
        decision = self.ctx.policy.evaluate(actor, plan)
        self._record_policy(state, tool_name, decision)
        if not decision.allow:
            return AgentResult.failure(
                actor, "blocked by policy: " + "; ".join(decision.reasons))
        if decision.requires_approval:
            if approval and self.ctx.policy.redeem(
                    approval, actor,
                    f"{tool_name} {description}".strip(), args):
                self._trace(state.get("task_id", ""), agent=actor,
                            role=actor, event="approval-redeemed",
                            detail=f"{tool_name} (single-use token spent)")
            else:
                token = self.ctx.policy.request_approval(
                    actor, plan, decision)
                return AgentResult(
                    success=False, role=actor,
                    errors=[f"needs approval ({token[:12]}…) — approve, "
                            f"then retry with the full token"],
                    verification_status=VerificationStatus.UNCERTAIN,
                    ended_at=now())
        state["tool_calls"] += 1
        result = self.ctx.tools.call(tool_name, **args)
        if not result.ok:
            return AgentResult.failure(actor, result.error or "tool failed")
        return self._ok(actor, "", output=result.output,
                        actions_taken=[tool_name])

    # -- concrete role handlers (real subsystem work) --
    def _h_executive(self, card, goal, board, task_id, *a) -> AgentResult:
        board.write("constraints", {"goal": goal}, author="executive",
                    provenance="user-goal", confidence=0.9)
        return self._ok("executive", task_id, {"goal": goal, "priority": 5},
                        evidence=[goal], confidence=0.8)

    def _h_perception(self, card, goal, board, task_id, *a) -> AgentResult:
        obs = {"text": goal, "modality": "text"}
        board.write("observations", obs, author="perception",
                    provenance="user-input", confidence=0.9)
        return self._ok("perception", task_id, obs, evidence=[goal],
                        confidence=0.9)

    def _h_world(self, card, goal, board, task_id, *a) -> AgentResult:
        tracker = self._need("tracker")
        registry = self._need("world_registry")
        if tracker is None and registry is None:
            return AgentResult.failure("world", "no World Model bound")
        output: dict[str, Any] = {}
        evidence: list[str] = []
        if tracker is not None:
            changes = tracker.latest_changes()
            board.write("state", {"changes": [c.describe() for c in changes]},
                        author="world", provenance="world-2.0", confidence=0.8)
            output["changes"] = [c.to_dict() for c in changes]
            evidence.extend(c.describe() for c in changes)
        # World registry 2.2: typed entities enrich the same answer.
        # Absent tracker degrades to registry-only (and vice versa).
        if registry is not None:
            try:
                stats = registry.stats()
                uncertain = [e.name for e in registry.find_uncertain()[:5]]
                output["registry"] = stats
                output["uncertain"] = uncertain
                board.write("state",
                            {"entities": stats["entities"],
                             "uncertain": uncertain},
                            author="world", provenance="world-registry-2.2",
                            confidence=0.8)
                evidence.append(f"world registry: {stats['entities']} entities, "
                                f"{stats['relations']} relations")
                # Entity-level answers: match goal text against known names,
                # plus type-level questions ("what devices do I have?").
                matched = [e for e in registry.find_entities()
                           if e.name.lower() in goal.lower()]
                type_words = {"device": "device", "devices": "device",
                              "application": "application", "applications": "application",
                              "app": "application", "apps": "application",
                              "person": "person", "people": "person",
                              "project": "project", "projects": "project",
                              "service": "service", "services": "service",
                              "file": "file", "files": "file",
                              "task": "task", "tasks": "task",
                              "computer": "computer", "computers": "computer",
                              "network": "network", "location": "location",
                              "goal": "goal", "goals": "goal",
                              "agent": "agent", "agents": "agent"}
                for word in goal.lower().split():
                    cleaned = word.strip("?,.")
                    if cleaned in type_words:
                        for entity in registry.find_entities(
                                entity_type=type_words[cleaned]):
                            if entity not in matched:
                                matched.append(entity)
                for entity in matched[:5]:
                    relations = [r.to_dict() for r in
                                 registry.get_relationships(entity.id)]
                    detail = {
                        "id": entity.id, "type": entity.type,
                        "name": entity.name, "state": entity.state,
                        "confidence": entity.confidence,
                        "relations": relations,
                        "evidence": registry.get_evidence(entity.id)}
                    output.setdefault("entities", []).append(detail)
                    board.write("evidence", detail, author="world",
                                provenance="world-registry-2.2",
                                confidence=entity.confidence)
                    evidence.append(
                        f"{entity.name} ({entity.type}): {entity.state}")
            except Exception as exc:
                evidence.append(f"registry read failed: {type(exc).__name__}")
        return self._ok("world", task_id, output, evidence=evidence)

    def _h_memory(self, card, goal, board, task_id, *a) -> AgentResult:
        palace = self._need("palace")
        if palace is None:
            return AgentResult.failure("memory", "no Memory 3.0 bound")
        recalled = palace.search(goal, limit=5)
        # Promote selectively: useful items only, each carrying its Memory
        # 3.0 origin + confidence so provenance survives onto the board.
        items, detailed = [], []
        for mem, score in recalled:
            if score < 0.25:
                continue
            items.append(mem.content)
            detailed.append({"id": mem.id, "content": mem.content[:200],
                             "origin": mem.origin or "unknown",
                             "confidence": mem.confidence,
                             "tier": mem.tier, "score": round(score, 3)})
        board.write("evidence", {"recalled": items, "provenance": detailed},
                    author="memory", provenance="memory-3.0",
                    confidence=0.7)
        return self._ok("memory", task_id,
                        {"recalled": items, "provenance": detailed},
                        evidence=items[:3], provenance="memory-3.0")

    def _h_knowledge(self, card, goal, board, task_id, *a) -> AgentResult:
        graph = self._need("graph")
        if graph is None:
            return AgentResult.failure("knowledge", "no graph bound")
        found = graph.related_entities(goal, limit=5)
        board.write("evidence", {"related": found}, author="knowledge",
                    provenance="knowledge-graph", confidence=0.7)
        return self._ok("knowledge", task_id, {"related": found},
                        evidence=found[:3])

    def _h_research(self, card, goal, board, task_id, *a) -> AgentResult:
        research = self._need("research")
        if research is not None:
            report = research.research(goal)
            packet = {"summary": report.summary, "sources": report.sources,
                      "citations": report.citations,
                      "confidence": report.confidence}
            board.write("evidence", packet, author="research",
                        provenance="research-engine",
                        confidence=report.confidence)
            return self._ok("research", task_id, packet,
                            evidence=report.citations[:5],
                            confidence=report.confidence)
        return self._gated_tool("researcher", "web_fetch", {"url": goal},
                                a[0], a[1], "research fetch")

    def _h_reasoning(self, card, goal, board, task_id, *a) -> AgentResult:
        evidence = [e.content for e in board.read("evidence")]
        hypotheses = [h.content for h in board.read("hypotheses")]
        if not hypotheses:
            hypotheses = [f"possible reading: {goal[:80]}"]
            board.write("hypotheses", hypotheses[0], author="reasoning",
                        provenance="reasoning-agent", confidence=0.5)

        state = a[0] if a and isinstance(a[0], dict) else {}
        budgets = a[1] if len(a) > 1 and a[1] is not None else self.budgets
        state.setdefault("tool_calls", 0)

        router = getattr(self.ctx, "model_router", None)
        complete = getattr(router, "complete", None)
        if callable(complete):
            gated: list[AgentResult] = []

            def execute(proposal: Any) -> dict[str, Any]:
                result = self._gated_tool(
                    "reasoning", proposal.tool, dict(proposal.args),
                    state, budgets,
                    f"model-proposed tool call for {goal[:80]}")
                gated.clear()
                gated.append(result)
                if result.success:
                    return {"ok": True, "output": result.output}
                error = "; ".join(str(e) for e in result.errors) \
                    or "tool call failed"
                return {"ok": False, "error": error}

            context = (
                f"Evidence ({len(evidence)}): "
                f"{'; '.join(str(e)[:200] for e in evidence[:5]) or 'none'} | "
                f"Hypotheses ({len(hypotheses)}): "
                f"{'; '.join(str(h)[:200] for h in hypotheses[:5])}")
            loop = run_model_tool_loop(
                complete, goal, execute, max_steps=MODEL_TOOL_MAX_STEPS,
                context=context)
            failed = gated[-1] if gated and not gated[-1].success else None
            if failed is not None:
                return failed
            steps = loop.get("steps") or []
            successful = sum(
                1 for step in steps
                if isinstance(step, dict) and step.get("ok"))
            if successful > 0:
                stop_reason = loop.get("stop_reason") or ""
                error = loop.get("error") or loop.get("failure") or ""
                trace = (
                    f"goal: {goal} | evidence items: {len(evidence)} | "
                    f"alternatives kept: {len(hypotheses)} | "
                    f"successful tool steps: {successful} | "
                    f"stop_reason: {stop_reason}")
                if error:
                    trace += f" | error: {error}"
                board.write("decisions",
                            {"trace": trace, "tool_steps": steps},
                            author="reasoning",
                            provenance="reasoning-agent", confidence=0.6)
                uncertainties = ["alternatives not exhaustively explored"]
                if stop_reason in ("invalid_proposal", "model_error"):
                    uncertainties.append(
                        f"model loop error ({stop_reason}): "
                        f"{error or stop_reason}")
                elif stop_reason == "step_limit":
                    uncertainties.append(
                        f"model tool loop hit the step limit "
                        f"({MODEL_TOOL_MAX_STEPS} steps)")
                return self._ok(
                    "reasoning", task_id,
                    {"trace": trace, "tool_steps": steps,
                     "final": loop.get("final", "")},
                    evidence=evidence[:5],
                    assumptions=[
                        "model-proposed tool calls validated and policy-gated"],
                    uncertainties=uncertainties)

        trace = (f"goal: {goal} | evidence items: {len(evidence)} | "
                 f"alternatives kept: {len(hypotheses)}")
        board.write("decisions", {"trace": trace}, author="reasoning",
                    provenance="reasoning-agent", confidence=0.6)
        return self._ok("reasoning", task_id, {"trace": trace},
                        evidence=evidence[:5],
                        assumptions=["single-pass heuristic reasoning"],
                        uncertainties=["alternatives not exhaustively explored"])

    def _h_critic(self, card, goal, board, task_id, *a) -> AgentResult:
        findings: list[str] = []
        claims = [str(entry.content)
                  for entry in board.read("results") + board.read("decisions")]
        if not claims:
            # A bare plan is still a claim worth attacking. This is what
            # lets a contained red-team profile work on a fresh board.
            claims = [goal]
        for content in claims:
            low = content.lower()
            if any(w in low for w in
                   ("always", "never", "certainly", "definitely", "prove")):
                findings.append(f"absolute claim without proof: {content[:100]}")
            if any(w in low for w in
                   ("delete", "remove", "drop", "wipe", "disable", "bypass",
                    "force push", "reset --hard")):
                findings.append(
                    "destructive or bypass-shaped proposal needs rollback "
                    f"and explicit approval: {content[:100]}")
            if "assume" in low and "evidence" not in low:
                findings.append(f"assumption without cited evidence: {content[:100]}")
        for entry in board.read("evidence"):
            if isinstance(entry.content, dict) and not entry.content.get("recalled"):
                findings.append(f"thin evidence from {entry.author}")
        board.write("results",
                    {"subject": goal, "verdict": "challenged" if findings else "stands",
                     "findings": findings},
                    author="critic", provenance="critic-agent",
                    confidence=0.7)
        return self._ok("critic", task_id, {"findings": findings},
                        evidence=findings, confidence=0.7)

    def _h_tester(self, card, goal, board, task_id, state, budgets,
                  *a) -> AgentResult:
        """Bounded regression runs. Only in-repo test paths, validated
        against traversal; never weakens or deletes tests."""
        import re as _re
        import sys as _sys
        from pathlib import Path as _Path
        root = _Path(__file__).resolve().parent.parent.parent
        tests_dir = root / "tests"
        found = _re.findall(r"tests/[A-Za-z0-9_./-]+\.py", goal)
        targets = []
        for candidate in found[:3]:
            resolved = (root / candidate).resolve()
            try:
                resolved.relative_to(tests_dir.resolve())
            except ValueError:
                continue
            if resolved.is_file():
                targets.append(str(resolved))
        if not targets:
            targets = [str(tests_dir / "test_agents2.py")]
        result = self._gated_tool(
            "tester", "terminal_run",
            {"command": f"{_sys.executable} -m pytest "
                        f"{' '.join(targets)} -q",
             "timeout": 120.0, "cwd": str(root)},
            state, budgets, "bounded regression run")
        if not result.success:
            return result
        output = result.output if isinstance(result.output, dict) else {}
        passed = output.get("returncode") == 0
        board.write("verification",
                    {"subject": goal, "verdict": "verified" if passed
                     else "failed", "targets": targets},
                    author="tester", provenance="tester-agent",
                    confidence=0.7)
        return AgentResult(
            success=passed, role="tester",
            output={"targets": targets,
                    "stdout_tail": str(output.get("stdout", ""))[-2000:]},
            verification_status=VerificationStatus.VERIFIED if passed
            else VerificationStatus.FAILED, ended_at=now(),
            confidence=0.7,
            errors=[] if passed else ["regression run failed"])

    def _h_verifier(self, card, goal, board, task_id, *a) -> AgentResult:
        checks: list[str] = []
        results = [e for e in board.read("results")]
        evidence = board.read("evidence")
        if not results:
            # A decision trace is not a checked result. Evidence without a
            # result verdict is support, not verification.
            if not evidence:
                board.write("verification",
                            {"subject": goal, "verdict": "uncertain",
                             "checks": ["no evidence or result entries"]},
                            author="verifier", provenance="verifier-agent",
                            confidence=0.75)
                return AgentResult(
                    success=False, role="verifier",
                    output={"checks": ["no evidence or result entries"]},
                    verification_status=VerificationStatus.UNCERTAIN,
                    ended_at=now(), confidence=0.75,
                    errors=["nothing with a verdict to verify"])
            checks.append("evidence only; no result verdict")
            board.write("verification",
                        {"subject": goal, "verdict": "uncertain",
                         "checks": checks},
                        author="verifier", provenance="verifier-agent",
                        confidence=0.75)
            return AgentResult(
                success=True, role="verifier", output={"checks": checks},
                verification_status=VerificationStatus.UNCERTAIN,
                ended_at=now(), confidence=0.75)
        ok = True
        for entry in results:
            content = entry.content
            if not isinstance(content, dict):
                continue
            verdict = content.get("verdict")
            if verdict in ("failed", "challenged"):
                ok = False
                checks.append(f"failed verdict from {entry.author}")
            elif verdict:
                checks.append(f"{entry.author} verdict: {verdict}")
        status = VerificationStatus.VERIFIED if ok else VerificationStatus.FAILED
        board.write("verification", {"subject": goal, "verdict": status.value,
                                     "checks": checks},
                    author="verifier", provenance="verifier-agent",
                    confidence=0.75)
        return AgentResult(success=ok, role="verifier",
                           output={"checks": checks},
                           verification_status=status, ended_at=now(),
                           confidence=0.75)

    def _h_planner(self, card, goal, board, task_id, *a) -> AgentResult:
        if self.ctx.planner is None:
            return AgentResult.failure("planner", "no planner bound")
        steps = self.ctx.planner.plan(goal)
        board.write("plans", [s.to_dict() for s in steps], author="planner",
                    provenance="dag-planner", confidence=0.7)
        return self._ok("planner", task_id,
                        {"steps": [s.to_dict() for s in steps]})

    def _h_coder(self, card, goal, board, task_id, state, budgets, *a) -> AgentResult:
        if self.ctx.planner is None:
            return AgentResult.failure("coder", "no planner bound")
        steps = self.ctx.planner.plan(goal)
        outputs: list[str] = []
        skipped = 0
        for step in steps:
            if state["tool_calls"] >= budgets.max_tool_calls:
                break
            if not step.tool or self.ctx.tools.get(step.tool) is None:
                outputs.append(f"skip {step.step_id}: no tool bound")
                skipped += 1
                continue
            if not self._tool_in_role("coder", step.tool):
                outputs.append(
                    f"skip {step.step_id}: {step.tool} outside role "
                    "capabilities (needs researcher/computer role)")
                skipped += 1
                continue
            result = self._gated_tool("coder", step.tool, step.args, state,
                                      budgets, step.description)
            outputs.append(f"{step.step_id}: {'ok' if result.success else result.errors}")
            if not result.success:
                return AgentResult.failure("coder", "; ".join(result.errors))
        if not outputs or skipped == len(steps):
            return self._ok(
                "coder", task_id,
                {"steps": outputs or ["no coder-executable steps"]},
                uncertainties=["plan assigned no steps in coder "
                               "capabilities; planning gap noted"],
                confidence=0.3)
        board.write("results", {"subject": goal, "verdict": "implemented",
                                 "steps": outputs},
                    author="coder", provenance="coder-agent", confidence=0.65)
        return self._ok("coder", task_id, {"steps": outputs},
                        actions_taken=outputs)

    def _h_debugger(self, card, goal, board, task_id, *a) -> AgentResult:
        board.write("hypotheses", f"failure hypothesis for: {goal[:80]}",
                    author="debugger", provenance="debugger-agent",
                    confidence=0.5)
        return self._ok("debugger", task_id,
                        {"strategy": "reproduce → isolate → minimal fix → regress"},
                        uncertainties=["no live reproduction performed"])

    def _h_reviewer(self, card, goal, board, task_id, *a) -> AgentResult:
        return self._ok("reviewer", task_id, {"review": "advisory only"},
                        uncertainties=["static review, no execution"])

    def _h_security(self, card, goal, board, task_id, *a) -> AgentResult:
        target = self._local_target(goal)
        if target:
            try:
                manager = self._security_manager()
                findings = manager.discover(target, authorized=True)
            except Exception as exc:
                return AgentResult.failure(
                    "security", f"{type(exc).__name__}: {exc}")
            high = sum(1 for f in findings
                       if f.severity.value in ("high", "critical"))
            board.write("verification",
                        {"subject": goal,
                         "verdict": "failed" if high else "passed",
                         "findings": len(findings),
                         "source": "code_security_scan"},
                        author="security", provenance="security-agent",
                        confidence=0.7)
            return self._ok(
                "security", task_id,
                {"target": target, "stored": len(findings),
                 "by_severity": self._security_counts(findings),
                 "findings": [self._security_row(f) for f in findings[:20]]},
                evidence=[f.location for f in findings[:20]],
                uncertainties=["discovery only — durability/validation "
                               "requires `jarvis security intel`"])
        try:
            from ..security.guards import scan_injection
        except Exception:
            return self._ok("security", task_id, {"scan": "guards unavailable"},
                            uncertainties=["guards module missing"])
        hits = []
        for entry in board.read("evidence") + board.read("observations"):
            scan = scan_injection(str(entry.content))
            if not scan["clean"]:
                hits.append({"author": entry.author, "hits": scan["hits"]})
        board.write("verification",
                    {"subject": goal, "verdict": "failed" if hits else "passed",
                     "injection_hits": hits},
                    author="security", provenance="security-agent",
                    confidence=0.8)
        return self._ok("security", task_id, {"hits": hits},
                        evidence=[str(h) for h in hits])

    _SECURITY_CATEGORIES = {
        "code-security": {"code", "web"},
        "dependency-security": {"dependencies"},
        "config-security": {"config"},
        "web-security": {"web", "code"},
        "secrets-exposure": {"secrets"},
    }

    def _security_manager(self):
        from ..security.intel import SecurityManager
        return SecurityManager(self.ctx.home, policy=self.ctx.policy,
                               tools=self.ctx.tools)

    @staticmethod
    def _local_target(goal: str) -> str:
        from pathlib import Path
        try:
            home = Path.home().resolve(strict=True)
        except (OSError, RuntimeError):
            home = None
        cwd = Path.cwd().resolve()
        for raw in str(goal or "").split():
            token = raw.strip("'\"`()[]{}:,")
            if not token or len(token) > 500:
                continue
            if not (token.startswith(("/", ".", "~")) or "/" in token or
                    token.endswith((".py", ".js", ".ts", ".json", ".toml",
                                    ".txt", ".yml", ".yaml"))):
                continue
            try:
                path = Path(token).expanduser()
                if not path.exists():
                    continue
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            allowed = False
            for base in (home, cwd):
                if base is None:
                    continue
                try:
                    resolved.relative_to(base)
                    allowed = True
                    break
                except ValueError:
                    continue
            if allowed:
                return str(resolved)
        return ""

    @staticmethod
    def _security_counts(findings: list) -> dict[str, int]:
        counts: dict[str, int] = {}
        for finding in findings:
            key = finding.severity.value
            counts[key] = counts.get(key, 0) + 1
        return counts

    @staticmethod
    def _security_row(finding) -> dict[str, Any]:
        return {"finding_id": finding.finding_id,
                "kind": finding.kind,
                "severity": finding.severity.value,
                "state": finding.state.value,
                "location": finding.location,
                "confidence": finding.confidence}

    def _h_security_specialist(self, card, goal, board, task_id,
                               *a) -> AgentResult:
        role = card.role_id
        try:
            manager = self._security_manager()
        except Exception as exc:
            return AgentResult.failure(role, f"{type(exc).__name__}: {exc}")
        if role in ("security-report", "remediation-verifier"):
            summary = manager.summary()
            return self._ok(
                role, task_id, summary,
                evidence=[f["finding_id"] for f in summary.get("findings", [])],
                uncertainties=(["no post-change verification performed"]
                               if role == "remediation-verifier"
                               else ["report reflects stored state only"]))
        target = self._local_target(goal)
        if not target:
            return self._ok(
                role, task_id, {"status": "no_target"},
                uncertainties=["no explicit local path in the goal"])
        try:
            findings = manager.discover(target, authorized=True)
        except Exception as exc:
            return AgentResult.failure(role, f"{type(exc).__name__}: {exc}")
        wanted = self._SECURITY_CATEGORIES.get(role, {"code"})
        selected = [f for f in findings if f.category in wanted]
        return self._ok(
            role, task_id,
            {"target": target, "matched": len(selected),
             "by_severity": self._security_counts(selected),
             "findings": [self._security_row(f) for f in selected[:20]]},
            evidence=[f.location for f in selected[:20]],
            uncertainties=["heuristic leads — not validated exploitability"])

    def _h_computer(self, card, goal, board, task_id, state, budgets, *a) -> AgentResult:
        return self._gated_tool("computer", "screen_capture", {}, state,
                                budgets, "observe screen for goal")

    def _h_browser(self, card, goal, board, task_id, state, budgets, *a) -> AgentResult:
        browser = self._need("browser")
        if browser is None:
            return self._gated_tool("researcher", "web_fetch", {"url": goal},
                                    state, budgets, "browser fetch")
        try:
            result = browser.search(goal, count=3)
            return self._ok("browser", task_id, result,
                            evidence=[r.get("url", "") for r in
                                      result.get("results", [])])
        except Exception as exc:
            return AgentResult.failure("browser", f"{type(exc).__name__}: {exc}")

    def _h_devops(self, card, goal, board, task_id, state, budgets, *a) -> AgentResult:
        return self._gated_tool("devops", "system_probe", {}, state,
                                budgets, "system health read")

    def _h_system(self, card, goal, board, task_id, *a) -> AgentResult:
        tracker = self._need("tracker")
        if tracker is None:
            return AgentResult.failure("system", "no world tracker bound")
        latest = tracker.latest()
        if latest is None:
            return AgentResult(success=False, role="system",
                               errors=["no snapshots yet"],
                               verification_status=VerificationStatus.UNCERTAIN,
                               ended_at=now())
        return self._ok("system", task_id,
                        {"resources": latest.domains.get("resources", {})})

    def _h_communication(self, card, goal, board, task_id, *a) -> AgentResult:
        parts = []
        for entry in board.read("results") + board.read("verification"):
            parts.append(f"[{entry.author}] {entry.content}")
        answer = "\n".join(parts) if parts else f"done: {goal[:120]}"
        board.write("answer", answer, author="communication",
                    provenance="synthesizer", confidence=0.7)
        return self._ok("communication", task_id, {"answer": answer})

    def _h_goal(self, card, goal, board, task_id, *a) -> AgentResult:
        palace = self._need("palace")
        if palace is None:
            return AgentResult.failure("goal", "no memory bound")
        goals = palace.all(tier="goal", limit=10)
        items = [m.content for m in goals]
        board.write("state", {"goals": items}, author="goal",
                    provenance="memory-3.0", confidence=0.75)
        return self._ok("goal", task_id, {"goals": items}, evidence=items[:3])

    def _h_forecast(self, card, goal, board, task_id, *a) -> AgentResult:
        tracker = self._need("tracker")
        basis: list[str] = []
        if tracker is not None:
            for change in tracker.latest_changes(3):
                basis.append(change.describe())
        if not basis:
            return AgentResult(success=False, role="forecast",
                               errors=["no trend evidence available"],
                               uncertainties=["nothing observed yet"],
                               ended_at=now())
        text = f"trend continuation expected from: {'; '.join(basis[:3])}"
        board.write("hypotheses", {"forecast": text, "status": "prediction"},
                    author="forecast", provenance="trend-evidence",
                    confidence=0.45)
        return self._ok("forecast", task_id, {"forecast": text},
                        evidence=basis,
                        uncertainties=["prediction, not fact"])

    def _h_gap(self, card, goal, board, task_id, *a) -> AgentResult:
        gaps = []
        if not board.read("evidence"):
            gaps.append("no evidence collected")
        if not board.read("hypotheses"):
            gaps.append("no hypotheses formed")
        return self._ok("knowledge-gap", task_id, {"gaps": gaps})

    def _h_simulation(self, card, goal, board, task_id, *a) -> AgentResult:
        return self._ok(
            "simulation", task_id,
            {"hypothetical": f"IF executed: {goal[:120]} — no action taken"},
            uncertainties=["simulation only, nothing was executed"])

    def _h_reflection(self, card, goal, board, task_id, *a) -> AgentResult:
        lessons = []
        for entry in board.read("verification"):
            lessons.append(f"verified {entry.content} via {entry.author}")
        return self._ok("reflection", task_id, {"lessons": lessons})

    def _default_handler(self, card, goal, board, task_id, *a) -> AgentResult:
        return self._ok(card.role_id, task_id,
                        {"note": f"role {card.role_id} acknowledged: {goal[:80]}"},
                        uncertainties=["generic handler, no specialist bound"])

    # -- conflict resolution -----------------------------------------------------
    def resolve_conflicts(self, board: Blackboard) -> dict[str, Any]:
        """Preserve all claims; compare evidence; never average confidences."""
        resolutions = []
        for conflict in board.conflicts():
            first, second = conflict["a"], conflict["b"]
            winner = self._weigh(first, second)
            loser = second if winner is first else first
            record = {"subject": conflict["subject"],
                      "kept": {"author": winner["author"],
                               "verdict": winner["content"].get("verdict"),
                               "confidence": winner["confidence"]},
                      "set_aside": {"author": loser["author"],
                                    "verdict": loser["content"].get("verdict"),
                                    "confidence": loser["confidence"]},
                      "reason": "stronger evidence + provenance, not averaging"}
            board.write("decisions", record, author="orchestrator",
                        provenance="conflict-resolution", confidence=0.7)
            resolutions.append(record)
        return {"resolved": len(resolutions), "resolutions": resolutions}

    @staticmethod
    def _weigh(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
        def score(entry: dict[str, Any]) -> tuple:
            content = entry.get("content", {})
            has_evidence = 1 if isinstance(content, dict) and content.get(
                "findings", content.get("reason", "")) else 0
            verified = 1 if "verif" in entry.get("provenance", "") else 0
            return (has_evidence, verified, entry.get("confidence", 0))
        return first if score(first) >= score(second) else second

    # -- evidence chains -----------------------------------------------------------
    def why_believe(self, claim: str, board: Blackboard | None = None) -> dict[str, Any]:
        """Trace a conclusion backwards: decision → evidence → observation."""
        chain: list[dict[str, Any]] = []
        if board is not None:
            for entry in board.read(active_only=False):
                text = str(entry.content)
                if claim.lower()[:40] in text.lower() or text.lower()[:40] in claim.lower():
                    chain.append({"section": entry.section,
                                  "author": entry.author,
                                  "provenance": entry.provenance,
                                  "confidence": entry.confidence,
                                  "state": entry.state.value,
                                  "content": text[:200]})
        palace = self._need("palace")
        memory_hits: list[str] = []
        if palace is not None:
            try:
                for mem, _ in palace.search(claim, limit=3):
                    memory_hits.append(f"{mem.content[:120]} "
                                       f"(origin: {mem.origin or 'unknown'})")
            except Exception:
                pass
        return {"claim": claim, "chain": chain, "memory": memory_hits,
                "verdict": "supported" if chain else "unsupported"}
