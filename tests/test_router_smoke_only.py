"""llama2.c is a smoke/liveness path, never an answer-chain priority.

Deterministic: hand-built registry entries and a fake client, no model,
no binary and no network.
"""

from __future__ import annotations

from jarvis.core.config import JarvisConfig
from jarvis.models.models import Model, ModelRegistry, ModelRouter

_CKPT = "/tmp/stories110M.bin"


def _config(*backends: dict) -> JarvisConfig:
    config = JarvisConfig()
    config.models.backends = list(backends)
    return config


def _llama2c_spec(models: dict[str, str] | None = None) -> dict:
    return {
        "name": "llama2c",
        "type": "llama2c",
        "base_url": "/bin/true",
        "models": models or {"fast": _CKPT},
        "local": True,
        "enabled": True,
    }


def _real_spec(models: dict[str, str] | None = None) -> dict:
    return {
        "name": "real",
        "type": "openai",
        "base_url": "http://127.0.0.1:9/v1",
        "models": models or {"fast": "real-model"},
        "local": True,
        "enabled": True,
    }


def _llama2c_model(kind: str = "fast") -> Model:
    return Model(f"llama2c-{kind}", kind, "llama2c", ["generate"],
                 generative=True, healthy=True, latency_ms=0.1,
                 backend_model=_CKPT, local=True)


def _real_model(kind: str = "fast", *, healthy: bool = True) -> Model:
    return Model(f"real-{kind}", kind, "real", ["generate"],
                 generative=True, healthy=healthy, latency_ms=9.0,
                 backend_model="real-model", local=True)


def test_selected_llama2c_still_ranks_after_real_model():
    config = _config(_llama2c_spec(), _real_spec())
    config.models.selection = {"fast": f"llama2c:{_CKPT}"}
    registry = ModelRegistry(config)
    smoke = _llama2c_model()
    real = _real_model()
    registry.register(smoke)
    registry.register(real)
    router = ModelRouter(registry, config)

    assert router._rank(real) < router._rank(smoke)
    assert router.route("hello there").name == "real-fast"
    chain = router.fallback_chain("fast")
    assert chain.index("real-fast") < chain.index("llama2c-fast")


def test_unhealthy_real_model_still_precedes_selected_llama2c():
    config = _config(_llama2c_spec(), _real_spec())
    config.models.selection = {"fast": f"llama2c:{_CKPT}"}
    registry = ModelRegistry(config)
    registry.register(_llama2c_model())
    registry.register(_real_model(healthy=False))
    router = ModelRouter(registry, config)

    chain = router.fallback_chain("fast")
    assert chain.index("real-fast") < chain.index("llama2c-fast")


def test_llama2c_coding_model_loses_to_real_fast_model():
    config = _config(_llama2c_spec({"coding": _CKPT}), _real_spec())
    config.models.selection = {"coding": f"llama2c:{_CKPT}"}
    registry = ModelRegistry(config)
    registry.register(_llama2c_model("coding"))
    registry.register(_real_model("fast"))
    router = ModelRouter(registry, config)

    assert router.route("debug this crash").name == "real-fast"
    chain = router.fallback_chain("coding")
    assert chain.index("real-fast") < chain.index("llama2c-coding")


def test_llama2c_stays_usable_when_it_is_the_only_model():
    config = _config(_llama2c_spec())
    config.models.selection = {"fast": f"llama2c:{_CKPT}"}
    registry = ModelRegistry(config)
    registry.register(_llama2c_model())
    router = ModelRouter(registry, config)

    assert router.route("hello there").name == "llama2c-fast"
    assert router.fallback_chain("fast")[0] == "llama2c-fast"

    class _SmokeClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def generate(self, prompt, model="", system="", options=None,
                     images=None):
            self.calls.append(prompt)
            return {"ok": True, "text": "smoke ok", "model": model}

    client = _SmokeClient()
    router._clients["llama2c"] = client
    result = router.complete("say hi", prompt="hello")
    assert result["ok"] is True
    assert result["backend"] == "llama2c"
    assert client.calls == ["hello"]


def test_local_only_route_never_selects_a_remote_model():
    config = _config(_real_spec())
    config.policy.local_only = True
    registry = ModelRegistry(config)
    registry.register(Model("real-fast", "fast", "real", ["generate"],
                            generative=True, healthy=True,
                            backend_model="real-model", local=False))
    router = ModelRouter(registry, config)

    assert "real-fast" not in router.fallback_chain("fast")
    try:
        router.route("hello there")
    except RuntimeError as exc:
        assert "no model available" in str(exc)
    else:  # pragma: no cover - the local-only wall must refuse
        raise AssertionError("local_only routed to a remote model")
