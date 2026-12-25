"""Model registry, router with fallback chain, lifecycle, self-model, improvement."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..core.config import JarvisConfig
from ..core.types import now
from .backends import (BackendSpec, build_client, configured_backends,
                       resolve_selection)


# Backends that only prove local inference works (llama2.c's tiny
# stories checkpoint). They stay usable as a smoke/liveness path but
# must never answer ahead of a real generative model.
SMOKE_ONLY_BACKEND_TYPES = frozenset({"llama2c"})


# -- registry / router -----------------------------------------------------
@dataclass
class Model:
    name: str
    kind: str  # fast | reasoning | coding | vision | embedding | moe
    backend: str = "local"  # backend instance name (ollama, nvidia, ...)
    capabilities: list[str] = field(default_factory=list)
    healthy: bool = True
    latency_ms: float = 0.0
    last_check: float = 0.0
    version: str = "1"
    backend_model: str = ""  # concrete model id on the backend (e.g. qwen2.5:3b)
    generative: bool = False  # True when a real model can answer
    local: bool = True  # False for remote providers (privacy boundary)

    # Colibri-inspired MoE (Mixture-of-Experts) fields
    is_moe: bool = False  # Whether this is a Mixture-of-Experts model
    expert_count: int = 0  # Total number of experts
    active_experts: list[str] = field(default_factory=list)  # Currently loaded experts
    expert_memory_mb: int = 0  # Memory used by active experts (MB)
    max_expert_memory_mb: int = 4096  # Max memory for experts (MB)
    expert_tier: str = "cold"  # hot (GPU), warm (RAM), cold (disk/NVMe)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "backend": self.backend,
                "capabilities": self.capabilities, "healthy": self.healthy,
                "latency_ms": self.latency_ms, "version": self.version,
                "backend_model": self.backend_model,
                "generative": self.generative, "local": self.local,
                "is_moe": self.is_moe, "expert_count": self.expert_count,
                "active_experts": list(self.active_experts),
                "expert_memory_mb": self.expert_memory_mb,
                "max_expert_memory_mb": self.max_expert_memory_mb,
                "expert_tier": self.expert_tier}


class ModelRegistry:
    def __init__(self, config: JarvisConfig | None = None) -> None:
        self._models: dict[str, Model] = {}
        self.config = config or JarvisConfig()

    def register(self, model: Model) -> None:
        self._models[model.name] = model

    def get(self, name: str) -> Model | None:
        return self._models.get(name)

    def by_kind(self, kind: str, healthy_only: bool = True) -> list[Model]:
        return [m for m in self._models.values()
                if m.kind == kind and (m.healthy or not healthy_only)]

    def deprecate(self, name: str) -> bool:
        model = self._models.get(name)
        if not model:
            return False
        model.healthy = False
        return True

    def health_check(self, name: str) -> bool:
        """Probe backends that can be probed; local stubs always pass."""
        model = self._models.get(name)
        if model is None:
            return False
        if model.generative:
            model.healthy = self._probe(model)
        model.last_check = now()
        return model.healthy

    def _probe(self, model: Model) -> bool:
        """Ask the backend whether it really serves this model."""
        spec = self._spec(model.backend)
        if spec is None:
            return False
        client = build_client(spec, self.config)
        if client is None:
            return False
        try:
            available = client.models()
        except Exception:
            return False
        if not available:
            return False
        return not model.backend_model or model.backend_model in available

    def _spec(self, backend: str) -> BackendSpec | None:
        for spec in configured_backends(self.config):
            if spec.name == backend:
                return spec
        return None

    def stats(self) -> dict[str, Any]:
        by_kind: dict[str, int] = {}
        for model in self._models.values():
            by_kind[model.kind] = by_kind.get(model.kind, 0) + 1
        moe_models = [m for m in self._models.values() if m.is_moe]
        return {"total": len(self._models), "by_kind": by_kind,
                "healthy": sum(1 for m in self._models.values() if m.healthy),
                "moe_models": len(moe_models),
                "moe_expert_memory_mb": sum(m.expert_memory_mb for m in moe_models)}

    # -- Colibri-inspired Mixture-of-Experts management ------------------

    def register_moe(self, name: str, expert_count: int,
                     max_expert_memory_mb: int = 4096,
                     backend_model: str = "") -> Model:
        """Register a Mixture-of-Experts model.

        Colibri-inspired: keeps hot experts on GPU, warm ones in RAM,
        cold ones streamed from NVMe. Only a small part of the model
        is active for each token.
        """
        model = Model(
            name=name, kind="reasoning", backend="colibri",
            capabilities=["planning", "analysis", "codegen", "chat"],
            is_moe=True, expert_count=expert_count,
            max_expert_memory_mb=max_expert_memory_mb,
            expert_tier="cold",
            backend_model=backend_model or name,
        )
        self.register(model)
        return model

    def load_expert(self, model_name: str, expert_name: str,
                    tier: str = "hot") -> bool:
        """Load an expert into the specified tier (hot/warm/cold).

        Colibri-inspired expert loading: hot = GPU, warm = RAM,
        cold = disk/NVMe. Only loads if memory budget allows.
        """
        model = self._models.get(model_name)
        if model is None or not model.is_moe:
            return False
        if expert_name in model.active_experts:
            return True  # Already loaded
        # Estimate expert size (rough: max_expert_memory_mb / expert_count)
        expert_size_mb = model.max_expert_memory_mb // max(model.expert_count, 1)
        if model.expert_memory_mb + expert_size_mb > model.max_expert_memory_mb:
            return False  # Not enough memory
        model.active_experts.append(expert_name)
        model.expert_memory_mb += expert_size_mb
        model.expert_tier = tier
        model.last_check = now()
        return True

    def unload_expert(self, model_name: str, expert_name: str) -> bool:
        """Unload an expert from active memory."""
        model = self._models.get(model_name)
        if model is None or not model.is_moe:
            return False
        if expert_name not in model.active_experts:
            return True  # Already unloaded
        model.active_experts.remove(expert_name)
        expert_size_mb = model.max_expert_memory_mb // max(model.expert_count, 1)
        model.expert_memory_mb = max(0, model.expert_memory_mb - expert_size_mb)
        if not model.active_experts:
            model.expert_tier = "cold"
        model.last_check = now()
        return True

    def get_moe_model(self, name: str) -> Model | None:
        """Get a MoE model by name."""
        model = self._models.get(name)
        if model and model.is_moe:
            return model
        return None


class ModelRouter:
    """Task-based selection, privacy-aware, with fallback chain."""

    KIND_FOR_TASK = {
        "coding": "coding", "code": "coding", "debug": "coding",
        "write": "coding", "function": "coding", "implement": "coding",
        "refactor": "coding", "script": "coding",
        "reason": "reasoning", "plan": "reasoning", "analyze": "reasoning",
        "see": "vision", "image": "vision", "camera": "vision",
        "embed": "embedding", "search": "embedding",
    }

    def __init__(self, registry: ModelRegistry, config: JarvisConfig | None = None) -> None:
        self.registry = registry
        self.config = config or JarvisConfig()
        self.history: list[dict[str, Any]] = []
        self._clients: dict[str, Any] = {}

    # -- backends --------------------------------------------------------
    def _specs(self) -> dict[str, BackendSpec]:
        return {s.name: s for s in configured_backends(self.config)}

    def _client(self, model: Model) -> Any | None:
        """Client for a model's backend (built once, cached)."""
        spec = self._specs().get(model.backend)
        if spec is None:
            return None
        client = self._clients.get(spec.name)
        if client is None:
            client = build_client(spec, self.config)
            if client is None:
                return None
            self._clients[spec.name] = client
        return client

    def _selection(self) -> dict[str, tuple[str, str]]:
        return resolve_selection(self.config)

    # -- selection --------------------------------------------------------
    def kind_for(self, task: str) -> str:
        kind = "fast"
        low = task.lower()
        for marker, mapped in self.KIND_FOR_TASK.items():
            # Whole words only: "description" must not select the coding
            # model just because it contains "script".
            if re.search(rf"\b{re.escape(marker)}\b", low):
                kind = mapped
                break
        return kind

    def _candidates(self, kind: str) -> list[Model]:
        """Models that may answer this kind, honouring the local-only wall.

        Unhealthy models stay in the list: a stale probe must not make a
        backend permanently unreachable, so the call itself decides.
        """
        candidates = self.registry.by_kind(kind, healthy_only=False)
        if self.config.policy.local_only:
            candidates = [m for m in candidates if m.local]
        return candidates

    def _is_smoke_only(self, model: Model) -> bool:
        """True when the model sits on a smoke-test-only backend."""
        spec = self._specs().get(model.backend)
        backend_type = spec.type if spec is not None else model.backend
        return backend_type in SMOKE_ONLY_BACKEND_TYPES

    def _rank(self, model: Model) -> tuple[int, float]:
        """Real models first, then smoke-only models, then stubs.

        llama2.c is a liveness/smoke path: even when explicitly selected
        or healthy, it must never outrank a real generative backend.
        """
        selected = self._selection().get(model.kind)
        is_selected = bool(selected and model.backend == selected[0] and (
            not selected[1] or model.backend_model == selected[1]))
        if self._is_smoke_only(model):
            if is_selected and model.generative:
                return (3, model.latency_ms)
            if model.generative and model.healthy:
                return (4, model.latency_ms)
            if model.generative:
                return (5, model.latency_ms)
            return (6, model.latency_ms)
        if is_selected:
            return (0, model.latency_ms)
        if model.generative and model.healthy:
            return (1, model.latency_ms)
        if model.generative:
            return (2, model.latency_ms)
        return (6, model.latency_ms)

    def _fallback_models(self, kind: str) -> list[Model]:
        """Kind then fast candidates, with smoke-only backends last.

        Preserves the kind → fast preference among real models while
        keeping a smoke-only entry for one kind from jumping ahead of a
        real fast model. Non-generative stubs trail everything.
        """
        groups = (
            sorted(self._candidates(kind), key=self._rank),
            sorted(self._candidates("fast"), key=self._rank),
        )
        ordered: list[Model] = []
        seen: set[str] = set()

        def add(models: list[Model]) -> None:
            for model in models:
                if model.name not in seen:
                    seen.add(model.name)
                    ordered.append(model)

        for models in groups:
            add([m for m in models
                 if m.generative and not self._is_smoke_only(m)])
        for models in groups:
            add([m for m in models
                 if m.generative and self._is_smoke_only(m)])
        for models in groups:
            add(models)
        return ordered

    def route(self, task: str) -> Model:
        kind = self.kind_for(task)
        candidates = self._candidates(kind)
        if not candidates:
            candidates = self._candidates("fast")
        if not candidates:
            raise RuntimeError(f"no model available for kind={kind}")
        real = [m for m in candidates
                if m.generative and not self._is_smoke_only(m)]
        if not real:
            real = [m for m in self._candidates("fast")
                    if m.generative and not self._is_smoke_only(m)]
        chosen = sorted(real or candidates, key=self._rank)[0]
        self.history.append({"task": task[:80], "model": chosen.name,
                             "kind": kind, "at": now()})
        return chosen

    def fallback_chain(self, kind: str) -> list[str]:
        """Ordered backends to try: real kind/fast, smoke, then stub.

        Never empty. Order is by rank inside each group, so the selected
        real backend is tried first and smoke-only models stay behind
        real models.
        """
        names = [m.name for m in self._fallback_models(kind)]
        if not names:
            names = ["local-stub"]
        if self.config.models.fallback_enabled and "local-stub" not in names:
            names.append("local-stub")
        return names

    def complete(self, task: str, prompt: str = "", system: str = "",
                 images: list[str] | None = None,
                 messages: list[dict[str, str]] | None = None) -> dict[str, Any]:
        """Route then generate. Tries each healthy candidate in rank order.

        `messages` (chat form: system + turns + user) is preferred when
        the backend supports a chat call — small models follow chat
        turns far better than a flattened transcript. `prompt` is the
        flat fallback and the path for images and non-chat backends.
        """
        kind = self.kind_for(task)
        tried: list[str] = []
        for name in self.fallback_chain(kind):
            if name == "local-stub":
                tried.append(name)
                continue
            model = self.registry.get(name)
            if model is None or not model.generative:
                continue
            client = self._client(model)
            if client is None:
                tried.append(f"{name}: no client")
                continue
            try:
                chat = getattr(client, "chat", None)
                if messages and chat is not None and not images:
                    result = chat(
                        messages, model=model.backend_model or model.name,
                        options={"num_predict": self.config.models.llm_max_tokens})
                else:
                    result = client.generate(
                        prompt, model=model.backend_model or model.name,
                        system=system,
                        options={"num_predict": self.config.models.llm_max_tokens},
                        images=images if model.kind == "vision" else None)
            except Exception as exc:
                tried.append(f"{name}: {type(exc).__name__}")
                continue
            tried.append(name)
            if result.get("ok"):
                # Keep the provider's own model id before we overwrite
                # "model" with the registry entry name.
                result["provider_model"] = result.get("model", "")
                result["model"] = name
                result["backend"] = model.backend
                result["backend_model"] = model.backend_model
                self.history.append({"task": task[:80], "model": name,
                                     "backend": model.backend,
                                     "kind": kind, "at": now()})
                return result
        return {"ok": False, "error": "no generative backend available",
                "tried": tried, "fallback": "local-stub"}


