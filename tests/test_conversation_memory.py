"""The model sees the conversation, not just the last line.

Deterministic: a recording router, a tmp home, no network and no model.
"""

from __future__ import annotations

from jarvis.core.config import JarvisConfig
from jarvis.core.loop import (PROMPT_HISTORY_CHARS, Jarvis)
from jarvis.memory.palace import MemoryPalace


class _RecordingRouter:
    """Records the exact prompt and system text sent to the model."""

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def complete(self, task: str = "", prompt: str = "",
                 system: str = "", **kw: object) -> dict[str, object]:
        self.calls.append({"task": task, "prompt": prompt, "system": system})
        return {"ok": True, "text": "noted"}


def _jarvis(tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    config = JarvisConfig()
    config.paths.home = str(home)
    jarvis = Jarvis(config=config)
    jarvis.router = _RecordingRouter()
    return jarvis


def test_the_model_sees_the_previous_turns(tmp_path):
    jarvis = _jarvis(tmp_path)
    try:
        jarvis.cycle_once("I am Ali and I live in Lahore")
        jarvis.cycle_once("What did I just tell you?")
        prompt = jarvis.router.calls[-1]["prompt"]
        assert "Conversation so far" in prompt
        assert "Ali" in prompt and "Lahore" in prompt
    finally:
        jarvis.close()


def test_an_explicit_transcript_wins(tmp_path):
    jarvis = _jarvis(tmp_path)
    try:
        jarvis.cycle_once("I am planning a trip", history=[
            {"role": "user", "content": "earlier question"},
            {"role": "jarvis", "content": "earlier answer"},
        ])
        prompt = jarvis.router.calls[-1]["prompt"]
        assert "earlier question" in prompt
        assert "earlier answer" in prompt
    finally:
        jarvis.close()


def test_history_is_bounded(tmp_path):
    jarvis = _jarvis(tmp_path)
    try:
        history = [{"role": "user", "content": f"turn-{i}"}
                   for i in range(40)]
        jarvis.cycle_once("now", history=history)
        prompt = jarvis.router.calls[-1]["prompt"]
        assert "turn-39" in prompt          # newest kept
        assert "turn-0" not in prompt       # oldest dropped
        assert len(prompt) <= PROMPT_HISTORY_CHARS + 200
    finally:
        jarvis.close()


def test_recent_conversation_is_chronological_and_session_scoped(tmp_path):
    palace = MemoryPalace(str(tmp_path / "memory.db"))
    try:
        palace.store_conversation("user", "one", "s1")
        palace.store_conversation("jarvis", "two", "s1")
        palace.store_conversation("user", "other", "s2")
        rows = palace.recent_conversation("s1", limit=10)
        assert [row.content for row in rows] == ["user: one", "jarvis: two"]
    finally:
        palace.close()
