"""The platform's safety rails: budget, lockout, recovery, install.

Deterministic: a fake JARVIS, a tmp root, no network and no model.
"""

from __future__ import annotations

import json
from pathlib import Path

from jarvis.cli import INSTALL_UNITS
from jarvis.platform.accounts import RECOVERY_CODE_COUNT, parse_cookies
from jarvis.platform.routes import LOGIN_WINDOW_S, Platform

PASSWORD = "a very long password"
NEW_PASSWORD = "an even longer password"


class _FakeJarvis:
    def __init__(self, reply: str = "I am JARVIS.") -> None:
        self.reply = reply
        self.seen: list[str] = []
        self.sessions: list[str] = []
        self.cycle = 0

    def cycle_once(self, text: str, source: str = "user", session_id: str = "",
                   history=None):
        self.seen.append(text)
        self.sessions.append(session_id)
        self.cycle += 1
        from jarvis.core.loop import CycleResult
        return CycleResult(cycle=self.cycle, input_text=text,
                           response=self.reply, intent="chat")

    def close(self) -> None:
        pass


def _signup(platform: Platform, email: str = "muntazar@example.com") -> dict:
    code, payload = platform.handle(
        "POST", "/api/signup", json.dumps(
            {"email": email, "password": PASSWORD}).encode(), {})
    assert code == 200
    return payload


def _headers(platform: Platform, email: str = "muntazar@example.com",
             password: str = PASSWORD) -> dict[str, str]:
    user = platform.users.authenticate(email, password)
    token, _ = platform.sessions.create(user["id"])
    return {"cookie": f"jarvis_session={token}"}


def _fake_space(platform: Platform, email: str = "muntazar@example.com",
                monkeypatch=None) -> tuple:
    user_id = platform.users.get_by_email(email)["id"]
    space = platform.spaces.space(user_id)
    fake = _FakeJarvis()
    monkeypatch.setattr(type(space), "jarvis", lambda self: fake)
    return space, fake


def test_chat_gives_the_loop_the_conversation_id(tmp_path, monkeypatch):
    platform = Platform(tmp_path / "platform", speak=False)
    try:
        _signup(platform)
        space, fake = _fake_space(platform, monkeypatch=monkeypatch)
        headers = _headers(platform)
        code, payload = platform.handle(
            "POST", "/api/chat",
            json.dumps({"message": "hello"}).encode(), headers)
        assert code == 200
        assert fake.sessions == [payload["conversation_id"]]
    finally:
        platform.close()


def test_daily_budget_stops_one_person(tmp_path, monkeypatch):
    platform = Platform(tmp_path / "platform", speak=False)
    platform.messages_per_day = 2
    try:
        _signup(platform)
        _fake_space(platform, monkeypatch=monkeypatch)
        headers = _headers(platform)
        codes = [platform.handle(
            "POST", "/api/chat", json.dumps({"message": "hi"}).encode(),
            headers)[0] for _ in range(3)]
        assert codes == [200, 200, 429]
        code, payload = platform.handle(
            "POST", "/api/chat", json.dumps({"message": "hi"}).encode(),
            headers)
        assert code == 429
        assert "today" in payload["error"]
    finally:
        platform.close()


def test_login_is_locked_after_repeated_failures(tmp_path):
    platform = Platform(tmp_path / "platform", speak=False)
    now = [1000.0]
    platform._clock = lambda: now[0]
    platform.login_max_failures = 3
    try:
        _signup(platform)
        wrong = json.dumps({"email": "muntazar@example.com",
                            "password": "wrong password"}).encode()
        for _ in range(3):
            assert platform.handle("POST", "/api/login", wrong, {})[0] == 401
        good = json.dumps({"email": "muntazar@example.com",
                           "password": PASSWORD}).encode()
        # Even the right password waits while the lockout holds.
        assert platform.handle("POST", "/api/login", good, {})[0] == 429
        now[0] += LOGIN_WINDOW_S + 1
        assert platform.handle("POST", "/api/login", good, {})[0] == 200
    finally:
        platform.close()


def test_a_recovery_code_changes_the_password_once(tmp_path):
    platform = Platform(tmp_path / "platform", speak=False)
    try:
        payload = _signup(platform)
        codes = payload["recovery_codes"]
        assert len(codes) == RECOVERY_CODE_COUNT
        # The codes are shown once and never stored in the clear.
        raw = (platform.root / "users.json").read_text(encoding="utf-8")
        assert codes[0] not in raw
        old_token = parse_cookies(payload["set_cookie"])["jarvis_session"]
        old_headers = {"cookie": f"jarvis_session={old_token}"}
        code, _ = platform.handle(
            "POST", "/api/account/recover", json.dumps({
                "email": "muntazar@example.com", "code": codes[0],
                "new_password": NEW_PASSWORD}).encode(), {})
        assert code == 200
        # The recovered account starts fresh: old sessions are gone.
        assert platform.handle("GET", "/api/me", b"", old_headers)[0] == 401
        assert platform.users.authenticate(
            "muntazar@example.com", PASSWORD) is None
        assert platform.users.authenticate(
            "muntazar@example.com", NEW_PASSWORD) is not None
        # A recovery code is single-use.
        code, _ = platform.handle(
            "POST", "/api/account/recover", json.dumps({
                "email": "muntazar@example.com", "code": codes[0],
                "new_password": "a third long password"}).encode(), {})
        assert code == 400
    finally:
        platform.close()


def test_install_includes_the_platform_service():
    root = Path(__file__).resolve().parent.parent
    units = dict(INSTALL_UNITS)
    assert "jarvis-platform.service" in units
    unit = root / units["jarvis-platform.service"]
    assert unit.exists()
    text = unit.read_text(encoding="utf-8")
    assert "platform serve" in text
    assert "127.0.0.1" in text


def test_recovery_guessing_is_slowed_down(tmp_path):
    platform = Platform(tmp_path / "platform", speak=False)
    platform.login_max_failures = 3
    try:
        payload = _signup(platform)
        wrong = json.dumps({"email": "muntazar@example.com",
                            "code": "000000000000",
                            "new_password": NEW_PASSWORD}).encode()
        for _ in range(3):
            assert platform.handle(
                "POST", "/api/account/recover", wrong, {})[0] == 400
        # The right code waits too, once the lockout is reached.
        good = json.dumps({"email": "muntazar@example.com",
                           "code": payload["recovery_codes"][0],
                           "new_password": NEW_PASSWORD}).encode()
        assert platform.handle(
            "POST", "/api/account/recover", good, {})[0] == 429
    finally:
        platform.close()


def test_restart_limits_are_in_the_unit_section():
    """`StartLimit*` belongs in [Unit]; systemd silently ignores it in
    [Service], so the bounded-restart guard never applied."""
    root = Path(__file__).resolve().parent.parent
    units = sorted((root / "systemd").glob("*.service"))
    assert units
    for unit in units:
        section = ""
        for line in unit.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("[") and line.endswith("]"):
                section = line
            elif line.startswith("StartLimit"):
                assert section == "[Unit]", (
                    f"{unit.name}: {line} is in {section}, not [Unit]")
