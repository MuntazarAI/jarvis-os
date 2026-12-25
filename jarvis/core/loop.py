"""Master Cognitive Loop: World → Perception → … → Event Store → Next Cycle."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from ..agents.agents import Supervisor
from ..agents.stark import init_internet_access, init_skill_registry
from ..cognition.cognition import AttentionController, ExecutiveFunction, Perception, Reflector, Understander
from ..cognition.dialogue import NON_ACTING, DialogueAct, DialogueContext, DialogueRouter
from ..cognition.mentalist import MentalistMode
from ..core.config import JarvisConfig
from ..core.logging import get_module_logger, trace_operation
from ..core.types import ActionPlan, CognitiveReport, Confidence, Observation, RiskLevel, TaskState, now
from ..events.store import Event, EventBus, EventStore
from ..inference.analysis import Claim
from ..inference.evidence import EvidenceEngine
from ..inference.hypothesis import HypothesisEngine, HypothesisLab
from ..inference.reasoning import AbductiveReasoner, DeductiveReasoner, InductiveReasoner, MetaReasoner, RedTeamReasoner
from ..memory.consolidation import MemoryConsolidator
from ..memory.graph import KnowledgeGraph, extract_entities
from ..memory.palace import MemoryPalace
from ..models.models import ModelRouter, SelfModel, default_registry as default_models
from ..policy.policy import PolicyEngine
from ..tasks.engine import TaskEngine, TriggerEngine
from ..tools.tools import ToolRegistry, default_registry as default_tools
from ..world.model import WorldModel
from ..world.state import StateTracker

log = get_module_logger(__name__)

#: Who JARVIS is when it talks to the model. Kept here so every path
#: (chat, voice, platform) gets the same voice and the same honesty.
JARVIS_PERSONA = (
    "You are JARVIS, a personal AI assistant. Be direct, calm and honest. "
    "Use the conversation so far to understand what the person means. "
    "Keep answers short unless detail is asked for. If you are unsure, say "
    "so plainly instead of guessing, and never claim an action you did not "
    "take. You are speaking to one person, in private."
)

#: How many prior turns the model sees. Bounded on purpose: a long
#: conversation must not grow the prompt without limit.
PROMPT_HISTORY_TURNS = 12

#: Hard cap on the characters of history put in one prompt.
PROMPT_HISTORY_CHARS = 6000

#: Minimum vector similarity for a memory with no shared topic token to
#: still count as relevant. Real embeddings reach this for paraphrases;
#: the hash fallback rarely does without literal word overlap, which is
#: the intended behaviour for offline homes.
SEMANTIC_MATCH_FLOOR = 0.62

#: A model answer claiming one of these verbs in the first person, when
#: no tool ran this cycle, gets an honesty note appended. Deliberately
#: narrow: false positives only add a truthful note.
CLAIM_PATTERN = re.compile(
    # Unambiguous by construction: one optional auxiliary, then exactly
    # one \s+ (no adjacent \s* around an optional group, so no
    # polynomial backtracking on long runs of spaces — CodeQL).
    r"\bI(?:\s+(?:have|will|just|did)|'(?:ve|ll))?\s+"
    r"(?:ran|run|create[ds]?|delet(?:ed|e)|schedul(?:ed|e)|install(?:ed|e)|"
    r"sen(?:t|d)|wrote|write|commit(?:ted)?|push(?:ed)?|start(?:ed)?|"
    r"stop(?:ped)?|cancel(?:led|ed|l)?|open(?:ed)?|clos(?:ed|e)|fix(?:ed)?|"
    r"deploy(?:ed)?|updat(?:ed|e)|remov(?:ed|e)|renam(?:ed|e)|mov(?:ed|e)|"
    r"buil(?:t|d)|compil(?:ed|e)|merg(?:ed|e)|restart(?:ed)?|launch(?:ed)?|"
    r"execut(?:ed|e)|reboot(?:ed)?|finish(?:ed)?|complet(?:ed|e)|"
    r"saved|save|fil(?:ed|e)|made|make)\b",
    re.I)


@dataclass
class CycleResult:
    cycle: int
    input_text: str
    response: str
    intent: str
    confidence: Confidence = Confidence.UNKNOWN
    actions_taken: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    hypotheses: list[str] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)
    risk_max: float = 0.0
    blocked: bool = False
    duration: float = 0.0
    report: CognitiveReport | None = None
    verification: str = "UNKNOWN"
    learned: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "cycle": self.cycle, "input": self.input_text, "response": self.response,
            "intent": self.intent, "confidence": self.confidence.value,
            "actions_taken": self.actions_taken, "tools_used": self.tools_used,
            "hypotheses": self.hypotheses, "unknowns": self.unknowns,
            "risk_max": self.risk_max, "blocked": self.blocked,
            "duration": round(self.duration, 3),
            "verification": self.verification, "learned": self.learned,
        }


class Jarvis:
    """The assembled system. Owns every subsystem and runs the loop."""

    def __init__(self, config: JarvisConfig | None = None,
                 home: str | None = None,
                 quiet: bool = False) -> None:
        self.config = config or JarvisConfig()
        if home:
            from pathlib import Path
            self.config.paths.home = Path(home)
        self.config.ensure_dirs()
        # Configure structured logging
        from ..core.logging import configure_logging
        from pathlib import Path
        log_file = Path(self.config.paths.home) / self.config.logging.log_dir / "jarvis.log"
        # --quiet disables console logging (file logging still works if enabled)
        console_enabled = self.config.logging.console_enabled and not quiet
        configure_logging(
            level=getattr(logging, self.config.logging.level.upper(), logging.INFO),
            json_format=self.config.logging.json_format,
            log_file=log_file if self.config.logging.file_enabled else None,
            console=console_enabled,
        )
        log.info("Jarvis initialized", home=str(self.config.paths.home))
        # persistence
        db_path = str(self.config.paths.resolve("home") / self.config.paths.db)
        self.events = EventStore(
            str(self.config.paths.resolve("home") / self.config.paths.events))
        self.bus = EventBus(self.events)
        self.palace = MemoryPalace(db_path, config=self.config,
                                   embedder=self._memory_embedder())
        self.graph = KnowledgeGraph(db_path)
        # cognition
        self.perception = Perception()
        self.understander = Understander()
        self.dialogue = DialogueRouter()
        self.attention = AttentionController(budget=self.config.cognitive.attention_budget)
        self.executive = ExecutiveFunction()
        self.reflector = Reflector()
        self.meta = MetaReasoner()
        self.mentalist = MentalistMode()
        # inference (loop-local engines; mentalist keeps its own)
        self.evidence = EvidenceEngine()
        self.hypotheses = HypothesisEngine(limit=self.config.cognitive.hypothesis_limit)
        # world / models / policy / tools / agents / tasks
        self.world = WorldModel()
        self.state = StateTracker()
        from ..world.registry import JsonFileWorldStore, WorldRegistry
        self.world_store = JsonFileWorldStore(
            str(self.config.paths.resolve("home") / "world.json"))
        self.world_registry = WorldRegistry()
        self.world_registry.load(self.world_store)
        from ..spatial.palace import SpatialMemoryPalace
        self.spatial = SpatialMemoryPalace(
            str(self.config.paths.resolve("home") / "spatial.json"),
            world_registry=self.world_registry, memory_palace=self.palace)
        from ..geospatial.application import GodsEyeApplication
        from ..geospatial.gods_eye import GodsEyeBridge
        self.gods_eye_app = GodsEyeApplication(home=self.config.paths.home)
        self.gods_eye = GodsEyeBridge(
            str(self.config.paths.resolve("home") / "gods-eye-observations.json"),
            world_registry=self.world_registry, spatial=self.spatial)
        from ..geospatial.live import LiveConfig, LiveIntelligenceService
        self.live_eye = LiveIntelligenceService(
            self.config.paths.home, config=LiveConfig(),
            bridge=self.gods_eye, world_registry=self.world_registry,
            spatial=self.spatial)
        from ..proactive.engine import ProactiveEngine
        self.proactive = ProactiveEngine(
            home=str(self.config.paths.resolve("home")))
        self.proactive.attach(self.bus)
        from ..notify.notifications import (
            DesktopBackend, LogBackend, Notifier)
        home_dir = str(self.config.paths.resolve("home"))
        self.notifier = Notifier(
            backends=[LogBackend(f"{home_dir}/notifications.jsonl"),
                      DesktopBackend()])
        self.proactive.set_notifier(self.notifier)
        self.models = default_models(self.config)
        self.router = ModelRouter(self.models, self.config)
        from ..policy.policy import POLICY_GRANTS_FILENAME
        self.policy = PolicyEngine(
            self.config,
            grant_store_path=str(
                self.config.paths.resolve("home")
                / POLICY_GRANTS_FILENAME))
        # Controlled internet access + skill evolution (both PolicyEngine-gated)
        self.internet = init_internet_access(self.policy)
        self.skills = init_skill_registry(self.policy)
        self.tools: ToolRegistry = default_tools()
        try:
            from ..computer.computer import ComputerController, computer_tools
            self.computer = ComputerController()
            for tool in computer_tools(self.computer):
                try:
                    self.tools.register(tool)
                except ValueError:
                    pass
        except Exception:
            self.computer = None
        self.supervisor = Supervisor(on_step=self._execute_step)
        self.orchestrator = self._build_orchestrator()
        self.tasks = TaskEngine()
        self.triggers = TriggerEngine()
        from ..cognition.beliefs import BeliefStore
        from ..cognition.learning import LearningEngine
        self.beliefs = BeliefStore(self.config.paths.home)
        self.learner = LearningEngine(self.beliefs)
        from ..dots.manager import DotDependencies, DotManager
        from ..world.registry import JsonFileWorldStore as DotStore
        self.dot_store = DotStore(
            str(self.config.paths.resolve("home") / "dots.json"))
        self.dots = DotManager(DotDependencies(
            tasks=self.tasks, palace=self.palace,
            world_registry=self.world_registry, triggers=self.triggers,
            store=self.dot_store, policy=self.policy,
            internet=self.internet, skills=self.skills))
        from ..missions.manager import MissionDependencies, MissionManager
        from ..world.registry import JsonFileWorldStore as MissionStore
        self.mission_store = MissionStore(
            str(self.config.paths.resolve("home") / "missions.json"))
        self.missions = MissionManager(MissionDependencies(
            tasks=self.tasks, dots=self.dots, palace=self.palace,
            world_registry=self.world_registry, triggers=self.triggers,
            store=self.mission_store, policy=self.policy,
            bus=self.bus, internet=self.internet, skills=self.skills))
        from ..device.fabric import DeviceFabric
        self.device_fabric = DeviceFabric(
            self.config.paths.home, config=self.config.device_fabric,
            policy=self.policy, world_registry=self.world_registry,
            spatial=self.spatial)
        # Late-bound live-intelligence subsystem hooks: observe-only wiring.
        # Live sync never auto-promotes, auto-executes, or auto-approves —
        # those stay explicit caller actions via LiveIntelligenceService.
        try:
            self.live_eye.proactive = self.proactive
            self.live_eye.dots = self.dots
            self.live_eye.missions = self.missions
            self.live_eye.palace = self.palace
        except AttributeError:
            pass
        # Late-bound device-fabric hooks: routing stays PolicyEngine-gated,
        # trust stays an explicit human decision; nothing auto-executes.
        try:
            self.device_fabric.proactive = self.proactive
            self.device_fabric.dots = self.dots
            self.device_fabric.missions = self.missions
            self.device_fabric.palace = self.palace
            self.device_fabric.bus = self.bus
        except AttributeError:
            pass
        self.self_model = SelfModel(permissions=["fs.read", "exec.eval"])
        for perm in ("fs.read", "exec.eval", "desktop.screenshot",
                     "desktop.windows", "clipboard.read",
                     "desktop.accessibility"):
            self.policy.grant("jarvis", perm)
        for perm in ("fs.read", "fs.write", "exec", "exec.eval", "vcs.read",
                     "net.fetch", "plan"):
            self.policy.grant("coder", perm)
            self.policy.grant("computer", perm)
        for perm in ("desktop.screenshot", "desktop.windows", "clipboard.read",
                     "desktop.accessibility"):
            self.policy.grant("computer", perm)
        # clipboard write + input stay approval-gated: no standing grants.
        # bookkeeping
        self.cycle = 0
        self._consolidate_every = self.config.memory.consolidate_every_cycles
        self._wire_bus()

    # -- bus ---------------------------------------------------------------
    def _wire_bus(self) -> None:
        self.bus.subscribe("cycle.*", lambda e: None, name="noop")
        self.bus.subscribe("tool.*", self._on_tool_event, name="tool-log")
        self.bus.subscribe("task.*", self._on_task_event, name="task-log")

    def _on_tool_event(self, event: Event) -> None:
        self.world.record_event(f"tool {event.type}: {event.payload.get('tool', '')}",
                                source="tool", confidence=0.9)

    def _on_task_event(self, event: Event) -> None:
        self.world.record_event(f"task {event.type}", source="task", confidence=0.9)

    # -- tool execution with policy gate --------------------------------------
    def _execute_step(self, step: Any, agent: Any) -> dict[str, Any]:
        """Runs one planned step through policy → tool → reflection."""
        tool_name = getattr(step, "tool", "")
        if not tool_name or not self.tools.get(tool_name):
            return {"ok": True, "note": f"step '{step.step_id}' needs no tool"}
        # Permissions come from the TOOL spec (what the action needs),
        # checked against the AGENT's grants (what the actor holds).
        # Using the agent's own permissions here would make the check vacuous.
        tool = self.tools.get(tool_name)
        needed = list(tool.spec.required_permissions) if tool else []
        plan = ActionPlan(action=f"{tool_name} {step.description}".strip(),
                          args=getattr(step, "args", {}),
                          required_permissions=needed,
                          risk=tool.spec.risk if tool else RiskLevel.LOW,
                          expected_duration=5.0,
                          verification_conditions=[getattr(step, "verification", "")])
        decision = self.policy.evaluate(agent.name, plan)
        self.bus.publish(Event(type="tool.gated",
                               payload={"tool": tool_name, "risk": decision.risk,
                                        "allow": decision.allow}))
        if not decision.allow:
            return {"ok": False, "error": f"blocked by policy: {decision.reasons}"}
        if decision.requires_approval:
            token = self.policy.request_approval(agent.name, plan, decision)
            return {"ok": False, "error": f"needs approval (token {token})"}
        result = self.tools.call(tool_name, **plan.args)
        self.bus.publish(Event(type="tool.called",
                               payload={"tool": tool_name, "ok": result.ok}))
        issues = self.reflector.self_check(str(result.output))
        return {"ok": result.ok, "output": result.output, "error": result.error,
                "issues": issues}

    # -- the loop ---------------------------------------------------------------
    def cycle_once(self, text: str, source: str = "user",
                   session_id: str = "",
                   history: list[dict[str, str]] | None = None) -> CycleResult:
        started = now()
        self.cycle += 1
        corr = f"cycle-{self.cycle}"
        # Durable telemetry must never carry credential shapes. The
        # working text stays intact for reasoning; only persisted
        # copies are scrubbed (high-precision spans only).
        from ..perception.contract import redact_secret_spans
        stored_input, _ = redact_secret_spans(text[:200])
        self.bus.publish(Event(type="cycle.started", payload={"input": stored_input},
                               correlation_id=corr))
        log.info("Cycle started", cycle=self.cycle, correlation_id=corr, source=source)

        # 1. perception
        obs = self.perception.perceive_text(text, source=source)
        self.world.observe(obs)

        # 2. attention (fresh budget every cycle; last cycle's use is logged)
        self.attention.reset()
        noticed = self.attention.attend(
            [{"id": obs.observation_id, "text": text, "priority": 0.8}])
        if not noticed:
            return self._finish(text, "Noted, but I am at attention capacity. "
                                     "Please repeat if this is urgent.",
                                intent="deferred", started=started, corr=corr)

        # 3. understanding
        understanding = self.understander.understand(
            text, {"mode": self.config.policy.proactivity})
        for name in extract_entities(text)[:8]:
            self.graph.upsert_node(name, attributes={"seen_in_cycle": self.cycle})

        # 3b. dialogue routing + context resolution (Conversational Intel 2.0).
        # Resolves pronouns, refines coarse intents, and short-circuits
        # clarification / cancellation / capability responses.
        route = self.dialogue.route(
            text, understanding.intent, self._dialogue_context())
        reason_text = route.resolved_text or text
        special = self._handle_special_act(route, text, started, corr)
        if special is not None:
            return special

        # 4. memory retrieval — facts and episodes first; raw
        # conversation turns only as a fallback so chatter never
        # outranks knowledge. A relevance floor keeps irrelevant recalls
        # (e.g. episode echoes) out of knowledge answers entirely.
        recalled = self.palace.search(text, limit=self.config.cognitive.memory_budget)
        mem_context = self._relevant_recall(text, recalled)
        # The model must see the conversation, not just the last line.
        # An explicit history (a caller with its own transcript) wins;
        # otherwise read this conversation from memory.
        prompt_history = (list(history) if history is not None
                          else self._prompt_history(session_id))

        # 5. reasoning → hypotheses
        self.hypotheses.propose(
            f"user wants: {understanding.intent}/{route.act.value} — "
            f"{reason_text[:80]}", prior=understanding.intent_confidence)
        alternatives = [f"alternative reading {i}: {reason_text[:40]}"
                        for i in range(1, 3)]
        for alt in alternatives:
            self.hypotheses.propose(alt, prior=0.25)

        # 6. risk + policy pre-check for tool-like intents
        risk_max = 0.0
        blocked = False
        response, actions, tools_used = self._respond(
            reason_text, understanding.intent, mem_context,
            history=prompt_history)
        if understanding.intent == "command" or understanding.task_hints:
            assessment = self.policy.risk.assess(reason_text)
            risk_max = assessment.risk
            if not assessment.allow:
                blocked = True
                response = ("I cannot do that: "
                            + "; ".join(assessment.reasons))
            elif assessment.requires_approval:
                response = ("That needs your approval first "
                            f"(risk {assessment.risk:.2f}): "
                            + "; ".join(assessment.reasons))

        # 7. act (simple commands run through one supervised task).
        # Skip when a daily-driver workflow already answered: _respond
        # marks those actions daily_*/error_explained.
        handled = any(a in ("daily_status", "daily_continue",
                               "daily_changes", "daily_tests", "daily_repo",
                               "daily_preference", "daily_decision",
                               "daily_memory", "identified", "greeted",
                               "conversed",
                               "error_explained") for a in actions)
        # NON_ACTING dialogue acts never reach tool execution, even when
        # the coarse classifier said "command" (e.g. a question misread).
        # Tool history length is captured so verification can tell which
        # tool results belong to this cycle.
        tool_calls_before = len(self.tools.history)
        # The budget is per cycle, not per process: a long-lived JARVIS
        # must not stop being able to act after 24 lifetime tool calls.
        used_this_cycle = len(self.tools.history) - tool_calls_before
        if (understanding.intent == "command" and not blocked
                and not assessment.requires_approval and not handled
                and route.act not in NON_ACTING
                and used_this_cycle < self.config.cognitive.tool_budget):
            actions, tools_used = self._act(reason_text, actions, tools_used)
            response += self._summarize_actions(actions)

        # 8. verify + reflect
        issues = self.reflector.self_check(response)
        if issues and "empty output" in issues:
            response = "I processed that but have nothing to report yet."

        # 8b. evaluate outcome + selective learning (bounded,
        # privacy-respecting: private experiences are never learned).
        verification, learned = self._evaluate_cycle(
            corr, actions, tools_used, tool_calls_before)

        # 8c. honesty guard: the model must not claim actions nothing
        # performed. Deterministic regex, appends a truthful note (never
        # a silent rewrite), and is fail-open: a guard failure never
        # breaks the cycle.
        try:
            ran_now = len(self.tools.history) - tool_calls_before
            response = self._honesty_note(response, tools_ran=ran_now > 0)
        except Exception:
            pass

        # 9. learn: store episode + conversation.
        # Episodes record what HAPPENED (input + outcome), not the full
        # response blob — verbose echoes pollute future recall summaries.
        # A caller session (e.g. a voice session spanning turns) links
        # conversation rows; otherwise the cycle correlation does.
        conv_session = session_id or corr
        from ..perception.contract import redact_secret_spans as _redact
        stored_user, _ = _redact(text)
        stored_response, _ = _redact(response)
        self.palace.store_conversation("user", stored_user, session_id=conv_session, room="Home")
        self.palace.store_conversation("jarvis", stored_response, session_id=conv_session, room="Home")
        outcome = "; ".join(actions[:2]) if actions else response[:120]
        stored_outcome, _ = _redact(outcome)
        stored_summary, _ = _redact(text[:120])
        self.palace.store_episode(
            f"{understanding.intent}: {stored_summary} → {stored_outcome[:160]}",
            room="Experiences", importance=0.4, kind="trace",
            related_entities=extract_entities(text)[:6],
            metadata={"correlation": corr, "confidence": understanding.intent_confidence,
                        "session_id": session_id},
        )

        # 10. world + event store + consolidation schedule
        # World Model 2.0: cheap state capture every cycle. Fully isolated:
        # a state failure must never break the cognitive cycle.
        try:
            fresh = self.state.capture(self.world, source=f"cycle-{self.cycle}")
            new_changes = [c for c in self.state.changes
                           if c.timestamp >= fresh.timestamp]
            for change in new_changes[:5]:
                self.world.record_event(f"world change: {change.describe()}",
                                        source="world-2.0",
                                        confidence=change.confidence)
        except Exception:  # noqa: BLE001 — state tracking is advisory
            pass
        self.world.record_event(f"cycle {self.cycle} completed", source="jarvis",
                                confidence=0.9)
        self.bus.publish(Event(type="cycle.completed",
                               payload={"intent": understanding.intent},
                               correlation_id=corr))
        if self.cycle % self._consolidate_every == 0:
            MemoryConsolidator(self.palace, self.config).run()

        unknowns = [u for u in
                    (understanding.task_hints or []) if u not in ("research",)]
        cycle_hypotheses = [h.claim for h in self.hypotheses._record().ranked()[:3]]
        # Close this cycle's hypotheses so the next cycle starts clean.
        # Full history is preserved in engine.history.
        for hyp in list(self.hypotheses.active.values()):
            self.hypotheses.resolve(hyp.hypothesis_id, status="closed-cycle")
        duration = now() - started
        log.info("Cycle completed", cycle=self.cycle, correlation_id=corr,
                 intent=understanding.intent, duration_ms=round(duration * 1000, 2),
                 actions=actions, tools=tools_used, risk_max=risk_max, blocked=blocked)
        result = CycleResult(
            cycle=self.cycle, input_text=text, response=response,
            intent=understanding.intent,
            confidence=Confidence.from_score(understanding.intent_confidence),
            actions_taken=actions, tools_used=tools_used,
            hypotheses=cycle_hypotheses,
            unknowns=unknowns, risk_max=risk_max, blocked=blocked,
            duration=duration,
            verification=verification, learned=learned,
            report=self.mentalist.report(unknowns=unknowns,
                                         next_test="none pending"),
        )
        return result

    #: Question words carry no topical signal, so overlap is computed on the
    #: topic words only. Without this, "what is the capital of France?" would
    #: "match" any stored fact that happens to contain "is" or "the".
    STOPWORDS = frozenset({
        "what", "when", "where", "which", "who", "whom", "whose", "why", "how",
        "is", "are", "was", "were", "do", "does", "did", "can", "could", "will",
        "would", "should", "shall", "may", "might", "must", "the", "a", "an",
        "of", "to", "in", "on", "at", "for", "with", "and", "or", "but", "if",
        "then", "that", "this", "these", "those", "it", "its", "me", "my", "i",
        "you", "your", "about", "tell", "know", "do", "please", "there", "here",
    })

    def _relevant_recall(self, text: str,
                         recalled: list[tuple[Any, float]]) -> list[str]:
        """Return memory text only when the query genuinely matches.

        Three guards: a score floor, a shared non-stopword topic token,
        and — for real embeddings — a high vector similarity, so a match
        phrased in different words still gets through. Stopwords are
        stripped from both sides so grammatical filler cannot create a
        false match.
        """
        from ..memory.palace import cosine, tokenize
        query_words = {t for t in tokenize(text) if t not in self.STOPWORDS}
        if not query_words:
            return []
        qvec: list[float] | None = None
        qtag = ""
        scored: list[tuple[float, str]] = []
        for memory, score in recalled:
            if memory.tier == "conversation":
                continue
            if memory.tier == "episodic" or \
                    getattr(memory, "kind", "") == "trace":
                # An episode or a cycle trace records what happened
                # ("question: X -> answered"). It is an audit record,
                # never the answer to a question. Facts the operator
                # gave live in the semantic tier.
                continue
            overlap = query_words & {t for t in tokenize(memory.content)
                                     if t not in self.STOPWORDS}
            semantic_ok = False
            if not overlap and memory.vector:
                # Same-embedder vectors only; the query embedding is
                # cached by the palace (search already computed it).
                mem_tag = memory.embedder or f"hash{self.palace.dim}"
                if qvec is None:
                    qvec, qtag = self.palace.embed_query(text)
                if qtag and mem_tag == qtag:
                    semantic_ok = cosine(qvec, memory.vector) >= SEMANTIC_MATCH_FLOOR
            if (not overlap and not semantic_ok) or score < 0.25:
                continue
            scored.append((score, memory.content))
        if not scored:
            return []
        scored.sort(key=lambda pair: -pair[0])
        return [content for _, content in scored[:5]]

    def _open_tasks(self) -> list[Any]:
        """Tasks that could still be acted on or cancelled."""
        return [t for t in self.tasks.tasks.values()
                if t.state.value in ("queued", "planning", "running",
                                     "waiting", "verifying")]

    def _dialogue_context(self) -> "DialogueContext":
        recent = [m.content for m in
                  self.palace.all(tier="conversation", limit=4)]
        turns = [{"input": c} for c in recent]
        return DialogueRouter.build_context(
            recent_turns=turns,
            open_tasks=[t.goal for t in self._open_tasks()])

    def _handle_special_act(self, route: Any, text: str,
                            started: float, corr: str) -> Any:
        """Short-circuit clarification / cancellation / capability acts."""
        if route.act == DialogueAct.CLARIFICATION:
            return self._finish(
                text, "Could you clarify that? " + route.reason
                if route.reason != "empty input"
                else "I didn't catch anything — could you repeat that?",
                "clarification", started, corr)
        if route.act == DialogueAct.CANCELLATION:
            open_tasks = self._open_tasks()
            if len(open_tasks) == 1:
                task = open_tasks[0]
                self.tasks.cancel(task.task_id)
                return self._finish(text, f"Cancelled: {task.goal[:120]}",
                                    "cancellation", started, corr)
            if not open_tasks:
                return self._finish(text, "Acknowledged — nothing running "
                                          "to cancel.", "cancellation",
                                    started, corr)
            return self._finish(
                text, "Several tasks are open: "
                + "; ".join(t.goal[:60] for t in open_tasks[:3])
                + ". Which one should I cancel?", "cancellation",
                started, corr)
        if route.act == DialogueAct.CAPABILITY:
            return self._finish(text, self._capabilities(),
                                "capability", started, corr)
        return None

    @staticmethod
    def _capabilities() -> str:
        return ("I'm JARVIS. I can: remember things you tell me and recall "
                "them later; answer questions from memory or the local model; "
                "run calculations, tests and shell tasks; control this computer "
                "(screenshot, windows, clipboard, mouse/keyboard) with your "
                "approval; see through the camera and read screens; research "
                "the web with cited sources; track tasks and projects; and "
                "explain my reasoning on request. Dangerous actions always "
                "need your approval first.")

    def _respond(self, text: str, intent: str,
                 mem_context: list[str],
                 history: list[dict[str, str]] | None = None,
                 ) -> tuple[str, list[str], list[str]]:
        # Daily-driver requests win over generic answers whatever the intent.
        daily = self._daily(text)
        if daily is not None:
            return daily
        if intent == "greeting":
            return "Hello. How can I help?", ["greeted"], []
        if intent == "farewell":
            return "Goodbye.", [], []
        if intent == "confirmation":
            return "Acknowledged.", [], []
        if intent == "identity":
            return ("I'm JARVIS — your personal AI assistant running on this machine. "
                    "I remember what you tell me, answer questions, run tasks and tools "
                    "with your approval, and help with research, code and daily work. "
                    "What would you like to do?", ["identified"], [])
        if intent == "question":
            if not mem_context:
                world_answer = self._world_answer(text)
                if world_answer is not None:
                    return world_answer
            answer = self._ask_model(text, history=history,
                                     mem_context=mem_context)
            if answer is not None:
                # Grounded: the model saw the recalled facts and the
                # conversation; it answers from them or says it is unsure.
                actions = ["llm_answer"] + (["memory_used"]
                                            if mem_context else [])
                return (answer, actions, ["llm"])
            if mem_context:
                # Deterministic on purpose: with no model available the
                # answer still comes from recall, never from a live call.
                return (f"Based on what I remember: {mem_context[0][:300]}",
                        ["memory_recall"], [])
            return ("I don't have a verified answer yet. "
                    "Could you tell me more so I can look into it?",
                    ["gap_identified"], [])
        if intent == "command":
            return "Working on it.", ["planned"], []
        # Normal conversation: answer conversationally. Memory is consulted
        # for questions (above), never injected unprompted into chatter, and
        # nothing here writes facts — that needs an explicit remember command.
        answer = self._ask_model(text, history=history)
        if answer is not None:
            return (answer, ["conversed"], [])
        return ("Noted.", ["conversed"], [])

    def _evaluate_cycle(self, corr: str, actions: list[str],
                          tools_used: list[str],
                          tool_calls_before: int,
                          ) -> tuple[str, bool]:
        """Verify this cycle's tool results, evaluate the outcome, and
        selectively learn. Returns (verification, learned). Bounded and
        fail-open for learning (a learning failure never breaks the
        cycle); verification states are honest, never inflated."""
        from ..cognition.experience import Experience, OutcomeEvaluator
        cycle_results = self.tools.history[tool_calls_before:]
        if not cycle_results and not actions:
            verification = "UNKNOWN"
        elif cycle_results and all(r.ok for r in cycle_results):
            verification = "VERIFIED"
        elif cycle_results and any(not r.ok for r in cycle_results):
            verification = "FAILED"
        else:
            verification = "UNKNOWN"
        learned = False
        try:
            experience = Experience(
                cycle_id=corr, confidence=0.5,
                provenance={"cycle": corr,
                            "actions": list(actions)[:5]})
            evaluation = OutcomeEvaluator.evaluate(
                prediction_made=bool(self.hypotheses),
                action_ok=(None if verification == "UNKNOWN"
                           else verification == "VERIFIED"),
                verification=verification,
                evidence_count=len(cycle_results))
            report = self.learner.learn_from_outcome(
                experience, evaluation, by="cycle")
            learned = bool(getattr(report, "learned", False))
        except Exception:
            pass
        return verification, learned

    def _call_fixed_tool(self, tool_name: str, args: dict[str, Any],
                         actions: list[str], tools_used: list[str]):
        """Run one fixed ``_act`` tool through the same policy boundary.

        ``_act`` is reachable from user text (CLI, voice, conductor, API),
        so it must not call ``ToolRegistry.call`` directly. The tool's
        declared permissions/risk are checked against the ``jarvis`` actor
        before execution; sensitive paths and emergency stop fail closed.
        Returns ``None`` when policy denies or requires approval.
        """
        tool = self.tools.get(tool_name)
        if tool is None:
            actions.append(f"{tool_name} unavailable")
            return None
        plan = ActionPlan(
            action=tool_name,
            args=dict(args),
            required_permissions=list(tool.spec.required_permissions),
            risk=tool.spec.risk,
            expected_duration=float(tool.spec.timeout),
            verification_conditions=[])
        try:
            decision = self.policy.evaluate("jarvis", plan)
        except Exception as exc:
            actions.append(f"blocked by policy: {type(exc).__name__}")
            return None
        self.bus.publish(Event(type="tool.gated",
                               payload={"tool": tool_name,
                                        "risk": decision.risk,
                                        "allow": decision.allow}))
        if not decision.allow:
            actions.append("blocked by policy: "
                           + "; ".join(decision.reasons))
            return None
        if decision.requires_approval:
            token = self.policy.request_approval("jarvis", plan, decision)
            actions.append(f"needs approval (token {token})")
            return None
        tools_used.append(tool_name)
        return self.tools.call(tool_name, **args)

    def _act(self, text: str, actions: list[str],
             tools_used: list[str]) -> tuple[list[str], list[str]]:
        low = text.lower()
        if low.startswith("calculate ") or low.startswith("compute "):
            expr = text.split(" ", 1)[1]
            result = self._call_fixed_tool(
                "python_run", {"code": expr}, actions, tools_used)
            if result is not None:
                actions.append(f"calculated: {result.output or result.error}")
        elif "system" in low and ("status" in low or "health" in low or "check" in low):
            result = self._call_fixed_tool(
                "system_probe", {}, actions, tools_used)
            if result is not None and result.ok:
                out = result.output
                actions.append(f"system: cpu={out.get('cpu_count')} "
                               f"platform={out.get('platform', '')[:40]}")
            elif result is not None:
                actions.append(f"probe failed: {result.error}")
        elif low.startswith("remember "):
            fact = text[len("remember "):].strip()
            # "remember that I ..." → strip the filler so the fact is clean.
            if fact.lower().startswith("that "):
                fact = fact[len("that "):].strip()
            self.palace.store_fact(fact, room="Knowledge Library",
                                   source="user", importance=0.8)
            actions.append(f"stored fact: {fact[:80]}")
        elif low.startswith("list files") or low.startswith("list directory"):
            parts = text.split(" ", 2)
            path = parts[2] if len(parts) > 2 else "."
            result = self._call_fixed_tool(
                "filesystem_read", {"path": path}, actions, tools_used)
            if result is not None and result.ok and \
                    isinstance(result.output, dict):
                names = [e["name"] for e in result.output.get("entries", [])[:10]]
                actions.append(f"files in {path}: {', '.join(names)}")
            elif result is not None:
                actions.append(f"list failed: {result.error}")
        else:
            task = self.supervisor.submit(text)
            final = self.supervisor.run_task(task.task_id)
            actions.append(f"supervised task {final.state.value}")
        return actions, tools_used

    def _daily(self, text: str) -> tuple[str, list[str], list[str]] | None:
        """Daily-driver workflows. Intent-independent; None when no match."""
        low = text.lower()
        if "what am i working on" in low or "what was i doing" in low:
            from ..workflows.daily import what_am_i_working_on
            report = what_am_i_working_on(self)
            out = report["summary"][:400]
            if report["open_tasks"]:
                out += " Open: " + "; ".join(g for _, g in report["open_tasks"][:3])
            return out, ["daily_status"], []
        if low.startswith("continue") and ("project" in low or "work" in low):
            from ..workflows.daily import continue_project
            name = low.split("continue", 1)[1]
            for filler in ("my", "the", "project", "work", "on", "with"):
                name = name.replace(f" {filler} ", " ")
            report = continue_project(self, name.strip())
            bits = (report["recent_work"][:2] + report["decisions"][:2]
                    + [g for _, g in report["open_tasks"][:2]])
            return ("Continuing: " + " | ".join(bits[:4]) if bits
                    else "Nothing recorded on that yet.", ["daily_continue"], [])
        if "what changed" in low and ("yesterday" in low or "since" in low):
            from ..workflows.daily import what_changed_since
            report = what_changed_since(self, hours=30.0)
            items = report["memory_events"][:3] + report["world_events"][-2:]
            return ("Changes: " + " | ".join(items[:4]) if items
                    else "No changes recorded.", ["daily_changes"], [])
        for prefix, polarity in (("i prefer ", "like"), ("i like ", "like"),
                                   ("i dislike ", "dislike"), ("i hate ", "dislike")):
            if low.startswith(prefix):
                from ..memory.decisions import PreferenceStore
                mem = PreferenceStore(self.palace).prefer(text[len(prefix):].strip(),
                                                          polarity)
                return (f"Noted — I'll go with {polarity} for that.",
                        ["daily_preference"], [])
        if low.startswith("decide ") or low.startswith("decision: "):
            from ..memory.decisions import DecisionLog
            body = text.split(" ", 1)[1] if " " in text else text
            mem = DecisionLog(self.palace).decide(body)
            return (f"Recorded decision: {body[:150]}", ["daily_decision"], [])
        if any(p in low for p in ("what do you remember", "what do you know about me",
                                     "what have i told you", "list what you remember")):
            from ..memory.decisions import PreferenceStore
            facts = [m.content for m in
                     self.palace.all(tier="semantic", limit=30)
                     if m.kind in ("fact", "note")][:5]
            prefs = [m.content for m in PreferenceStore(self.palace).all()][:3]
            items = facts + prefs
            if not items:
                return ("I don't have anything stored yet. Tell me something "
                        "with 'remember ...' and I'll keep it.",
                        ["daily_memory"], [])
            lines = "\n".join(f"- {item[:160]}" for item in items[:6])
            return (f"Here's what I remember:\n{lines}", ["daily_memory"], [])
        if any(p in low for p in ("analyze this repo", "what is in this repo",
                                     "summarize this repo", "repo status")):
            from ..developer.dev import GitAssistant, RepoInspector
            repo = RepoInspector(".").scan()
            git = GitAssistant(".").status()
            top = sorted(repo.languages.items(), key=lambda kv: -kv[1])[:3]
            branch = git.get("branch", "?") if git.get("ok") else "not a repo"
            return (f"Repo: {repo.files} files ({', '.join(f'{k}:{v}' for k, v in top)}), "
                    f"{repo.tests} tests, {repo.total_lines} lines, branch {branch}.",
                    ["daily_repo"], [])
        if "run" in low and "test" in low:
            from ..workflows.daily import run_tests
            report = run_tests(self, ".")
            if report.get("needs_approval"):
                return (f"Tests need approval (token {report['needs_approval']}).",
                        ["daily_tests"], ["terminal_run"])
            if report.get("ok"):
                tail = " ".join(report["tail"])
                return ("Tests PASS." if report["passed"]
                        else f"Tests need attention: {tail[:300]}",
                        ["daily_tests"], ["terminal_run"])
            return (f"Tests blocked: {report.get('error', '')[:200]}",
                    ["daily_tests"], [])
        if "explain" in low and "error" in low:
            from ..workflows.daily import explain_error
            report = explain_error(self, text)
            parts = [f"likely cause: {report['likely_cause']}",
                     f"suggested fix: {report['suggested_fix']}"]
            if report["explanation"]:
                parts.append(report["explanation"][:400])
            return (" ".join(parts), ["error_explained"], ["llm"])
        return None

    def _world_answer(self, text: str,
                      ) -> tuple[str, list[str], list[str]] | None:
        """World-routed question answering. Returns None when static
        knowledge suffices (caller falls through to the model) or when
        retrieval honestly fails. Bounded, static by default."""
        try:
            world_cfg = self.config.world
        except AttributeError:
            return None
        if not getattr(world_cfg, "enabled", True):
            return None
        try:
            from ..worldintel.routing import route as route_currentness
        except ImportError:
            return None
        routed = route_currentness(
            text, active_project=getattr(world_cfg, "default_project",
                                         ""),
            topics=list(getattr(world_cfg, "topics", [])))
        kind = routed.get("route", "STATIC")
        if kind in ("STATIC", "CLARIFY"):
            return None
        if kind == "LOCAL":
            try:
                from ..worldintel.local import computer_snapshot
                items = computer_snapshot()
                summary = "; ".join(
                    i.text for i in items)[:400] or "no local state"
                return (f"Local state: {summary}",
                        ["world_local"], [])
            except Exception:
                return None
        try:
            from ..worldintel.cache import EvidenceCache
            from ..worldintel.research import Researcher
            from ..worldintel.sources import SourceRegistry
            from ..worldintel.worldsync import sync_answer
        except ImportError:
            return None
        try:
            home = str(self.config.paths.home)
            researcher = Researcher(
                SourceRegistry(),
                EvidenceCache(home, max_entries=int(
                    getattr(world_cfg, "cache_entries", 200))),
                max_searches=2,
                max_evidence=int(
                    getattr(world_cfg, "max_evidence", 12)),
                budget_s=30.0)
            answer = researcher.research(
                text,
                active_project=getattr(world_cfg, "default_project",
                                       ""),
                topics=list(getattr(world_cfg, "topics", [])))
            if not answer.provenance:
                return None
            try:
                sync_answer(answer, registry=self.world_registry,
                            graph=self.graph)
                self.world_registry.save(self.world_store)
            except Exception:
                pass
            parts = [answer.conclusion or answer.summary]
            if answer.uncertainty:
                parts.append("Uncertain: "
                             + "; ".join(answer.uncertainty[:2]))
            return (" ".join(p for p in parts if p)[:900],
                    ["world_research"], [])
        except Exception:
            return None

    def _prompt_history(self, session_id: str) -> list[dict[str, str]]:
        """This conversation's recent turns, as {role, content}.

        Only the user and JARVIS rows are history; memory read errors
        degrade to "no history" rather than breaking the cycle.
        """
        try:
            rows = self.palace.recent_conversation(
                session_id=session_id, limit=PROMPT_HISTORY_TURNS)
        except Exception:
            return []
        turns: list[dict[str, str]] = []
        for memory in rows:
            role, _, content = str(memory.content).partition(": ")
            content = content.strip()
            if role in ("user", "jarvis") and content:
                turns.append({"role": role, "content": content})
        return turns

    @staticmethod
    def _prompt_with_history(text: str,
                             history: list[dict[str, str]] | None) -> str:
        """The current turn with a bounded transcript in front of it.

        Built newest-first so the budget drops the oldest turns, then
        reversed back into reading order.
        """
        turns = list(history or [])[-PROMPT_HISTORY_TURNS:]
        if not turns:
            return text
        picked: list[str] = []
        budget = PROMPT_HISTORY_CHARS
        for turn in reversed(turns):
            content = str(turn.get("content") or "").strip()
            if not content:
                continue
            role = "JARVIS" if turn.get("role") == "jarvis" else "Person"
            line = f"{role}: {content}"
            if len(line) > budget:
                line = line[:max(0, budget)]
            picked.append(line)
            budget -= len(line) + 1
            if budget <= 0:
                break
        picked.reverse()
        return ("Conversation so far:\n" + "\n".join(picked)
                + f"\n\nPerson: {text}\nJARVIS:")

    def _system_prompt(self, mem_context: list[str] | None = None) -> str:
        """Persona + today's date + grounded recall, bounded.

        Small local models do not know today's date and will otherwise
        guess it. The recall block hands the model the operator's own
        facts and tells it to admit uncertainty rather than invent.
        """
        parts = [JARVIS_PERSONA,
                 "Today is " + time.strftime("%Y-%m-%d (%A)") + "."]
        facts = [line.strip()[:200] for line in (mem_context or [])
                 if line.strip()][:5]
        if facts:
            parts.append(
                "What you remember about this person (use it when it "
                "answers the question; if it does not cover the question, "
                "say you are not sure instead of inventing):\n- "
                + "\n- ".join(facts))
        return "\n\n".join(parts)

    @staticmethod
    def _chat_messages(text: str,
                       history: list[dict[str, str]] | None,
                       system: str) -> list[dict[str, str]]:
        """The prompt as chat turns: system, bounded transcript, user."""
        messages = [{"role": "system", "content": system}]
        for turn in (history or [])[-PROMPT_HISTORY_TURNS:]:
            content = str(turn.get("content") or "").strip()
            if not content:
                continue
            role = "assistant" if turn.get("role") == "jarvis" else "user"
            messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": text})
        return messages

    def _memory_embedder(self) -> Any:
        """Embedder for the memory palace, or None for the hash fallback.

        Used only when models.semantic_memory is on: picks the first
        enabled backend that declares an embedding model. Every failed
        call falls back to the hash inside the palace, so an unreachable
        backend degrades retrieval quality, never correctness.
        """
        if not self.config.models.semantic_memory:
            return None
        from ..models.backends import build_client, configured_backends
        for spec in configured_backends(self.config):
            if not spec.enabled:
                continue
            model = (getattr(spec, "models", {}) or {}).get("embedding")
            if not model:
                continue
            client = build_client(spec, self.config)
            if client is None:
                continue

            def _embed(text: str, _client: Any = client,
                       _model: str = model) -> tuple[list[float], str]:
                result = _client.embed(text, model=_model)
                vec = result.get("vector") or []
                if not result.get("ok") or not vec:
                    raise RuntimeError(
                        str(result.get("error") or "empty embedding"))
                return [float(v) for v in vec], _model

            return _embed
        return None

    @staticmethod
    def _honesty_note(response: str, tools_ran: bool) -> str:
        """Append the honesty note when text claims unperformed actions."""
        if tools_ran or not response \
                or "no tools actually ran" in response:
            return response
        if not CLAIM_PATTERN.search(response):
            return response
        return (response.rstrip()
                + "\n\nNote: no tools actually ran this turn — treat the "
                  "above as a plan, not a completed action.")

    def _ask_model(self, text: str,
                   history: list[dict[str, str]] | None = None,
                   mem_context: list[str] | None = None) -> str | None:
        """Ask the routed generative model, grounded in recall + history.

        The same request carries the flat prompt (for backends without a
        chat call) and proper chat messages (preferred where supported).
        Returns None when no model answers — callers fall back to the
        deterministic paths, so tests never depend on a live model.
        """
        system = self._system_prompt(mem_context)
        try:
            result = self.router.complete(
                task=text,
                prompt=self._prompt_with_history(text, history),
                system=system,
                messages=self._chat_messages(text, history, system))
        except Exception:
            return None
        if not result.get("ok"):
            return None
        answer = str(result.get("text", "")).strip()
        return answer or None

    @staticmethod
    def _summarize_actions(actions: list[str]) -> str:
        if not actions:
            return ""
        return " " + " ".join(a for a in actions[-3:])

    def _finish(self, text: str, response: str, intent: str,
                started: float, corr: str) -> CycleResult:
        duration = now() - started
        self.bus.publish(Event(type="cycle.completed",
                               payload={"intent": intent}, correlation_id=corr))
        log.info("Cycle completed", cycle=self.cycle, correlation_id=corr,
                 intent=intent, duration_ms=round(duration * 1000, 2))
        return CycleResult(cycle=self.cycle, input_text=text, response=response,
                           intent=intent, duration=duration)

    # -- proactive ---------------------------------------------------------------
    def poll_triggers(self, signals: dict[str, Any] | None = None) -> list[str]:
        signals = signals or {}
        signals.setdefault("now", now())
        fired = self.triggers.poll(signals)
        notes = []
        for trig in fired:
            notes.append(f"trigger {trig.kind}: {trig.action}")
            self.palace.store_episode(f"trigger fired: {trig.action}",
                                      room="Experiences", importance=0.5)
        return notes

    def _build_orchestrator(self) -> Any:
        """Agent Intelligence 2.0 bound to this loop's live subsystems."""
        from ..agents.orchestrator import Budgets, Orchestrator, OrchestratorContext
        try:
            home = str(self.config.paths.home)
        except Exception:
            home = None
        return Orchestrator(OrchestratorContext(
            registry=self.supervisor.registry,
            planner=self.supervisor.planner,
            policy=self.policy,
            tools=self.tools,
            model_router=self.router,
            palace=self.palace,
            graph=self.graph,
            tracker=getattr(self, "state", None),
            computer=getattr(self, "computer", None),
            home=home,
            world_registry=getattr(self, "world_registry", None),
        ), Budgets(max_agents=6, max_tool_calls=10, max_runtime_s=120.0))

    def status(self) -> dict[str, Any]:
        return {
            "cycle": self.cycle,
            "memory": self.palace.stats(),
            "graph": self.graph.stats(),
            "events": self.events.count(),
            "agents": self.supervisor.status(),
            "tasks": self.tasks.stats(),
            "tools": self.tools.stats(),
            "models": self.models.stats(),
            "policy_conflicts": self.policy.conflicts(),
            "audit_entries": len(self.policy.audit),
            "proactive": self.proactive.status(),
            "gods_eye": self.gods_eye.status(),
            "gods_eye_app": self.gods_eye_app.status(),
            "gods_eye_live": self.live_eye.status(),
            "device_fabric": self.device_fabric.status(),
            "internet": {
                "grants": {
                    agent_id: self.internet.list_grants(agent_id)
                    for agent_id in (self.internet.grants if self.internet else {})
                }
            } if self.internet else {},
            "skills": {
                agent_id: self.skills.list_skills(agent_id)
                for agent_id in (self.skills.skills if self.skills else {})
            } if self.skills else {},
        }

    def poll_proactive(self) -> list[str]:
        """On-demand proactive sweep: tasks, triggers, world, goals.

        Read-only. Returns candidate IDs. No background threads; the caller
        (CLI, cycle hook, or schedule trigger) decides when to run it.
        """
        try:
            goals = [m.content for m in
                     self.palace.all(tier="goal", limit=20)]
        except Exception:
            goals = []
        try:
            candidates = self.proactive.scan(
                tasks=self.tasks, triggers=self.triggers,
                world=self, goals=goals)
        except Exception:
            return []
        return [c.candidate_id for c in candidates]

    def close(self) -> None:
        self.events.close()
        self.palace.close()
        self.graph.close()
        try:
            self.world_registry.save(self.world_store)
        except Exception:
            pass
        try:
            self.proactive.save()
        except Exception:
            pass
        try:
            self.live_eye.save()
        except Exception:
            pass
        try:
            self.dots.persist()
        except Exception:
            pass
        try:
            self.missions.persist()
        except Exception:
            pass
        try:
            self.device_fabric.save()
        except Exception:
            pass
