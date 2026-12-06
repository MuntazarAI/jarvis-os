"""Accounts for the public JARVIS platform.

People sign up, sign in and get their own JARVIS. This module owns
the two things that make that safe:

- **Passwords**: scrypt with a per-user salt (stdlib, no third-party
  crypto). The hash is never written to a log or returned by an API.
- **Sessions**: server-side session ids in an `HttpOnly` cookie, so a
  session can be revoked the moment it looks wrong.

The store is a plain JSON file. It is small, it is inspectable, and it
can be reverted — the same rule the rest of JARVIS follows.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

#: A password hash costs this much memory; slow enough to hurt a
#: brute-force, cheap enough for a sign-up form.
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1

#: How long a session stays valid.
SESSION_TTL_S = 7 * 24 * 3600

#: Emails are used as a login name and for nothing else.
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s.]+\.[^@\s]{2,}$")

#: A password has to be long enough to matter.
MIN_PASSWORD_LEN = 10

#: One-time recovery codes handed out at sign-up. There is no email
#: service in this build, so a code is the whole recovery story.
RECOVERY_CODE_COUNT = 8

#: 48 bits, written as three groups of four hex digits. High enough
#: that a salted SHA-256 is fine for a single-use code; a password
#: still costs scrypt.
RECOVERY_CODE_BYTES = 6


def new_recovery_code() -> str:
    raw = secrets.token_hex(RECOVERY_CODE_BYTES)
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def normalize_recovery_code(code: str) -> str:
    """Lower-case, hex only: a person may type spaces or capitals."""
    return re.sub(r"[^0-9a-f]", "", str(code or "").lower())


def recovery_digest(code: str, salt: str) -> str:
    """Keyed digest of a one-time recovery code.

    This is deliberately not a password hash. The code is 48 random
    bits handed to the person once; a salted HMAC-SHA-256 is the right
    primitive for comparing such a token, and costs a brute-force far
    more than the token's entropy allows. Passwords still go through
    scrypt in `hash_password`.
    """
    normalized = normalize_recovery_code(code)
    return hmac.new(salt.encode("utf-8"), normalized.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def new_recovery_set(count: int = RECOVERY_CODE_COUNT
                     ) -> tuple[list[str], list[dict[str, str]]]:
    """(codes to show once, salted hashes to store)."""
    plain: list[str] = []
    stored: list[dict[str, str]] = []
    for _ in range(max(1, int(count))):
        code = new_recovery_code()
        salt = secrets.token_hex(8)
        plain.append(code)
        stored.append({"salt": salt, "hash": recovery_digest(code, salt)})
    return plain, stored


def normalize_email(email: str) -> str:
    """Lower-cased, trimmed email. The login name."""
    return str(email or "").strip().lower()


def valid_email(email: str) -> bool:
    return bool(EMAIL_PATTERN.match(normalize_email(email)))


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    """(salt_hex, hash_hex) for a password."""
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                            n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                            maxmem=SCRYPT_N * SCRYPT_R * 256)
    return salt.hex(), digest.hex()


def verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    """Is this the right password? Constant-time comparison."""
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    try:
        _, candidate = hash_password(password, salt)
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(candidate, str(hash_hex or ""))


def new_user_id() -> str:
    """An opaque user id (never the email, never sequential)."""
    return "u-" + secrets.token_hex(8)


class UserStore:
    """The people who have an account."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.path = self.root / "users.json"
        # RLock: resolve() drops an expired session while it holds
        # the lock, so the lock has to be re-entrant.
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(data, indent=2, sort_keys=True),
                        encoding="utf-8")
        temp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def create(self, email: str, password: str) -> dict[str, Any]:
        """Create an account. Raises ValueError with a readable reason."""
        email = normalize_email(email)
        if not valid_email(email):
            raise ValueError("that does not look like an email address")
        if len(str(password or "")) < MIN_PASSWORD_LEN:
            raise ValueError(
                f"the password needs at least {MIN_PASSWORD_LEN} characters")
        with self._lock:
            users = self._load()
            if email in users:
                raise ValueError("there is already an account with that email")
            salt, digest = hash_password(password)
            codes, recovery = new_recovery_set()
            user = {
                "id": new_user_id(),
                "email": email,
                "salt": salt,
                "hash": digest,
                "recovery": recovery,
                "created_at": time.time(),
                "last_seen": time.time(),
            }
            users[email] = user
            self._save(users)
        return {"id": user["id"], "email": user["email"],
                "recovery_codes": codes}

    def authenticate(self, email: str, password: str) -> dict[str, Any] | None:
        """The account for these credentials, or None."""
        email = normalize_email(email)
        with self._lock:
            users = self._load()
            user = users.get(email)
            if not isinstance(user, dict):
                # Spend the time anyway: an unknown email must not be
                # faster than a wrong password.
                hash_password(str(password or ""))
                return None
            if not verify_password(str(password or ""), user.get("salt", ""),
                                   user.get("hash", "")):
                return None
            user["last_seen"] = time.time()
            self._save(users)
            return {"id": user["id"], "email": user["email"]}

    def get(self, user_id: str) -> dict[str, Any] | None:
        """The account with this id (no password material)."""
        with self._lock:
            for user in self._load().values():
                if isinstance(user, dict) and user.get("id") == user_id:
                    return {"id": user["id"], "email": user["email"],
                            "created_at": user.get("created_at", 0)}
        return None

    def get_by_email(self, email: str) -> dict[str, Any] | None:
        """The account with this email (no password material)."""
        email = normalize_email(email)
        with self._lock:
            user = self._load().get(email)
            if not isinstance(user, dict):
                return None
            return {"id": user["id"], "email": user["email"],
                    "created_at": user.get("created_at", 0)}

    def change_password(self, email: str, old_password: str,
                        new_password: str) -> bool:
        """Replace a password. The old one must be right."""
        email = normalize_email(email)
        if len(str(new_password or "")) < MIN_PASSWORD_LEN:
            raise ValueError(
                f"the password needs at least {MIN_PASSWORD_LEN} characters")
        with self._lock:
            users = self._load()
            user = users.get(email)
            if not isinstance(user, dict):
                return False
            if not verify_password(str(old_password or ""),
                                   user.get("salt", ""), user.get("hash", "")):
                return False
            salt, digest = hash_password(str(new_password))
            user["salt"] = salt
            user["hash"] = digest
            users[email] = user
            self._save(users)
            return True

    def recover(self, email: str, code: str,
                new_password: str) -> bool:
        """Set a new password with a one-time recovery code.

        The code is consumed on success. Stored codes are salted
        SHA-256 of the normalized text; comparison is constant-time.
        """
        email = normalize_email(email)
        if len(str(new_password or "")) < MIN_PASSWORD_LEN:
            raise ValueError(
                f"the password needs at least {MIN_PASSWORD_LEN} characters")
        normalized = normalize_recovery_code(code)
        if not normalized:
            return False
        with self._lock:
            users = self._load()
            user = users.get(email)
            if not isinstance(user, dict):
                # Spend comparable work, then fail the same way.
                recovery_digest(normalized, "0" * 16)
                return False
            entries = user.get("recovery") or []
            if not isinstance(entries, list):
                return False
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    continue
                salt = str(entry.get("salt") or "")
                expected = str(entry.get("hash") or "")
                if not salt or not expected:
                    continue
                if hmac.compare_digest(recovery_digest(normalized, salt),
                                       expected):
                    salt_hex, digest = hash_password(new_password)
                    user["salt"] = salt_hex
                    user["hash"] = digest
                    remaining = list(entries)
                    remaining.pop(index)
                    user["recovery"] = remaining
                    users[email] = user
                    self._save(users)
                    return True
            return False

    def delete(self, user_id: str) -> bool:
        """Remove the account. Returns False when there was none."""
        with self._lock:
            users = self._load()
            gone = [email for email, user in users.items()
                    if isinstance(user, dict) and user.get("id") == user_id]
            if not gone:
                return False
            for email in gone:
                users.pop(email, None)
            self._save(users)
            return True

    def count(self) -> int:
        with self._lock:
            return len(self._load())