def default_registry(config: JarvisConfig | None = None) -> ModelRegistry:
    """Register the local stubs plus every configured backend."""
    cfg = config or JarvisConfig()
    reg = ModelRegistry(cfg)
    reg.register(Model("local-fast", "fast", "local", ["chat", "intent"],
                       latency_ms=50.0))
    reg.register(Model("local-reasoning", "reasoning", "local",
                       ["planning", "analysis"], latency_ms=400.0))
    reg.register(Model("local-coding", "coding", "local",
                       ["codegen", "debug"], latency_ms=600.0))
    reg.register(Model("local-vision", "vision", "local",
                       ["ocr", "describe"], latency_ms=800.0))
    reg.register(Model("local-embed", "embedding", "local",
                       ["search"], latency_ms=60.0))
    selection = resolve_selection(cfg)
    for spec in configured_backends(cfg):
        if not spec.enabled:
            continue
        client = build_client(spec, cfg)
        if client is None:
            continue
        try:
            present = set(client.models())
            reachable = bool(present) or client.alive()
        except Exception:
            present, reachable = set(), False
        # The selected model wins over the backend's default for that kind.
        effective: dict[str, str] = dict(spec.models)
        for kind, (backend_name, model_id) in selection.items():
            if backend_name == spec.name and model_id:
                effective[kind] = model_id
        for kind, backend_model in effective.items():
            if reachable and not present:
                healthy = True  # server does not enumerate models; trust it
            else:
                healthy = backend_model in present
            reg.register(Model(
                f"{spec.name}-{kind}", kind, spec.name, ["generate"],
                healthy=healthy,
                latency_ms=spec.latency_ms, backend_model=backend_model,
                generative=True, local=spec.local))
    if cfg.models.cloud_enabled:
        reg.register(Model("cloud-reasoning", "reasoning", "cloud",
                           ["planning", "analysis"], latency_ms=2000.0,
                           local=False))
    # Colibri-inspired MoE model: runs very large MoE models on modest hardware
    # by keeping hot experts on GPU, warm ones in RAM, cold ones streamed from disk.
    reg.register_moe("colibri-moe", expert_count=64,
                     max_expert_memory_mb=4096,
                     backend_model="glm-5.2:744b-moe-int4")
    return reg


