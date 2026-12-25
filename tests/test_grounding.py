"""Grounded answers: recall and the date reach the model, claims stay honest.

Deterministic: recording/dead routers, a tmp home, no network, no model.
"""

from __future__ import annotations

from jarvis.core.config import JarvisConfig
from jarvis.core.loop import (PROMPT_HISTORY_TURNS, CLAIM_PATTERN, Jarvis)
from jarvis.memory.palace import MemoryPalace


class _RecordingRouter:
    """Records everything sent to the model; answers statically."""

    def __init__(self, answer: str = "A static test answer.") -> None:
        self.answer = answer
        self.calls: list[dict[str, object]] = []

    def complete(self, task: str = "", prompt: str = "",
                 system: str = "", **kw: object) -> dict[str, object]:
        self.calls.append({"task": task, "prompt": prompt, "system": system,
                           "messages": kw.get("messages")})
        return {"ok": True, "text": self.answer}


class _DeadRouter:
    def complete(self, task: str = "", prompt: str = "",
                 system: str = "", **kw: object) -> dict[str, object]:
        return {"ok": False, "error": "no backend available"}


def _jarvis(tmp_path, router) -> Jarvis:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    config = JarvisConfig()
    config.paths.home = str(home)
    jarvis = Jarvis(config=config)
    jarvis.router = router
    return jarvis


def test_recall_reaches_the_model_prompt(tmp_path):
    jarvis = _jarvis(tmp_path, _RecordingRouter(
        answer="Your laptop has an Intel i3 processor."))
    try:
        jarvis.palace.store_fact("My laptop CPU is an Intel i3.")
        result = jarvis.cycle_once("What CPU does my laptop have?")
        call = jarvis.router.calls[-1]
        system = str(call["system"])
        assert "Intel i3" in system          # the fact is grounded
        assert "Today is" in system          # the model knows the date
        messages = call["messages"]
        assert messages[0]["role"] == "system"
        assert messages[-1]["role"] == "user"
        assert messages[-1]["content"] == "What CPU does my laptop have?"
        # The model's grounded answer wins over the deterministic echo.
        assert "Intel i3" in result.response
    finally:
        jarvis.close()


def test_history_travels_as_chat_turns_and_stays_bounded(tmp_path):
    jarvis = _jarvis(tmp_path, _RecordingRouter())
    try:
        history = [{"role": "user", "content": f"turn-{i}"}
                   for i in range(40)]
        jarvis.cycle_once("now answer this", history=history)
        messages = jarvis.router.calls[-1]["messages"]
        # system + the 12 kept turns + the current question
        assert len(messages) == PROMPT_HISTORY_TURNS + 2
        assert messages[-2]["content"] == "turn-39"   # newest kept
        assert "turn-0" not in [m["content"] for m in messages]
        assert messages[-1]["content"] == "now answer this"
    finally:
        jarvis.close()


def test_deterministic_recall_echo_when_no_model_answers(tmp_path):
    jarvis = _jarvis(tmp_path, _DeadRouter())
    try:
        jarvis.palace.store_fact("My laptop CPU is an Intel i3.")
        result = jarvis.cycle_once("What CPU does my laptop have?")
        assert result.response.startswith("Based on what I remember:")
        assert "Intel i3" in result.response
    finally:
        jarvis.close()


def test_no_memory_and_no_model_is_honest_about_the_gap(tmp_path):
    jarvis = _jarvis(tmp_path, _DeadRouter())
    try:
        result = jarvis.cycle_once("What is the melting point of rhenium?")
        assert "verified answer" in result.response
    finally:
        jarvis.close()


def test_claims_without_tool_runs_get_an_honesty_note(tmp_path):
    jarvis = _jarvis(tmp_path, _RecordingRouter(
        answer="I have created the report file for you."))
    try:
        result = jarvis.cycle_once("thanks my friend, that is all for now")
        assert "no tools actually ran this turn" in result.response
        assert "I have created the report file" in result.response
    finally:
        jarvis.close()


def test_plain_answers_are_left_alone(tmp_path):
    jarvis = _jarvis(tmp_path, _RecordingRouter(
        answer="I think the safest path is to wait for your approval."))
    try:
        result = jarvis.cycle_once("thanks my friend, that is all for now")
        assert "no tools actually ran" not in result.response
    finally:
        jarvis.close()


def test_honesty_note_never_appends_twice():
    once = Jarvis._honesty_note("I created the file.", tools_ran=False)
    twice = Jarvis._honesty_note(once, tools_ran=False)
    assert once == twice


def test_honesty_note_skipped_when_tools_ran():
    assert Jarvis._honesty_note("I created the file.", tools_ran=True) \
        == "I created the file."


def test_claim_pattern_matches_first_person_action_claims():
    assert CLAIM_PATTERN.search("I've created the report.")
    assert CLAIM_PATTERN.search("I'll send the email tonight.")
    assert CLAIM_PATTERN.search("I just ran the whole suite.")
    assert CLAIM_PATTERN.search("I have deleted the old build.")
    assert CLAIM_PATTERN.search("I created a task for this.")
    # Not claims: opinions, second person, questions.
    assert not CLAIM_PATTERN.search("I think the file is fine.")
    assert not CLAIM_PATTERN.search("You created this last week.")
    assert not CLAIM_PATTERN.search("I would create it if you approve.")
