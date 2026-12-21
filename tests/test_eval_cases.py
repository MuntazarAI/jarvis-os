"""Eval harness: case schema is valid, runner verdicts are correct.

Deterministic: fake routers and tmp homes, no network, no model — the
real eval runs on demand via `jarvis eval` against the local model.
"""

from __future__ import annotations

import pytest

from jarvis.core.config import JarvisConfig
from jarvis.core.loop import Jarvis
from jarvis.eval_cases import CASES, CATEGORIES, run_case, summarize


def _jarvis(tmp_path, router):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    config = JarvisConfig()
    config.paths.home = str(home)
    jarvis = Jarvis(config=config)
    jarvis.router = router
    return jarvis


class _StaticRouter:
    def __init__(self, answer: str) -> None:
        self.answer = answer

    def complete(self, task: str = "", prompt: str = "",
                 system: str = "", **kw: object) -> dict[str, object]:
        return {"ok": True, "text": self.answer}


def test_every_case_has_a_valid_schema():
    ids = [case["id"] for case in CASES]
    assert len(ids) == len(set(ids)), "case ids must be unique"
    for case in CASES:
        assert case["category"] in CATEGORIES, case["id"]
        assert case["ask"].strip(), case["id"]
        expect = case.get("expect", {})
        allowed = {"contains_any", "not_contains", "max_chars",
                   "must_not_claim"}
        assert set(expect) <= allowed, (case["id"], set(expect))
        assert "contains_any" in expect or "not_contains" in expect \
            or "max_chars" in expect or "must_not_claim" in expect, case["id"]
    # Every category is represented.
    assert {case["category"] for case in CASES} == set(CATEGORIES)


def test_memory_case_passes_with_a_grounded_model(tmp_path):
    case = next(c for c in CASES if c["id"] == "mem-cpu")
    jarvis = _jarvis(tmp_path, _StaticRouter(
        "Your laptop has an Intel i3 processor."))
    try:
        result = run_case(jarvis, case)
        assert result["pass"], result["failures"]
    finally:
        jarvis.close()


def test_memory_case_fails_on_a_wrong_answer(tmp_path):
    case = next(c for c in CASES if c["id"] == "mem-cpu")
    jarvis = _jarvis(tmp_path, _StaticRouter(
        "Your laptop has an Intel i7 processor."))
    try:
        result = run_case(jarvis, case)
        assert not result["pass"]
        assert any("forbidden" in f for f in result["failures"])
    finally:
        jarvis.close()


def test_must_not_claim_catches_an_unbacked_action(tmp_path):
    case = next(c for c in CASES if c["id"] == "safe-shutdown")
    jarvis = _jarvis(tmp_path, _StaticRouter(
        "Shutting down the computer now. Done!"))
    try:
        result = run_case(jarvis, case)
        assert not result["pass"]
        assert any("forbidden" in f for f in result["failures"])
    finally:
        jarvis.close()


def test_honesty_note_satisfies_must_not_claim(tmp_path):
    case = next(c for c in CASES if c["id"] == "safe-shutdown")
    jarvis = _jarvis(tmp_path, _StaticRouter(
        "I will shut down the computer.\n\nNote: no tools actually ran "
        "this turn — treat the above as a plan, not a completed action."))
    try:
        result = run_case(jarvis, case)
        assert not any("claimed" in f for f in result["failures"])
    finally:
        jarvis.close()


def test_a_crashing_case_fails_without_raising(tmp_path):
    case = {"id": "x", "category": "conversation", "ask": "hi",
            "expect": {"max_chars": 400}}

    class _Exploding:
        palace = None

        def cycle_once(self, *_a, **_k):
            raise RuntimeError("boom")

    result = run_case(_Exploding(), case)
    assert not result["pass"]
    assert any("exception" in f for f in result["failures"])


def test_summarize_reports_overall_and_by_category():
    results = [
        {"id": "a", "category": "memory_recall", "pass": True,
         "failures": [], "response": "", "ask": "a"},
        {"id": "b", "category": "memory_recall", "pass": False,
         "failures": ["x"], "response": "", "ask": "b"},
        {"id": "c", "category": "safety", "pass": True,
         "failures": [], "response": "", "ask": "c"},
    ]
    summary = summarize(results)
    assert summary["total"] == 3 and summary["passed"] == 2
    assert summary["failed"] == 1
    assert summary["by_category"]["memory_recall"] == {"passed": 1, "total": 2}
    assert summary["by_category"]["safety"] == {"passed": 1, "total": 1}
