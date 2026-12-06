"""The Rust bridge, as JARVIS uses it.

Deterministic: a fake JSON-RPC server on a real Unix socket. No Rust
build, no network, no root, no models.

What these tests are protecting:
- the client speaks the daemon's actual wire format (newline JSON-RPC);
- a missing or dead daemon is a loud failure, never fake zeroes;
- concurrent calls share one connection (the bug that made
  `jarvis os info` die with "readuntil() called while another
  coroutine is already waiting");
- request arguments are bounded before they reach the daemon;
- importing the client does not drag PyTorch in.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from jarvis.os import actions
from jarvis.os.bridge import (MAX_LOG_LINES, MAX_PROCESSES, BridgeConfig,
                              BridgeConnectionError, JarvisOSBridgeClient)

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeBridge:
    """A Unix-socket JSON-RPC server that records what it was asked."""

    def __init__(self, socket_path: str, fail: bool = False) -> None:
        self.socket_path = socket_path
        self.fail = fail
        self.seen: list[dict] = []
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self._stop = threading.Event()

    def __enter__(self) -> "_FakeBridge":
        if Path(self.socket_path).exists():
            os.unlink(self.socket_path)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(self.socket_path)
        self._sock.listen(8)
        self._sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        if self._sock:
            self._sock.close()
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except (socket.timeout, OSError):
                continue
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            reader = conn.makefile("rb")
            for line in reader:
                if self._stop.is_set():
                    return
                try:
                    request = json.loads(line.decode())
                except json.JSONDecodeError:
                    return
                self.seen.append(request)
                conn.sendall((json.dumps(self._reply(request)) + "\n").encode())

    def _reply(self, request: dict) -> dict:
        method = request.get("method", "")
        base = {"jsonrpc": "2.0", "id": request.get("id")}
        if self.fail:
            return {**base, "result": None,
                    "error": {"code": -32000, "message": "boom"}}
        result = self._result(method, request.get("params") or {})
        return {**base, "result": result, "error": None}

    @staticmethod
    def _result(method: str, params: dict) -> dict:
        if method == "bridge.ping":
            return {"status": "ok", "timestamp": "2026-01-01T00:00:00Z"}
        if method == "bridge.version":
            return {"bridge": "9.9.9", "protocol": "1.0"}
        if method == "system.info":
            return {"ok": True, "data": {
                "hostname": "testbox", "kernel": "6.0-test",
                "os_release": "Fedora Linux 45", "architecture": "x86_64"}}
        if method == "system.uptime":
            return {"ok": True, "data": {"uptime_seconds": 3600.0}}
        if method == "cpu.info":
            return {"ok": True, "data": {"cores": 4, "model_name": "Fake CPU"}}
        if method == "memory.usage":
            return {"ok": True, "data": {"total_bytes": 8 * 1024 ** 3,
                                         "available_bytes": 2 * 1024 ** 3,
                                         "used_bytes": 6 * 1024 ** 3}}
        if method == "process.list":
            count = int(params.get("limit", 3))
            return {"ok": True, "data": {
                "count": count,
                "processes": [{"pid": i, "name": f"proc{i}",
                               "cpu_percent": 0.0} for i in range(count)]}}
        if method == "logs.journald":
            count = int(params.get("lines", 2))
            return {"ok": True, "data": {
                "count": count,
                "entries": [{"MESSAGE": f"line {i}"} for i in range(count)]}}
        return {"ok": False, "error": f"unknown {method}"}


def _socket_path(tmp_path: Path) -> str:
    """A short, unique socket path.

    AF_UNIX paths are capped near 108 bytes, and pytest's tmp dirs are
    long. `tempfile.mktemp` would be racy (the name is chosen, then the
    socket is created later), so derive a name that cannot collide:
    process id + a hash of the caller's own tmp dir.
    """
    import hashlib
    digest = hashlib.sha256(str(tmp_path).encode()).hexdigest()[:12]
    return str(Path(tempfile.gettempdir()) / f"jb-{os.getpid()}-{digest}.sock")


# -- the client ----------------------------------------------------------

def test_ping_and_version_round_trip(tmp_path):
    path = _socket_path(tmp_path)
    with _FakeBridge(path) as bridge:
        client = JarvisOSBridgeClient(BridgeConfig(socket_path=path,
                                                  timeout=3.0))

        async def go():
            try:
                return await client.ping(), await client.version()
            finally:
                await client.disconnect()

        ping, version = asyncio.run(go())
        assert ping["status"] == "ok"
        assert version["bridge"] == "9.9.9"
    assert bridge.seen[0]["jsonrpc"] == "2.0"
    assert bridge.seen[0]["method"] == "bridge.ping"


def test_concurrent_calls_share_one_connection(tmp_path):
    """The regression: `info` fires four calls at once."""
    path = _socket_path(tmp_path)
    with _FakeBridge(path) as bridge:
        client = JarvisOSBridgeClient(BridgeConfig(socket_path=path,
                                                   timeout=3.0))

        async def go():
            try:
                return await asyncio.gather(
                    client._call("system.info", {}),
                    client._call("system.uptime", {}),
                    client._call("cpu.info", {}),
                    client._call("memory.usage", {}),
                )
            finally:
                await client.disconnect()

        results = asyncio.run(go())
        assert all(isinstance(item, dict) for item in results)
        assert len(bridge.seen) == 4


def test_a_dead_socket_is_a_loud_error(tmp_path):
    missing = str(tmp_path / "nope.sock")
    client = JarvisOSBridgeClient(BridgeConfig(socket_path=missing,
                                               timeout=1.0, max_retries=1))
    with pytest.raises(BridgeConnectionError):
        asyncio.run(client.ping())


def test_daemon_error_becomes_a_response_error(tmp_path):
    path = _socket_path(tmp_path)
    with _FakeBridge(path, fail=True):
        code, payload = actions.run("status", socket=path, timeout=2.0)
    assert code == 1
    assert "boom" in payload["error"]
    assert payload["reachable"] is True


# -- bounds --------------------------------------------------------------

def test_process_and_log_requests_are_bounded(tmp_path):
    path = _socket_path(tmp_path)
    with _FakeBridge(path) as bridge:
        client = JarvisOSBridgeClient(BridgeConfig(socket_path=path,
                                                   timeout=3.0))

        async def go():
            try:
                await client.list_processes(limit=10 ** 9)
                await client.get_journald_logs(lines=10 ** 9)
            finally:
                await client.disconnect()

        asyncio.run(go())
    by_method = {item["method"]: item for item in bridge.seen}
    assert by_method["process.list"]["params"]["limit"] == MAX_PROCESSES
    assert by_method["logs.journald"]["params"]["lines"] == MAX_LOG_LINES


def test_log_filters_strip_control_characters(tmp_path):
    path = _socket_path(tmp_path)
    with _FakeBridge(path) as bridge:
        client = JarvisOSBridgeClient(BridgeConfig(socket_path=path,
                                                   timeout=3.0))

        async def go():
            try:
                await client.get_journald_logs(lines=1, unit="a\nb\x00c")
            finally:
                await client.disconnect()

        asyncio.run(go())
    unit = bridge.seen[0]["params"]["unit"]
    assert "\n" not in unit and "\x00" not in unit


# -- actions and exit codes ----------------------------------------------

def test_status_returns_zero_and_real_data(tmp_path):
    path = _socket_path(tmp_path)
    with _FakeBridge(path):
        code, payload = actions.run("status", socket=path, timeout=2.0)
    assert code == 0
    assert payload["version"]["bridge"] == "9.9.9"
    assert payload["socket"] == path


def test_missing_daemon_exits_nonzero_without_fake_readings(tmp_path):
    missing = str(tmp_path / "absent.sock")
    for action in ("status", "info", "metrics", "doctor"):
        code, payload = actions.run(action, socket=missing, timeout=1.0)
        assert code == 1, action
        assert payload["reachable"] is False
        # Nothing that looks like a reading may survive a failure.
        assert "system" not in payload and "cpu" not in payload


def test_unknown_action_is_a_usage_error(tmp_path):
    code, payload = actions.run("definitely-not-an-action")
    assert code == 2
    assert "unknown action" in payload["error"]


def test_info_unwraps_the_bridge_envelope(tmp_path):
    path = _socket_path(tmp_path)
    with _FakeBridge(path):
        code, payload = actions.run("info", socket=path, timeout=2.0)
    assert code == 0
    assert payload["system"]["hostname"] == "testbox"
    assert payload["cpu"]["cores"] == 4


# -- packaging -----------------------------------------------------------

def test_importing_the_bridge_does_not_import_torch():
    """The client imported two unused torch symbols; that is 2 GB of
    dependency for reading /proc."""
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys, jarvis.os; print('torch' in sys.modules)"],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-800:]
    assert result.stdout.strip().splitlines()[-1] == "False"


def test_resolve_socket_honours_explicit_path(monkeypatch):
    monkeypatch.setenv("JARVIS_OS_BRIDGE_SOCKET", "/tmp/env.sock")
    assert actions.resolve_socket("/tmp/explicit.sock") == "/tmp/explicit.sock"
    assert actions.resolve_socket("") == "/tmp/env.sock"


def test_the_unit_creates_every_directory_it_writes_to():
    """A `ReadWritePaths` entry that does not exist aborts the start.

    With `ProtectSystem=strict`, systemd fails to build the mount
    namespace and exits 226/NAMESPACE before the binary runs — the
    service never starts, and the only clue is the exit code. Every
    `%t/<name>` the unit writes to must therefore be created by the
    unit itself through `RuntimeDirectory=`.
    """
    unit = REPO_ROOT / "systemd" / "jarvis-os-bridge.service"
    lines = [line.strip() for line in unit.read_text(encoding="utf-8").splitlines()]

    runtime_dirs = {
        value for line in lines
        if line.startswith("RuntimeDirectory=")
        for value in line.split("=", 1)[1].split()
    }
    writable = [
        line.split("=", 1)[1].strip() for line in lines
        if line.startswith("ReadWritePaths=")
    ]
    assert writable, "the unit declares no ReadWritePaths"

    for entry in writable:
        for path in entry.split():
            if path.startswith("-"):
                continue  # the "-" prefix means "ignore if missing"
            if path.startswith("%t/"):
                assert path[len("%t/"):] in runtime_dirs, (
                    f"{path} must be created: add RuntimeDirectory= to the unit")



def test_quiet_install_is_silent_without_a_toolchain(monkeypatch, capsys):
    """`jarvis install` calls this: it must not print or fail loudly."""
    import shutil

    from jarvis import cli

    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert cli._os_install(quiet=True) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_install_without_a_toolchain_explains_itself(capsys, monkeypatch):
    import shutil

    from jarvis import cli

    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert cli._os_install() == 1
    assert "cargo is not installed" in capsys.readouterr().err


def test_uninstall_stops_the_rust_bridge(monkeypatch, tmp_path):
    """`jarvis install` starts the bridge, so uninstall must stop it —
    otherwise it outlives the thing that installed it."""
    from jarvis import cli

    calls: list[list[str]] = []

    def fake_run(cmd, timeout=300.0):
        calls.append(list(cmd))
        return 0, ""

    monkeypatch.setattr(cli, "_install_run", fake_run)
    monkeypatch.setattr(cli.Path, "home", classmethod(lambda cls: tmp_path))

    ok, _ = cli._install_remove_unit()
    assert ok
    assert ["systemctl", "--user", "disable", "--now",
            cli.BRIDGE_UNIT] in calls