# -- self-model --------------------------------------------------------------
@dataclass
class SelfModel:
    capabilities: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    workload: dict[str, Any] = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)

    def update_capability(self, name: str, confidence: float) -> None:
        entry = f"{name}@{confidence:.2f}"
        self.capabilities = [c for c in self.capabilities
                             if not c.startswith(name + "@")] + [entry]

    def record_error(self, error: str) -> None:
        self.errors.append(error)
        self.errors = self.errors[-50:]

    def record_gap(self, gap: str) -> None:
        if gap not in self.gaps:
            self.gaps.append(gap)

    def summary(self) -> dict[str, Any]:
        return {"capabilities": self.capabilities, "limitations": self.limitations,
                "recent_errors": self.errors[-5:], "workload": self.workload,
                "gaps": self.gaps, "permissions": self.permissions}


# -- self-improvement ------------------------------------------------------------
class SelfImprovement:
    """Observe → propose → patch → test → evaluate → record. Human-gated."""

    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []
        self.patches: list[dict[str, Any]] = []
        self.benchmarks: list[dict[str, Any]] = []

    def observe(self, symptom: str, context: str = "") -> dict[str, Any]:
        issue = {"symptom": symptom, "context": context, "at": now(),
                 "root_cause": self._root_cause(symptom), "status": "open"}
        self.issues.append(issue)
        return issue

    @staticmethod
    def _root_cause(symptom: str) -> str:
        low = symptom.lower()
        if "timeout" in low:
            return "budget too small or scope too large"
        if "permission" in low:
            return "missing grant or over-strict policy"
        if "not found" in low:
            return "stale reference or wrong path"
        if "slow" in low:
            return "unbounded retrieval or missing cache"
        return "unknown — needs reproduction"

    def propose(self, issue_index: int, change: str) -> dict[str, Any]:
        if issue_index >= len(self.issues):
            raise IndexError("no such issue")
        patch = {"issue": self.issues[issue_index]["symptom"], "change": change,
                 "status": "proposed", "at": now()}
        self.patches.append(patch)
        return patch

    def evaluate(self, patch_index: int, tests_pass: bool,
                 approved: bool = False) -> dict[str, Any]:
        if patch_index >= len(self.patches):
            raise IndexError("no such patch")
        patch = self.patches[patch_index]
        if tests_pass and approved:
            patch["status"] = "merged"
        elif tests_pass:
            patch["status"] = "awaiting_approval"
        else:
            patch["status"] = "reverted"
        patch["evaluated_at"] = now()
        return patch

    def benchmark(self, name: str, score: float, baseline: float) -> dict[str, Any]:
        entry = {"name": name, "score": score, "baseline": baseline,
                 "regressed": score < baseline, "at": now()}
        self.benchmarks.append(entry)
        return entry

    def regressions(self) -> list[dict[str, Any]]:
        return [b for b in self.benchmarks if b["regressed"]]
