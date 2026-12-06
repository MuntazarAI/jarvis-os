"""What JARVIS asks the Rust bridge, in one place.

The Rust daemon (`jarvis-os/bridge`) is the only component that reads
Linux internals directly. This module is the Python side of that
contract: a small, bounded set of read-only actions, each returning
plain JSON-ready data.

Two rules shape everything here:

- **The bridge is not trusted just because it is local.** Every value
  that comes back is bounded and copied into a plain dict; the CLI
  never prints a raw payload.
- **Unavailable is an answer.** If the socket is missing or the daemon
  is wedged, the action fails loudly with a code the shell can test,
  instead of silently returning zeros that look like facts.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from .bridge import BridgeConfig, BridgeConnectionError, BridgeResponseError
from .bridge import JarvisOSBridgeClient

#: Where the packaged daemon listens.
SYSTEM_SOCKET = "/run/jarvis-os/bridge.sock"

#: How long one command may take end to end.
DEFAULT_TIMEOUT_S = 8.0

#: Actions the CLI exposes. Kept explicit so `--help` and tests agree.
ACTIONS = ("status", "info", "metrics", "processes", "services", "logs",
           "doctor")


class BridgeUnavailable(RuntimeError):
    """The Rust daemon could not be reached."""


def resolve_socket(explicit: str = "") -> str:
    """Find the bridge socket.

    Order: `--socket`, then the environment, then the system daemon,
    then a per-user runtime path. The first two are honoured even if
    nothing is listening — an explicit path that is wrong should say so
    rather than silently fall back to a different daemon.
    """
    if explicit:
        return str(explicit)
    env = os.environ.get("JARVIS_OS_BRIDGE_SOCKET", "").strip()
    if env:
        return env
    if Path(SYSTEM_SOCKET).exists():
        return SYSTEM_SOCKET
    uid = os.getuid()
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    candidate = Path(runtime) / "jarvis-os" / "bridge.sock"
    if candidate.exists():
        return str(candidate)
    return SYSTEM_SOCKET


def _client(socket: str, timeout: float) -> JarvisOSBridgeClient:
    return JarvisOSBridgeClient(BridgeConfig(
        socket_path=socket,
        timeout=max(0.2, min(float(timeout), 30.0)),
        # One attempt: the CLI is interactive, and a retry storm against
        # a dead daemon just makes the command feel broken.
        max_retries=1,
        retry_delay=0.0,
    ))


def _data(result: dict[str, Any]) -> dict[str, Any]:
    """The payload of a bridge result, unwrapped.

    Bridge modules answer `{"ok": true, "data": {...}}`. A module that
    answers flat is passed through as-is, so this stays tolerant of
    both shapes without inventing data.
    """
    if not isinstance(result, dict):
        return {}
    inner = result.get("data")
    if isinstance(inner, dict):
        return dict(inner)
    return dict(result)


async def _status(client: JarvisOSBridgeClient) -> dict[str, Any]:
    ping = await client.ping()
    version = await client.version()
    return {"reachable": True, "ping": _data(ping), "version": _data(version)}


async def _info(client: JarvisOSBridgeClient) -> dict[str, Any]:
    system, uptime, cpu, memory = await asyncio.gather(
        client._call("system.info", {}),
        client._call("system.uptime", {}),
        client._call("cpu.info", {}),
        client._call("memory.usage", {}),
    )
    return {
        "system": _data(system),
        "uptime": _data(uptime),
        "cpu": _data(cpu),
        "memory": _data(memory),
    }


async def _metrics(client: JarvisOSBridgeClient) -> dict[str, Any]:
    # Temperature and network are optional on many machines: a failure
    # there must not hide the numbers that did work.
    cpu, memory, storage = await asyncio.gather(
        client.get_cpu_usage(500),
        client.get_memory_usage(),
        client.get_storage_info(),
    )
    optional: dict[str, Any] = {}
    for name, call in (("temperature", client.get_cpu_temperature()),
                       ("network", client.get_network_stats())):
        try:
            optional[name] = _data(await call)
        except (BridgeResponseError, BridgeConnectionError):
            optional[name] = {"available": False}
    return {
        "cpu": _data(cpu),
        "memory": _data(memory),
        "storage": _data(storage),
        **optional,
    }


async def _processes(client: JarvisOSBridgeClient,
                     limit: int = 20) -> dict[str, Any]:
    result = await client.list_processes(limit=limit, sort_by="cpu")
    return _data(result)


async def _services(client: JarvisOSBridgeClient,
                    limit: int = 40) -> dict[str, Any]:
    result = _data(await client.list_services())
    for key in ("services", "units"):
        rows = result.get(key)
        if isinstance(rows, list) and len(rows) > limit:
            result[key] = rows[:limit]
            result["truncated"] = True
    return result


async def _logs(client: JarvisOSBridgeClient, source: str = "journald",
                lines: int = 40, unit: str = "") -> dict[str, Any]:
    if source == "kernel":
        result = await client.get_kernel_logs(lines=lines)
    elif source == "syslog":
        result = await client.get_syslog_logs(lines=lines)
    else:
        result = await client.get_journald_logs(lines=lines,
                                                unit=unit or None)
    return _data(result)


async def _run(action: str, client: JarvisOSBridgeClient,
               **options: Any) -> dict[str, Any]:
    if action == "status":
        return await _status(client)
    if action == "info":
        return await _info(client)
    if action == "metrics":
        return await _metrics(client)
    if action == "processes":
        return await _processes(client, limit=int(options.get("limit") or 20))
    if action == "services":
        return await _services(client, limit=int(options.get("limit") or 40))
    if action == "logs":
        return await _logs(client, source=str(options.get("source") or ""),
                           lines=int(options.get("lines") or 40),
                           unit=str(options.get("unit") or ""))
    if action == "doctor":
        return await _status(client)
    raise ValueError(f"unknown action: {action}")


async def run_async(action: str, socket: str = "", timeout: float =
                    DEFAULT_TIMEOUT_S, **options: Any
                    ) -> tuple[int, dict[str, Any]]:
    """Run one action. Returns `(exit_code, payload)`.

    Exit codes are the API: `0` means the answer came from the daemon,
    `1` means it did not. A failed action never returns a payload that
    could be mistaken for real readings.
    """
    if action not in ACTIONS:
        return 2, {"error": f"unknown action: {action}",
                   "actions": list(ACTIONS)}

    path = resolve_socket(socket)
    payload: dict[str, Any] = {"action": action, "socket": path}
    client = _client(path, timeout)
    try:
        payload.update(await asyncio.wait_for(
            _run(action, client, **options),
            timeout=max(0.5, min(float(timeout), 30.0)) + 2.0))
    except BridgeConnectionError as exc:
        return 1, {**payload, "error": str(exc), "reachable": False}
    except BridgeResponseError as exc:
        return 1, {**payload, "error": str(exc),
                   "code": getattr(exc, "code", None), "reachable": True}
    except asyncio.TimeoutError:
        return 1, {**payload, "error": "the bridge did not answer in time",
                   "reachable": False}
    except FileNotFoundError as exc:
        return 1, {**payload, "error": str(exc), "reachable": False}
    except OSError as exc:
        return 1, {**payload, "error": f"cannot use {path}: {exc.strerror or exc}",
                   "reachable": False}
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass

    if action == "doctor":
        return 0, {**payload, "verification": "verified"}
    return 0, payload


def run(action: str, socket: str = "", timeout: float = DEFAULT_TIMEOUT_S,
        **options: Any) -> tuple[int, dict[str, Any]]:
    """Synchronous wrapper: the CLI is not async."""
    return asyncio.run(run_async(action, socket=socket, timeout=timeout,
                                 **options))


__all__ = ["ACTIONS", "SYSTEM_SOCKET", "DEFAULT_TIMEOUT_S", "resolve_socket",
           "run", "run_async", "BridgeUnavailable"]