class SessionStore:
    """Server-side sessions. The cookie carries only the id."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.path = self.root / "sessions.json"
        # RLock: resolve() drops an expired session while it holds
        # the lock, so the lock has to be re-entrant.
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(data, indent=2, sort_keys=True),
                        encoding="utf-8")
        temp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def create(self, user_id: str,
               ttl_s: float = SESSION_TTL_S) -> tuple[str, float]:
        """(session_id, expires_at) for a new session."""
        token = secrets.token_urlsafe(32)
        expires = time.time() + ttl_s
        with self._lock:
            sessions = self._load()
            now = time.time()
            for key, value in list(sessions.items()):
                if not isinstance(value, dict) or \
                        float(value.get("expires_at", 0)) < now:
                    sessions.pop(key, None)
            sessions[token] = {"user_id": user_id, "created_at": now,
                               "expires_at": expires}
            self._save(sessions)
        return token, expires

    def resolve(self, token: str) -> str | None:
        """The user id behind a session id, or None."""
        if not token:
            return None
        with self._lock:
            session = self._load().get(token)
            if not isinstance(session, dict):
                return None
            if float(session.get("expires_at", 0)) < time.time():
                self.drop(token)
                return None
            user_id = str(session.get("user_id") or "")
            return user_id or None

    def drop(self, token: str) -> bool:
        """Revoke a session."""
        if not token:
            return False
        with self._lock:
            sessions = self._load()
            if token not in sessions:
                return False
            sessions.pop(token, None)
            self._save(sessions)
            return True

    def drop_user(self, user_id: str) -> int:
        """Revoke every session of a user. Returns how many."""
        with self._lock:
            sessions = self._load()
            gone = [key for key, value in sessions.items()
                    if isinstance(value, dict)
                    and value.get("user_id") == user_id]
            for key in gone:
                sessions.pop(key, None)
            if gone:
                self._save(sessions)
            return len(gone)


def new_cookie(name: str, value: str, *, max_age: int = SESSION_TTL_S,
               secure: bool = False) -> str:
    """A session cookie. HttpOnly so scripts cannot read it."""
    parts = [f"{name}={value}", "Path=/", "HttpOnly",
             f"Max-Age={int(max_age)}", "SameSite=Lax"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def parse_cookies(header: str) -> dict[str, str]:
    """The cookies in a request header."""
    out: dict[str, str] = {}
    for part in str(header or "").split(";"):
        if "=" not in part:
            continue
        name, _, value = part.partition("=")
        out[name.strip()] = value.strip()
    return out


def sign_token(payload: str, secret: str) -> str:
    """A signed value (used for anything that must not be editable)."""
    mac = hmac.new(secret.encode(), payload.encode(),
                   hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


__all__ = ["UserStore", "SessionStore", "hash_password", "verify_password",
           "normalize_email", "valid_email", "new_user_id", "new_cookie",
           "parse_cookies", "sign_token", "SESSION_TTL_S", "MIN_PASSWORD_LEN",
           "RECOVERY_CODE_COUNT", "new_recovery_code", "new_recovery_set",
           "normalize_recovery_code", "recovery_digest"]
