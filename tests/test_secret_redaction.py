"""No secrets in memory.

House rule: "No secrets in logs/traces/memory/snapshots. Scrub tokens
and keys at the boundary; tests must assert absence."

A person may paste a key or a password into a chat. Memory is written
to disk and later quoted back to a model, so the boundary has to
redact it. These tests assert absence, not just shape: the secret is
looked for in the raw file, not only in the parsed value.
"""

from __future__ import annotations

import pytest

from jarvis.memory.palace import MemoryPalace
from jarvis.security.guards import redact_secrets

SECRETS = [
    "password=hunter2",
    "my api_key: sk-live-abcdefghijklmnopqrstuvwxyz",
    "Authorization: Bearer abcdefghijklmnop123456",
    "token=ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "aws AKIAIOSFODNN7EXAMPLE here",
    "nvapi-abcdefghijklmnopqrstuvwxyz012345",
]


@pytest.mark.parametrize("text", SECRETS)
def test_redaction_removes_the_secret(text):
    cleaned = redact_secrets(text)
    assert "[redacted]" in cleaned
    # The secret value itself must be gone.
    for fragment in ("hunter2", "abcdefghijklmnopqrstuvwxyz",
                     "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
                     "AKIAIOSFODNN7EXAMPLE", "abcdefghijklmnop123456"):
        assert fragment not in cleaned or fragment in "[redacted]"


def test_ordinary_prose_is_untouched():
    for text in ("my password manager is bitwarden",
                 "the token expired yesterday",
                 "I prefer tea over coffee",
                 "remember my favorite color is blue"):
        assert redact_secrets(text) == text


def test_a_pasted_secret_never_reaches_the_database(tmp_path):
    db = tmp_path / "memory.db"
    palace = MemoryPalace(str(db))
    try:
        palace.store_conversation("user", "password=hunter2", "s1")
        palace.store_conversation(
            "user", "here is my key sk-live-abcdefghijklmnopqrstuvwxyz", "s1")
        stored = palace.recent_conversation("s1", limit=10)
        text = " ".join(memory.content for memory in stored)
        assert "hunter2" not in text
        assert "sk-live-abcdefghijklmnopqrstuvwxyz" not in text
        assert "[redacted]" in text
        # Absence in the raw file, not just in what we read back.
        raw = db.read_bytes().decode("utf-8", "ignore")
        assert "hunter2" not in raw
        assert "sk-live-abcdefghijklmnopqrstuvwxyz" not in raw
    finally:
        palace.close()


def test_redaction_covers_facts_and_preferences(tmp_path):
    palace = MemoryPalace(str(tmp_path / "memory.db"))
    try:
        palace.store_fact("the wifi password=correcthorsebattery")
        raw = (tmp_path / "memory.db").read_bytes().decode("utf-8", "ignore")
        assert "correcthorsebattery" not in raw
    finally:
        palace.close()


def test_the_chat_log_does_not_keep_a_pasted_secret(tmp_path):
    """Conversation text is written to two places: the memory palace
    and the per-user chat file. Both must be clean."""
    from jarvis.platform.users import UserSpace

    root = tmp_path / "users"
    space = UserSpace("ali", root)
    space.ensure_home()
    conversation = space.new_conversation()
    space.record(conversation["id"], "user",
                 "my password=hunter2 and key sk-live-abcdefghijklmnopqrst")
    written = "".join(path.read_text(encoding="utf-8")
                      for path in root.rglob("*.jsonl"))
    assert "hunter2" not in written
    assert "sk-live-abcdefghijklmnopqrst" not in written
    assert "[redacted]" in written
