"""Router selection: whole-word kinds, chat-message dispatch.

Deterministic: a fake client and registry entries, no network, no model.
"""

from __future__ import annotations

from jarvis.core.config import JarvisConfig
from jarvis.models.models import Model, ModelRegistry, ModelRouter


def _router() -> ModelRouter:
    config = JarvisConfig()
    return ModelRouter(ModelRegistry(config), config)


def test_kind_for_matches_whole_words_only():
    router = _router()
    # "description" contains "script" but is not the word "script".
    assert router.kind_for("a description of the system") == "fast"
    assert router.kind_for("debug this crash") == "coding"
    assert router.kind_for("what do you see in this picture") == "vision"
    assert router.kind_for("hello there") == "fast"


class _RecordingClient:
    """Backend double that records which entry point was used."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def chat(self, messages, model="", options=None):
        self.calls.append(("chat", messages))
        return {"ok": True, "text": "via chat", "model": model or "m"}

    def generate(self, prompt, model="", system="", options=None,
                 images=None):
        self.calls.append(("generate", prompt))
        return {"ok": True, "text": "via generate", "model": model or "m"}


def _router_with_fake_backend():
    config = JarvisConfig()
    config.models.backends = [{"name": "fake", "type": "openai",
                               "base_url": "http://127.0.0.1:9"}]
    registry = ModelRegistry(config)
    registry.register(Model("fake-fast", "fast", "fake", ["generate"],
                            generative=True, healthy=True, latency_ms=1.0))
    return ModelRouter(registry, config)


def test_chat_messages_are_preferred_when_offered():
    router = _router_with_fake_backend()
    client = _RecordingClient()
    router._clients["fake"] = client        # seed the client cache
    result = router.complete(
        task="hello there", prompt="flat fallback",
        messages=[{"role": "system", "content": "s"},
                  {"role": "user", "content": "hello there"}])
    assert result["ok"] and result["text"] == "via chat"
    assert client.calls[0][0] == "chat"


def test_flat_prompt_used_when_no_messages_given():
    router = _router_with_fake_backend()
    client = _RecordingClient()
    router._clients["fake"] = client
    result = router.complete(task="hello there", prompt="flat fallback",
                             system="sys")
    assert result["ok"] and result["text"] == "via generate"
    assert client.calls[0][0] == "generate"
