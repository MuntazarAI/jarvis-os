"""DotManager — lifecycle, persistence, event routing, recovery.

The manager never executes tools and never bypasses the Orchestrator or
PolicyEngine. It owns Dot state transitions, durable checkpoints, and
matching relevant events to subscribed Dots.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from ..core.types import TaskState, new_id, now
from .computer import DotComputer
from .model import (
    DOT_SCHEMA_VERSION,
    Dot,
    DotStatus,
    InvalidTransition,
)
from .space import Space

TERMINAL_STATES = frozenset(
    {DotStatus.COMPLETED, DotStatus.FAILED, DotStatus.STOPPED})
ACTIVE_STATES = frozenset(
    {DotStatus.RUNNING, DotStatus.WAITING})


@dataclass
class DotDependencies:
    """Live subsystems injected by the loop. All optional except tasks."""

    tasks: Any = None
    palace: Any = None
    world_registry: Any = None
    triggers: Any = None
    store: Any = None  # JsonFileWorldStore-like: save(dict)/load() -> dict
    policy: Any = None
    internet: Any = None  # InternetAccess for controlled outbound requests
    skills: Any = None    # SkillRegistry for agent skill learning/evolution


def _scrub(value: Any) -> Any:
    """Remove secret-looking material before persistence."""
    if isinstance(value, dict):
        scrubbed: dict[Any, Any] = {}
        for key, item in cast(dict[Any, Any], value).items():
            if not isinstance(key, str):
                scrubbed[key] = _scrub(item)
                continue
            lowered = key.lower()
            if ("password" not in lowered
                    and "secret" not in lowered
                    and "token" not in lowered
                    and "credential" not in lowered):
                scrubbed[key] = _scrub(item)
        return scrubbed
    if isinstance(value, list):
        return [_scrub(v) for v in cast(list[Any], value)]
    # Content length is bounded at input time, not by rewriting what was
    # stored: a silently truncated goal comes back as the real goal.
    return value


class DotManager:
    """Central Dot lifecycle owner. No threads, no polling, no execution."""

    def __init__(self, deps: DotDependencies | None = None) -> None:
        from .schedule import DotSchedule
        self.deps = deps or DotDependencies()
        self.dots: dict[str, Dot] = {}
        self.schedules: dict[str, DotSchedule] = {}
        # (dot_id, fingerprint) pairs already routed and not yet consumed.
        self._pending: dict[str, str] = {}
        if self.deps.store is not None:
            self.load()

    # -- persistence ---------------------------------------------------
    def persist(self) -> None:
        if self.deps.store is None:
            return
        self.deps.store.save({
            "schema_version": DOT_SCHEMA_VERSION,
            "saved_at": now(),
            "dots": {dot_id: _scrub(dot.to_dict())
                     for dot_id, dot in self.dots.items()},
            "schedules": {sid: _scrub(sched.to_dict())
                          for sid, sched in self.schedules.items()},
        })

    def load(self) -> int:
        if self.deps.store is None:
            return 0
        try:
            data = self.deps.store.load()
        except Exception:
            return 0
        if not isinstance(data, dict):
            return 0
        data = cast(dict[str, Any], data)
        from .schedule import DotSchedule
        count = 0
        dots_data = cast(dict[str, dict[str, Any]],
                         data.get("dots") or {})
        for dot_id, raw in dots_data.items():
            try:
                dot = Dot.from_dict(raw)
            except Exception:
                continue  # corrupt entry skipped, rest recover
            dot.dot_id = dot_id
            self.dots[dot_id] = dot
            count += 1
        schedules_data = cast(dict[str, dict[str, Any]],
                              data.get("schedules") or {})
        for sid, raw in schedules_data.items():
            try:
                sched = DotSchedule.from_dict(raw)
            except Exception:
                continue
            sched.schedule_id = sid
            self.schedules[sid] = sched
        return count

    # -- schedules ---------------------------------------------------
    def create_schedule(self, dot_id: str, kind: str,
                        config: dict[str, Any] | None = None,
                        timezone: str = "UTC", reason: str = "",
                        cooldown_s: float = 300.0,
                        max_activations: int = 0) -> Any:
        """Create + validate a wake schedule for an existing Dot."""
        from .schedule import DotSchedule, compute_next, validate_schedule
        if dot_id not in self.dots:
            raise KeyError(f"unknown dot: {dot_id}")
        checked = validate_schedule(kind, dict(config or {}), timezone)
        sched = DotSchedule(
            dot_id=dot_id, kind=checked["kind"], config=checked["config"],
            timezone=checked["timezone"], reason=reason,
            cooldown_s=cooldown_s, max_activations=max_activations)
        if kind in ("one-time", "interval", "daily", "weekly"):
            sched.next_run = compute_next(
                sched.kind, sched.config, sched.timezone, now(),
                created_at=sched.created_at)
            if sched.next_run is None:
                raise ValueError(
                    "schedule would never fire (one-time time is in the past?)")
        self.schedules[sched.schedule_id] = sched
        self.persist()
        return sched

    def get_schedule(self, schedule_id: str) -> Any | None:
        return self.schedules.get(schedule_id)

    def list_schedules(self, dot_id: str = "") -> list[Any]:
        scheds = self.schedules.values()
        if dot_id:
            scheds = [s for s in scheds if s.dot_id == dot_id]
        return sorted(scheds, key=lambda s: s.created_at)

    def enable_schedule(self, schedule_id: str) -> Any:
        sched = self._require_schedule(schedule_id)
        sched.enabled = True
        sched.updated_at = now()
        self.persist()
        return sched

    def disable_schedule(self, schedule_id: str) -> Any:
        sched = self._require_schedule(schedule_id)
        sched.enabled = False
        sched.updated_at = now()
        self.persist()
        return sched

    def delete_schedule(self, schedule_id: str) -> bool:
        if schedule_id not in self.schedules:
            return False
        del self.schedules[schedule_id]
        self.persist()
        return True

    def _require_schedule(self, schedule_id: str) -> Any:
        sched = self.schedules.get(schedule_id)
        if sched is None:
            raise KeyError(f"unknown schedule: {schedule_id}")
        return sched

    # -- Spaces (OpenDots: workspaces for Dot documents) ------------------

    def create_space(self, name: str, description: str = "",
                     owner_dot_id: str = "") -> Space:
        """Create a Space (workspace) for Dot documents.

        OpenDots-inspired: a Space is a home for working documents.
        Dots appear in navigation and can be granted access to multiple
        Spaces. Each Dot has a default Space for saving pages.
        """
        space = Space(name=name, description=description,
                      owner_dot_id=owner_dot_id)
        if not hasattr(self, '_spaces'):
            self._spaces: dict[str, Space] = {}
        self._spaces[space.space_id] = space
        self.persist()
        return space

    def get_space(self, space_id: str) -> Space | None:
        return getattr(self, '_spaces', {}).get(space_id)

    def list_spaces(self) -> list[Space]:
        return list(getattr(self, '_spaces', {}).values())

    def add_dot_to_space(self, space_id: str, dot_id: str) -> bool:
        """Add a Dot to a Space (grant access)."""
        space = self.get_space(space_id)
        dot = self.get(dot_id)
        if space is None or dot is None:
            return False
        if dot_id not in space.member_dot_ids:
            space.member_dot_ids.append(dot_id)
        if not dot.space_id:
            dot.space_id = space_id
        dot.updated_at = now()
        self.persist()
        return True

    def remove_dot_from_space(self, space_id: str, dot_id: str) -> bool:
        """Remove a Dot from a Space."""
        space = self.get_space(space_id)
        if space is None:
            return False
        if dot_id in space.member_dot_ids:
            space.member_dot_ids.remove(dot_id)
        dot = self.get(dot_id)
        if dot and dot.space_id == space_id:
            dot.space_id = ""
            dot.updated_at = now()
        self.persist()
        return True

    def set_default_dot_for_space(self, space_id: str, dot_id: str) -> bool:
        """Set the default Dot for a Space."""
        space = self.get_space(space_id)
        if space is None:
            return False
        space.default_dot_id = dot_id
        space.updated_at = now()
        self.persist()
        return True

    # -- Computers (OpenDots: each Dot can have its own computer) ----------

    def create_computer(self, dot_id: str, name: str = "",
                        description: str = "",
                        os: str = "linux", arch: str = "x86_64",
                        max_memory_mb: int = 2048,
                        max_cpu_cores: float = 2.0,
                        max_disk_gb: int = 20,
                        network_enabled: bool = False,
                        allowed_domains: list[str] | None = None,
                        allowed_tools: list[str] | None = None) -> DotComputer:
        """Create a computer environment for a Dot.

        OpenDots-inspired: each Dot can have its own computer using
        OpenBot-style containers. The computer provides an isolated
        execution environment with bounded tool access.
        """
        computer = DotComputer(
            dot_id=dot_id, name=name, description=description,
            os=os, arch=arch,
            max_memory_mb=max_memory_mb,
            max_cpu_cores=max_cpu_cores,
            max_disk_gb=max_disk_gb,
            network_enabled=network_enabled,
            allowed_domains=list(allowed_domains or []),
            allowed_tools=list(allowed_tools or []),
        )
        if not hasattr(self, '_computers'):
            self._computers: dict[str, DotComputer] = {}
        self._computers[computer.computer_id] = computer

        # Link computer to Dot
        dot = self.get(dot_id)
        if dot:
            dot.computer_id = computer.computer_id
            dot.updated_at = now()
        self.persist()
        return computer

    def get_computer(self, computer_id: str) -> DotComputer | None:
        return getattr(self, '_computers', {}).get(computer_id)

    def get_computer_for_dot(self, dot_id: str) -> DotComputer | None:
        """Get the computer assigned to a Dot."""
        dot = self.get(dot_id)
        if dot and dot.computer_id:
            return self.get_computer(dot.computer_id)
        return None

    def list_computers(self) -> list[DotComputer]:
        return list(getattr(self, '_computers', {}).values())

    def update_computer(self, computer_id: str,
                        **kwargs: Any) -> DotComputer | None:
        """Update computer configuration."""
        computer = self.get_computer(computer_id)
        if computer is None:
            return None
        for key, value in kwargs.items():
            if hasattr(computer, key):
                setattr(computer, key, value)
        computer.updated_at = now()
        self.persist()
        return computer

    def delete_computer(self, computer_id: str) -> bool:
        """Delete a computer and unlink from its Dot."""
        computer = self.get_computer(computer_id)
        if computer is None:
            return False
        dot = self.get(computer.dot_id)
        if dot and dot.computer_id == computer_id:
            dot.computer_id = ""
            dot.updated_at = now()
        del self._computers[computer_id]
        self.persist()
        return True

    # -- Ask → Browse → Approve → Save (OpenDots human-in-the-loop) ------

    def request_approval(self, dot_id: str, action: str,
                         args: dict[str, Any] | None = None,
                         reason: str = "") -> str:
        """Request human approval for a Dot action.

        OpenDots-inspired: Ask → Browse → Approve → Save workflow.
        A human review card appears, then the approved action becomes
        an editable action. The dot cannot execute the action until
        approved.
        """
        dot = self.get(dot_id)
        if dot is None:
            raise KeyError(f"unknown dot: {dot_id}")
        if not dot.ask_before_act and action not in dot.require_approval_for:
            return "auto-approved"  # No approval needed

        if not hasattr(self, '_approval_requests'):
            self._approval_requests: dict[str, dict[str, Any]] = {}

        request_id = f"approval-{new_id('appr')}"
        self._approval_requests[request_id] = {
            "request_id": request_id,
            "dot_id": dot_id,
            "dot_name": dot.name,
            "action": action,
            "args": args or {},
            "reason": reason,
            "status": "pending",  # pending, approved, denied
            "created_at": now(),
            "decided_at": None,
            "decided_by": None,
        }
        self.persist()
        return request_id

    def approve_request(self, request_id: str, decided_by: str = "user") -> bool:
        """Approve a pending approval request."""
        if not hasattr(self, '_approval_requests'):
            return False
        req = self._approval_requests.get(request_id)
        if req is None or req["status"] != "pending":
            return False
        req["status"] = "approved"
        req["decided_by"] = decided_by
        req["decided_at"] = now()
        self.persist()
        return True

    def deny_request(self, request_id: str, decided_by: str = "user") -> bool:
        """Deny a pending approval request."""
        if not hasattr(self, '_approval_requests'):
            return False
        req = self._approval_requests.get(request_id)
        if req is None or req["status"] != "pending":
            return False
        req["status"] = "denied"
        req["decided_by"] = decided_by
        req["decided_at"] = now()
        self.persist()
        return True

    def get_approval_request(self, request_id: str) -> dict[str, Any] | None:
        """Get a pending approval request."""
        if not hasattr(self, '_approval_requests'):
            return None
        return self._approval_requests.get(request_id)

    def list_approval_requests(self,
                               status: str | None = None) -> list[dict[str, Any]]:
        """List approval requests, optionally filtered by status."""
        if not hasattr(self, '_approval_requests'):
            return []
        reqs = list(self._approval_requests.values())
        if status:
            reqs = [r for r in reqs if r["status"] == status]
        return sorted(reqs, key=lambda r: r["created_at"], reverse=True)

    def requires_approval(self, dot_id: str, action: str) -> bool:
        """Check if an action requires approval for this Dot."""
        dot = self.get(dot_id)
        if dot is None:
            return False
        if dot.ask_before_act:
            return True
        return action in dot.require_approval_for

    # -- lifecycle -----------------------------------------------------
    def create(self, name: str, goal: str, role: str = "general",
               description: str = "", priority: int = 5,
               workspace: dict[str, Any] | None = None,
               tools: list[str] | None = None,
               permitted_tools: list[str] | None = None,
               skills: list[str] | None = None,
               permissions: list[str] | None = None,
               trigger_subscriptions: list[str] | None = None,
               instructions: str = "",
               computer_id: str = "",
               computer_config: dict[str, Any] | None = None,
               space_id: str = "",
               ask_before_act: bool = False,
               require_approval_for: list[str] | None = None) -> Dot:
        dot = Dot(
            name=name, description=description, role=role, goal=goal,
            instructions=instructions,
            priority=priority, workspace=dict(workspace or {}),
            tools=list(tools or []),
            permitted_tools=list(permitted_tools or []),
            skills=list(skills or []),
            permissions=list(permissions or []),
            trigger_subscriptions=list(trigger_subscriptions or []),
            computer_id=computer_id,
            computer_config=dict(computer_config or {}),
            space_id=space_id,
            ask_before_act=ask_before_act,
            require_approval_for=list(require_approval_for or []),
        )
        self.dots[dot.dot_id] = dot
        dot.transition(DotStatus.READY)
        self._mirror_world(dot, "created")
        self.persist()
        return dot

    def get(self, dot_id: str) -> Dot | None:
        return self.dots.get(dot_id)

    def list(self) -> list[Dot]:
        return sorted(self.dots.values(),
                      key=lambda d: (-d.priority, d.created_at))

    def inspect(self, dot_id: str) -> dict[str, Any] | None:
        dot = self.dots.get(dot_id)
        if dot is None:
            return None
        data = dot.to_dict()
        data["effective_task_states"] = self._task_states(dot)
        return data

    def start(self, dot_id: str, reason: str = "") -> Dot:
        dot = self._require(dot_id)
        if dot.status == DotStatus.CREATED:
            dot.transition(DotStatus.READY)
        if dot.status in (DotStatus.READY, DotStatus.PAUSED):
            target = DotStatus.RUNNING
        elif dot.status in (DotStatus.WAITING, DotStatus.BLOCKED):
            target = DotStatus.RUNNING
        else:
            raise InvalidTransition(
                f"dot {dot_id} in {dot.status.value} cannot start; "
                f"use recover() for terminal states")
        task = self._ensure_task(dot, reason)
        dot.transition(target)
        dot.metadata["last_start_reason"] = reason
        dot.metadata["active_task_id"] = task.task_id if task else ""
        self._mirror_world(dot, "started")
        self.persist()
        return dot

    def pause(self, dot_id: str) -> Dot:
        dot = self._require(dot_id)
        dot.transition(DotStatus.PAUSED)
        self._pause_tasks(dot)
        self.persist()
        return dot

    def resume(self, dot_id: str, reason: str = "") -> Dot:
        dot = self._require(dot_id)
        if dot.status == DotStatus.PAUSED:
            dot.transition(DotStatus.RUNNING)
        elif dot.status in (DotStatus.READY, DotStatus.WAITING,
                            DotStatus.BLOCKED):
            dot.transition(DotStatus.RUNNING)
        else:
            raise InvalidTransition(
                f"dot {dot_id} in {dot.status.value} cannot resume")
        self._resume_tasks(dot)
        dot.metadata["last_start_reason"] = reason
        self.persist()
        return dot

    def stop(self, dot_id: str, reason: str = "") -> Dot:
        dot = self._require(dot_id)
        if dot.status not in TERMINAL_STATES:
            dot.transition(DotStatus.STOPPED)
        self._cancel_tasks(dot)
        if reason:
            dot.failures.append(f"stopped: {reason}")
        self._mirror_world(dot, "stopped")
        self.persist()
        return dot

    def recover(self, dot_id: str, reason: str = "") -> Dot:
        """Restart a terminal/blocked Dot in a fresh cycle.

        Archives the previous run into metadata, keeps failures visible,
        preserves the checkpoint as last_checkpoint. Never rewrites history.
        """
        dot = self._require(dot_id)
        if dot.status not in TERMINAL_STATES and dot.status != DotStatus.BLOCKED:
            if not self._is_stale(dot):
                raise InvalidTransition(
                    f"dot {dot_id} in {dot.status.value} needs no recovery; "
                    f"use pause/resume instead")
        past: dict[str, Any] = {
            "status": dot.status.value,
            "progress": dot.progress,
            "failures": list(dot.failures),
            "checkpoint": dot.checkpoint,
            "at": now(),
            "reason": reason,
        }
        dot.metadata.setdefault("past_runs", []).append(_scrub(past))
        dot.failures.clear()
        dot.progress = 0.0
        dot.task_ids = []
        # Fresh cycle from terminal state.
        dot.status = DotStatus.READY
        dot.updated_at = now()
        dot.metadata["recovered_at"] = now()
        dot.metadata["recovery_reason"] = reason
        self._mirror_world(dot, "recovered")
        self.persist()
        return dot

    # -- event routing -------------------------------------------------
    def route_event(self, event: dict[str, Any]) -> list[str]:
        """Match a proactive/normalized event to subscribed Dots.

        Returns dot_ids with a newly queued activation. Dedupe: a Dot that
        is already RUNNING/WAITING, or already has this fingerprint pending,
        does not get a duplicate activation. Events themselves are never
        consumed or deleted.
        """
        etype = str(event.get("type", ""))
        entity = str(event.get("entity", ""))
        summary = str(event.get("summary", ""))
        fingerprint = f"{etype}|{entity}|{summary[:80]}"
        matched: list[str] = []
        for dot in self.dots.values():
            if dot.status in TERMINAL_STATES:
                continue
            if not self._subscribed(dot, etype, entity, summary):
                continue
            key = f"{dot.dot_id}|{fingerprint}"
            if dot.status in ACTIVE_STATES or key in self._pending:
                continue  # already working or already queued: no duplicate
            self._pending[key] = dot.dot_id
            dot.metadata["pending_activation"] = {
                "fingerprint": fingerprint, "event": _scrub(event),
                "at": now()}
            matched.append(dot.dot_id)
        if matched:
            self.persist()
        return matched

    def consume_pending(self, dot_id: str, fingerprint: str) -> bool:
        return self._pending.pop(f"{dot_id}|{fingerprint}", None) is not None

    def mark_pending(self, dot_id: str, fingerprint: str) -> bool:
        """Queue one pending activation marker. False if already queued."""
        key = f"{dot_id}|{fingerprint}"
        if key in self._pending:
            return False
        self._pending[key] = dot_id
        return True

    def pending(self, dot_id: str) -> list[str]:
        """Fingerprints queued for this Dot, oldest first."""
        prefix = f"{dot_id}|"
        return [key[len(prefix):] for key in self._pending
                if key.startswith(prefix)]

    @staticmethod
    def _subscribed(dot: Dot, etype: str, entity: str, summary: str) -> bool:
        if not dot.trigger_subscriptions:
            return False
        haystack = f"{etype} {entity} {summary}".lower()
        return any(sub.lower() in haystack
                   for sub in dot.trigger_subscriptions if sub)

    # -- tasks ---------------------------------------------------------
    def _require(self, dot_id: str) -> Dot:
        dot = self.dots.get(dot_id)
        if dot is None:
            raise KeyError(f"unknown dot: {dot_id}")
        return dot

    def _is_stale(self, dot: Dot) -> bool:
        """An active-status Dot with no live tasks died mid-run (crash,
        kill, restart). That staleness is precisely what recovery heals."""
        if dot.status not in ACTIVE_STATES:
            return False
        tasks = self.deps.tasks
        if tasks is None:
            return True
        for task_id in dot.task_ids:
            task = tasks.tasks.get(task_id)
            if task is not None and task.state not in (
                    TaskState.COMPLETED, TaskState.FAILED,
                    TaskState.CANCELLED):
                return False
        return True

    def _ensure_task(self, dot: Dot, reason: str = ""):
        """Reuse a live owned task, else create one. Never duplicates."""
        tasks = self.deps.tasks
        if tasks is None:
            return None
        for task_id in dot.task_ids:
            task = tasks.tasks.get(task_id)
            if task is not None and task.state not in (
                    TaskState.COMPLETED, TaskState.FAILED,
                    TaskState.CANCELLED):
                return task
        task = tasks.register(dot.goal or dot.name,
                              priority=dot.priority)
        dot.task_ids.append(task.task_id)
        if reason:
            task.history.append({"event": f"dot-owned: {reason}", "at": now()})
        self._mirror_task(dot, task.task_id)
        return task

    def _task_states(self, dot: Dot) -> dict[str, str]:
        tasks = self.deps.tasks
        if tasks is None:
            return {}
        out: dict[str, str] = {}
        for task_id in dot.task_ids:
            task = tasks.tasks.get(task_id)
            if task is not None:
                out[task_id] = task.state.value
        return out

    def _pause_tasks(self, dot: Dot) -> None:
        tasks = self.deps.tasks
        if tasks is None:
            return
        for task_id in dot.task_ids:
            try:
                tasks.pause(task_id)
            except Exception:
                continue

    def _resume_tasks(self, dot: Dot) -> None:
        tasks = self.deps.tasks
        if tasks is None:
            return
        for task_id in dot.task_ids:
            try:
                tasks.resume(task_id)
            except Exception:
                continue

    def _cancel_tasks(self, dot: Dot) -> None:
        tasks = self.deps.tasks
        if tasks is None:
            return
        for task_id in dot.task_ids:
            try:
                tasks.cancel(task_id)
            except Exception:
                continue

    # -- world mirror --------------------------------------------------
    def _mirror_world(self, dot: Dot, event: str) -> None:
        registry = self.deps.world_registry
        if registry is None:
            return
        try:
            entity, _ = registry.upsert_entity(
                "agent", f"dot:{dot.name}",
                state={"status": dot.status.value, "progress": dot.progress},
                provenance={"observer": "dot-manager", "source": "dots",
                            "event": event},
                confidence=0.9, entity_id=f"agent:dot-{dot.dot_id[:8]}")
            for task_id in dot.task_ids[-3:]:
                try:
                    task_entity, _ = registry.upsert_entity(
                        "task", task_id,
                        provenance={"observer": "dot-manager",
                                    "source": "dots"},
                        confidence=0.7)
                    registry.relate(
                        entity.id, "owns", task_entity.id,
                        provenance={"source": "dots"})
                except Exception:
                    continue
        except Exception:
            pass

    def _mirror_task(self, dot: Dot, task_id: str) -> None:
        registry = self.deps.world_registry
        if registry is None:
            return
        try:
            dot_entity, _ = registry.upsert_entity(
                "agent", f"dot:{dot.name}",
                provenance={"observer": "dot-manager", "source": "dots"},
                confidence=0.9,
                entity_id=f"agent:dot-{dot.dot_id[:8]}")
            task_entity, _ = registry.upsert_entity(
                "task", task_id,
                provenance={"observer": "dot-manager", "source": "dots"},
                confidence=0.7)
            registry.relate(dot_entity.id, "owns", task_entity.id,
                            provenance={"source": "dots"})
        except Exception:
            pass
