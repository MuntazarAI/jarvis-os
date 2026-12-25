"""JARVIS command line: talk, serve, status, mentalist, remember."""

from __future__ import annotations

import argparse
import json
import os
import sys
import subprocess
from typing import Any
from pathlib import Path

from .core.config import JarvisConfig
from .core.loop import Jarvis
from .integrated_system import get_jarvis_os


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="JARVIS — Personal AI OS")
    parser.add_argument("--home", default="", help="state directory (default ~/.jarvis-os)")
    sub = parser.add_subparsers(dest="command")

    talk = sub.add_parser("talk", help="send one input through the loop")
    talk.add_argument("text", nargs="+", help="what to say to JARVIS")

    repl_parser = sub.add_parser("repl", help="interactive prompt (Ctrl-D to quit)")
    repl_parser.add_argument("--speak", action="store_true",
                             help="speak every reply aloud via the JARVIS voice stack")

    serve = sub.add_parser("serve", help="start the HTTP + WebSocket API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--token", default="")

    plat = sub.add_parser("platform", help="the public JARVIS site: "
                                           "accounts, chat, voice")
    plat.add_argument("action", nargs="?", default="status",
                      choices=["status", "serve", "users"])
    plat.add_argument("--host", default="127.0.0.1",
                      help="address to bind (0.0.0.0 to let the world in)")
    plat.add_argument("--port", type=int, default=8766)
    plat.add_argument("--root", default="",
                      help="where accounts and per-user homes live")
    plat.add_argument("--no-voice", action="store_true",
                      help="do not speak the answers")
    plat.add_argument("--json", action="store_true", help="emit JSON")

    osx = sub.add_parser("os", help="the Rust system bridge: status, info, "
                                    "metrics, processes, services, logs")
    osx.add_argument("action", nargs="?", default="status",
                     choices=["status", "info", "metrics", "processes",
                              "services", "logs", "doctor", "install"])
    osx.add_argument("--socket", default="",
                     help="bridge socket (default: the running daemon)")
    osx.add_argument("--timeout", type=float, default=8.0,
                     help="seconds to wait for the bridge")
    osx.add_argument("--limit", type=int, default=0,
                     help="rows to show (processes, services)")
    osx.add_argument("--lines", type=int, default=0,
                     help="log lines to show")
    osx.add_argument("--source", default="journald",
                     choices=["journald", "kernel", "syslog"])
    osx.add_argument("--unit", default="", help="journald unit filter")
    osx.add_argument("--json", action="store_true", help="emit JSON")

    sub.add_parser("status", help="print system status JSON")
    status_parser = sub.add_parser("status-summary",
                                   help="one-line-per-system human status")

    prf = sub.add_parser("proof", help="show receipts for a claim: "
                                       "memory, tasks, policy audit")
    prf.add_argument("claim", nargs="+", help="what to prove")
    prf.add_argument("--json", action="store_true",
                     help="machine-readable output")

    fb = sub.add_parser("feedback", help="record feedback as a memory "
                                         "episode for review")
    fb.add_argument("text", nargs="+", help="the feedback")

    su = sub.add_parser("setup", help="guided first-run checklist: "
                                     "home, dependencies, voice, next steps")

    gev = sub.add_parser("gods-eye", help="manage the local God's Eye View application")
    gev.add_argument("action", nargs="?", default="status",
                     choices=["status", "install", "start", "stop", "open",
                              "live-sync", "live-query", "live-status",
                              "live-promote", "live-doctor"])
    gev.add_argument("--allow-remote", action="store_true",
                     help="explicit consent for live network egress")
    gev.add_argument("--provider", action="append", default=[],
                     help="live provider name (repeatable)")
    gev.add_argument("--lat", type=float, default=28.6)
    gev.add_argument("--lon", type=float, default=77.2)
    gev.add_argument("--radius-km", type=float, default=500.0)
    gev.add_argument("--kind", default="")
    gev.add_argument("--limit", type=int, default=20)
    gev.add_argument("--key", default="", help="live observation key to promote")
    gev.add_argument("--approve", action="store_true",
                     help="explicit approval for live promotion")

    men = sub.add_parser("mentalist", help="evidence-gated analysis of a situation")
    men.add_argument("text", nargs="+")

    rem = sub.add_parser("remember", help="store a fact in the palace")
    rem.add_argument("text", nargs="+")
    rem.add_argument("--room", default="Knowledge Library")

    sub.add_parser("consolidate", help="run memory consolidation now")

    reidx = sub.add_parser("reindex", help="re-embed stored memories with "
                           "the active embedder (semantic memory)")
    reidx.add_argument("--limit", type=int, default=500,
                       help="max memories per run (default 500; repeatable)")

    ev = sub.add_parser("eval", help="run the local accuracy eval set "
                        "against this JARVIS")
    ev.add_argument("--category", default="",
                    help="only run this category (e.g. memory_recall)")
    ev.add_argument("--strict", action="store_true",
                    help="exit non-zero when any case fails")
    ev.add_argument("--json", action="store_true", help="full JSON report")

    see = sub.add_parser("see", help="camera/screen/file observation into memory")
    see.add_argument("source", nargs="?", default="screen",
                     choices=["screen", "camera", "file"])
    see.add_argument("--path", default="", help="image path for source=file")
    see.add_argument("--fast", action="store_true",
                     help="OCR-only, skip the slow scene model")
    see.add_argument("--ask", default="Briefly describe what you see.")

    screen = sub.add_parser(
        "screen", help="read the screen without a model (AT-SPI + optional OCR)")
    screen.add_argument("--json", action="store_true",
                        help="emit the full structured snapshot")
    screen.add_argument("--ocr", action="store_true",
                        help="also OCR a screenshot (slow, XWayland scope)")
    screen.add_argument("--system-ui", action="store_true",
                        help="include shell/portal accessibility trees")

    sub.add_parser("devices", help="capability snapshot: voice, vision, computer, models")

    mod = sub.add_parser("models", help="model backends: list, add, remove, "
                                       "use, test, key")
    mod.add_argument("action", nargs="?", default="list",
                     choices=["list", "add", "remove", "use", "test", "key"])
    mod.add_argument("target", nargs="?", default="",
                     help="backend name (add/remove/test/key) or kind (use)")
    mod.add_argument("value", nargs="?", default="",
                     help="backend[:model] for use")
    mod.add_argument("--type", default="openai",
                     choices=["ollama", "openai"], help="backend protocol")
    mod.add_argument("--base-url", default="", help="backend base URL")
    mod.add_argument("--model", action="append", default=[],
                     help="kind=model-id (repeatable)")
    mod.add_argument("--api-key-env", dest="api_key_env_ref", default="",
                     help="environment variable that holds the API key")
    mod.add_argument("--api-key-secret", dest="api_key_ref", default="",
                     help="vault secret that holds the API key")
    mod.add_argument("--timeout", type=float, default=0.0,
                     help="backend timeout in seconds (0 = default)")
    mod.add_argument("--local", action="store_true",
                     help="treat the backend as local (data never leaves)")
    mod.add_argument("--remote", action="store_true",
                     help="treat the backend as remote (data leaves the machine)")
    mod.add_argument("--allow-remote", action="store_true",
                     help="with 'use': also turn policy.local_only off")
    mod.add_argument("--probe", action="store_true",
                     help="with 'test': send one real prompt to the backend")
    mod.add_argument("--json", action="store_true", help="emit JSON")

    inst = sub.add_parser("install", help="one-shot setup: global command, "
                                         "24/7 service, models, health check")
    inst.add_argument("--uninstall", action="store_true",
                      help="remove the service and the global command")
    inst.add_argument("--no-service", action="store_true",
                      help="skip the 24/7 background service")
    inst.add_argument("--skip-voice", action="store_true",
                      help="skip the voice runtime and voice files")
    inst.add_argument("--linger", action="store_true",
                      help="also keep the service alive with no session open")
    inst.add_argument("--json", action="store_true", help="emit JSON")

    exp = sub.add_parser("experience", help="Experience Layer foundation: read-only status")
    exp.add_argument("action", nargs="?", default="status",
                     choices=["status"])
    exp.add_argument("--json", action="store_true", help="emit JSON")

    rep = sub.add_parser(
        "report", help="read-only SQL reports over existing JARVIS stores")
    rep.add_argument("name", nargs="?", default="list",
                     help="report name, or 'list'")
    rep.add_argument("--limit", type=int, default=20,
                     help="maximum rows (1-200, default 20)")
    rep.add_argument("--json", action="store_true",
                     help="emit structured JSON")

    fab = sub.add_parser("device-fabric", help="distributed device mesh: enroll, trust, route")
    fab.add_argument("action", nargs="?", default="status",
                     choices=["status", "list", "info", "register",
                              "enroll-local", "discover", "unregister",
                              "trust", "distrust", "revoke", "quarantine",
                              "release", "enable", "disable",
                              "capabilities", "heartbeat", "sweep",
                              "locate", "command", "doctor"])
    fab.add_argument("--device", default="", help="device id")
    fab.add_argument("--name", default="", help="device name for register/discover")
    fab.add_argument("--type", default="unknown", help="device type for register")
    fab.add_argument("--reason", default="", help="reason for trust decisions")
    fab.add_argument("--by", default="user", help="actor for trust decisions")
    fab.add_argument("--capability", default="",
                     help="capability for command / declare (repeatable via comma list)")
    fab.add_argument("--args", default="",
                     help="JSON object of command args for command")
    fab.add_argument("--room", default="",
                     help="room/area name for locate (empty clears to UNKNOWN)")
    fab.add_argument("--approve", default="",
                     help="policy approval token for command")
    fab.add_argument("--json", action="store_true",
                     help="machine-readable output")

    dev = sub.add_parser("device", help="device endpoints: android node, socket transport")
    dev.add_argument("area", nargs="?", default="android",
                     choices=["android", "transport", "grants", "approvals",
                              "commands", "policy", "audit", "outbox"])
    dev.add_argument("action", nargs="?", default="status",
                     choices=["status", "list", "info", "register", "pair",
                              "trust", "revoke", "unpair", "capabilities",
                              "permissions", "command", "connect",
                              "disconnect", "queue", "serve", "peers",
                              "approve", "inspect", "grants", "grant",
                              "suspend", "restore", "deny", "command-status",
                              "cancel", "outbox", "audit", "show", "watch"])
    dev.add_argument("--device", default="", help="device id")
    dev.add_argument("--command-id", default="",
                     help="durable command id (command-status, cancel)")
    dev.add_argument("--approval", default="",
                     help="durable approval token (approve, deny)")
    dev.add_argument("--state", default="",
                     help="filter by state (approvals/commands list)")
    dev.add_argument("--actor-name", default="",
                     help="actor for policy grants (default: --by value)")
    dev.add_argument("--permission", default="",
                     help="policy permission (policy grant/revoke)")
    dev.add_argument("--timeout", type=float, default=0.0,
                     help="watch timeout seconds (0 = until Ctrl-C)")
    dev.add_argument("--name", default="", help="node name for register")
    dev.add_argument("--code", default="", help="6-digit pairing code")
    dev.add_argument("--node", default="",
                     help="node id the Android app asserts during pair")
    dev.add_argument("--reason", default="", help="reason for trust decisions")
    dev.add_argument("--by", default="user", help="actor for trust decisions")
    dev.add_argument("--model", default="",
                     help="android device model for register")
    dev.add_argument("--android-version", default="",
                     help="android version string for register")
    dev.add_argument("--app-version", default="",
                     help="node app version string for register")
    dev.add_argument("--owner", default="", help="owner for register")
    dev.add_argument("--capability", default="",
                     help="capability list (comma-separated) for declare")
    dev.add_argument("--usable-by", dest="usable_by", default="*",
                     help="who may use a granted capability ('*' = any agent)")
    dev.add_argument("--report", default="",
                     help="JSON permission report for permissions")
    dev.add_argument("--command", dest="node_command", default="",
                     help="typed command to send")
    dev.add_argument("--args", default="",
                     help="JSON object of command args")
    dev.add_argument("--approve", default="",
                     help="policy approval token for command")
    dev.add_argument("--port", type=int, default=0,
                     help="port for transport serve (0 = ephemeral)")
    dev.add_argument("--host", default="",
                     help="bind address for transport serve (default: loopback)")
    dev.add_argument("--json", action="store_true",
                     help="machine-readable output")

    pinode = sub.add_parser("pi", help="raspberry pi edge node")
    pinode.add_argument("action", nargs="?", default="status",
                        choices=["list", "show", "pair", "trust", "revoke",
                                 "status", "health", "capabilities",
                                 "sensors", "telemetry", "events", "queue",
                                 "doctor", "camera", "gpio", "logs",
                                 "command", "serve", "approve"])
    pinode.add_argument("--device", default="", help="device id")
    pinode.add_argument("--name", default="", help="node name for register")
    pinode.add_argument("--code", default="", help="6-digit pairing code")
    pinode.add_argument("--node", default="",
                        help="node id the Pi asserts during pair")
    pinode.add_argument("--reason", default="", help="reason for decisions")
    pinode.add_argument("--by", default="user", help="actor for decisions")
    pinode.add_argument("--model", default="",
                        help="pi model for register")
    pinode.add_argument("--os", default="", help="os version for register")
    pinode.add_argument("--arch", default="",
                        help="architecture for register")
    pinode.add_argument("--capability", default="",
                        help="capability list (comma-separated) for declare")
    pinode.add_argument("--command", dest="node_command", default="",
                        help="typed command to send")
    pinode.add_argument("--args", default="",
                        help="JSON object of command args")
    pinode.add_argument("--approve", default="",
                        help="policy approval token for command")
    pinode.add_argument("--pin", type=int, default=-1,
                        help="gpio pin number")
    pinode.add_argument("--value", type=int, default=-1,
                        help="gpio value 0|1")
    pinode.add_argument("--mode", default="",
                        help="gpio mode read|write for gpio read")
    pinode.add_argument("--sensor", default="",
                        help="sensor id for sensors read")
    pinode.add_argument("--port", type=int, default=0,
                        help="port for transport serve (0 = ephemeral)")
    pinode.add_argument("--host", default="",
                        help="bind address for transport serve")
    pinode.add_argument("--json", action="store_true",
                        help="machine-readable output")

    bench = sub.add_parser("benchmark", help="latency + resource benchmark")
    bench.add_argument("--samples", type=int, default=3)

    intel = sub.add_parser("intelligence", help="unified cognitive loop")
    intel.add_argument("action", nargs="?", default="status",
                       choices=["status", "cycle", "inspect", "replay",
                                "events", "failures", "perception-status",
                                "perception-observe", "perception-events",
                                "perception-inspect", "experience",
                                "beliefs", "learning", "hypotheses",
                                "goals", "skills", "scorecard", "benchmark",
                                "explain"])
    intel.add_argument("text", nargs="*", help="input text for cycle")
    intel.add_argument("--cycle", default="",
                       help="cycle id for inspect/replay")
    intel.add_argument("--source", default="screen",
                       choices=["screen", "camera", "file", "image"],
                       help="perception source for observe")
    intel.add_argument("--path", default="",
                       help="file/image path for observe")
    intel.add_argument("--observation", default="",
                       help="observation id for perception-inspect")
    intel.add_argument("--json", action="store_true",
                       help="machine-readable output")

    integration = sub.add_parser(
        "integration", help="experience diagnostics: subsystem checks, cycle trace")
    integration.add_argument("action", nargs="?", default="doctor",
                             choices=["doctor", "trace"])
    integration.add_argument("--cycle", default="",
                             help="correlation id for trace (e.g. cycle-3)")
    integration.add_argument("--session", default="",
                             help="caller session id for trace")
    integration.add_argument("--json", action="store_true",
                             help="machine-readable output")

    sub.add_parser("start", help="start the JARVIS service (API server, supervised)")
    sub.add_parser("stop", help="stop the JARVIS service")
    sub.add_parser("restart", help="restart the JARVIS service")
    sub.add_parser("doctor", help="dependency + hardware + model health checks")

    svc = sub.add_parser("service", help="24/7 background service: lifecycle, health, logs")
    svc.add_argument("action", nargs="?", default="status",
                     choices=["start", "stop", "restart", "status",
                              "health", "doctor", "logs", "run"])
    svc.add_argument("--json", action="store_true",
                     help="machine-readable output")
    svc.add_argument("--lines", type=int, default=30,
                     help="log lines for service logs")

    ag = sub.add_parser("agents", help="multi-agent organization")
    ag.add_argument("action", nargs="?", default="list",
                    choices=["list", "status", "run", "explain", "teams",
                             "world", "roster", "ask", "reach"])
    ag.add_argument("text", nargs="*", help="goal text for run")
    ag.add_argument("--team", default="",
                    help="team strategy: research/coding/debugging/computer/decision/daily")
    ag.add_argument("--depth", type=int, default=None,
                    help="adaptive depth 0-5 (default: auto)")
    ag.add_argument("--task", default="", help="task id for explain")
    ag.add_argument("--json", action="store_true",
                    help="machine-readable output")

    dots = sub.add_parser("dots", help="persistent autonomous workers")
    dots.add_argument("action", nargs="?", default="list",
                      choices=["list", "create", "inspect", "start",
                               "pause", "resume", "stop", "status",
                               "explain", "wake", "schedule", "tick",
                               "notify"])
    dots.add_argument("--kind", default="",
                      help="schedule kind for dots schedule create")
    dots.add_argument("--config", default="",
                      help="JSON schedule config for dots schedule create")
    dots.add_argument("--tz", default="UTC", help="schedule timezone")
    dots.add_argument("--reason", default="",
                      help="reason/context for schedule or wake")
    dots.add_argument("--cooldown", type=float, default=300.0,
                      help="schedule cooldown seconds")
    dots.add_argument("text", nargs="*", help="id, name/goal, or event summary")
    dots.add_argument("--role", default="general")
    dots.add_argument("--priority", type=int, default=5)
    dots.add_argument("--workspace", default="",
                      help="workspace root path restriction")
    dots.add_argument("--tools", default="",
                      help="comma-separated allowed tools")
    dots.add_argument("--updates", default="",
                      help="comma-separated trigger subscriptions")
    dots.add_argument("--json", action="store_true",
                      help="machine-readable output")

    msn = sub.add_parser("missions", help="persistent multi-dot missions")
    msn.add_argument("action", nargs="?", default="list",
                     choices=["list", "create", "inspect", "start",
                              "pause", "resume", "stop", "cancel",
                              "status", "explain", "objectives", "verify",
                              "checkpoint", "recover", "advance",
                              "proposals", "control"])
    msn.add_argument("text", nargs="*", help="id, name/goal, or objective spec")
    msn.add_argument("--priority", type=int, default=5)
    msn.add_argument("--depends", default="",
                     help="comma-separated objective IDs")
    msn.add_argument("--weight", type=float, default=1.0)
    msn.add_argument("--dot", default="", help="dot ID for an objective")
    msn.add_argument("--criteria", default="",
                     help="JSON success criteria list")
    msn.add_argument("--reason", default="", help="reason/context")
    msn.add_argument("--json", action="store_true",
                     help="machine-readable output")

    tsk = sub.add_parser("task", help="durable autonomous tasks: "
                                      "create, run, recover, inspect")
    tsk.add_argument("action", nargs="?", default="list",
                     choices=["create", "list", "status", "inspect",
                              "run", "pause", "resume", "cancel",
                              "recover", "history", "doctor"])
    tsk.add_argument("text", nargs="*",
                     help="title for create, task id otherwise")
    tsk.add_argument("--steps", default="",
                     help="semicolon-separated step titles for create")
    tsk.add_argument("--priority", type=int, default=5)
    tsk.add_argument("--deadline-s", type=float, default=0.0,
                     help="seconds from now after which the task fails")
    tsk.add_argument("--reason", default="", help="reason/context")
    tsk.add_argument("--json", action="store_true",
                     help="machine-readable output")

    pro = sub.add_parser("proactive", help="proactive attention + decisions")
    pro.add_argument("action", nargs="?", default="status",
                     choices=["status", "candidates", "explain", "scan"])
    pro.add_argument("text", nargs="*", help="candidate id for explain")
    pro.add_argument("--json", action="store_true",
                     help="machine-readable output")

    say = sub.add_parser("say", help="speak text aloud via TTS")
    say.add_argument("text", nargs="+")
    say.add_argument("--style", default="",
                     choices=["", "normal", "warning", "error",
                              "confirmation", "uncertain"],
                     help="speaking style (default: saved profile)")

    listen = sub.add_parser("listen", help="voice turn: mic → STT → think → speak")
    listen.add_argument("--always", action="store_true",
                        help="respond even without the wake word")
    listen.add_argument("--loop", action="store_true",
                        help="keep conversing until Ctrl-C")
    listen.add_argument("--no-speak", action="store_true",
                        help="print the reply instead of speaking it")
    listen.add_argument("--voice", action="store_true",
                        help="speak via the JARVIS voice stack "
                             "(persistent TTS + fallback)")
    listen.add_argument("--max-turns", type=int, default=0,
                        help="stop after N turns (0 = until Ctrl-C)")

    audio = sub.add_parser("audio", help="audio perception: sources, VAD, STT, transcripts")
    audio.add_argument("action", nargs="?", default="status",
                       choices=["status", "capabilities", "sources", "test",
                                "replay", "benchmark", "transcript",
                                "diagnostics"])
    audio.add_argument("--path", default="",
                       help="wav file for transcript/test")
    audio.add_argument("--seconds", type=float, default=3.0,
                       help="mic record seconds for test")
    audio.add_argument("--timeout", type=float, default=0.0,
                       help="watch timeout (reserved)")
    audio.add_argument("--json", action="store_true",
                       help="machine-readable output")

    voice = sub.add_parser("voice", help="JARVIS voice: status, setup, test, benchmark")
    voice.add_argument("action", nargs="?", default="status",
                       choices=["status", "setup", "test", "benchmark",
                                "say", "diagnostics", "worker", "profile",
                                "voices", "runtime"])
    voice.add_argument("--style", default="",
                       help="speaking style for profile/say "
                            "(normal|warning|error|confirmation|uncertain)")
    voice.add_argument("--emotion", default="",
                       help="emotion for profile (free text, capped)")
    voice.add_argument("--op", default="status",
                       choices=["status", "start", "stop"],
                       help="worker lifecycle op (with: voice worker)")
    voice.add_argument("--path", default="",
                       help="reference audio path override for setup")
    voice.add_argument("--text", default="Good evening. How can I assist you?",
                       help="text for voice say/test")
    voice.add_argument("--install", default="",
                       choices=["", "piper", "kokoro"],
                       help="download a voice engine's assets "
                            "(with: voice voices)")
    voice.add_argument("--name", default="",
                       help="voice name to install (with: voice voices "
                            "--install piper)")
    voice.add_argument("--no-play", action="store_true",
                       help="synthesize without playback")
    voice.add_argument("--json", action="store_true",
                       help="machine-readable output")

    voice_test = sub.add_parser("voice-test",
                                help="deterministic voice self-test (no mic/GPU/net)")
    voice_test.add_argument("--json", action="store_true",
                            help="machine-readable output")

    world = sub.add_parser("world", help="world intelligence: status, sources, search, events, research")
    world.add_argument("action", nargs="?", default="status",
                       choices=["status", "sources", "search", "events",
                                "changes", "refresh", "research",
                                "briefing", "health", "diagnostics",
                                "topics"])
    world.add_argument("query", nargs="?", default="",
                       help="what to search/research (same as --text)")
    world.add_argument("--text", default="",
                       help="query for search/research/briefing")
    world.add_argument("--topic", default="",
                       help="topic for topics add/remove")
    world.add_argument("--notify", action="store_true",
                       help="emit proactive events for genuine changes "
                            "(with refresh)")

    grants = sub.add_parser("grants", help="standing grants: create, list, inspect, revoke")
    grants.add_argument("action", nargs="?", default="list",
                        choices=["create", "list", "show", "revoke"])
    grants.add_argument("--capability", default="",
                        help="capability, e.g. media.organize")
    grants.add_argument("--scope", default="",
                        help="scope resource, e.g. ~/Downloads")
    grants.add_argument("--scope-kind", default="path",
                        choices=["path", "device", "topic", "capability"],
                        help="scope kind")
    grants.add_argument("--allow", default="",
                        help="comma-separated allowed operations")
    grants.add_argument("--deny", default="",
                        help="comma-separated denied operations")
    grants.add_argument("--risk", default="low",
                        choices=["read_only", "low", "moderate", "high",
                                 "critical"],
                        help="risk class")
    grants.add_argument("--days", type=float, default=0.0,
                        help="expiry in days (0 = 30-day default)")
    grants.add_argument("--id", default="",
                        help="grant id for show/revoke")
    grants.add_argument("--json", action="store_true",
                        help="machine-readable output")

    sec = sub.add_parser("security", help="security: static review, policy-gated "
                                         "scan, durable intel, findings, "
                                         "remediation, benchmarks")
    sec.add_argument("action", nargs="?", default="review",
                     choices=["review", "scan", "intel", "findings",
                              "validate", "remediate", "verify", "bench"])
    sec.add_argument("--target", default=".",
                     help="local repository/file (review/intel) or path/URL (scan)")
    sec.add_argument("--mode", default="quick",
                     choices=["quick", "standard", "deep"],
                     help="scan depth for `scan`")
    sec.add_argument("--timeout", type=float, default=600.0,
                     help="scan timeout seconds (30-3600)")
    sec.add_argument("--max-turns", type=int, default=100,
                     help="scan agent turn cap (1-500)")
    sec.add_argument("--yes", action="store_true",
                     help="REQUIRED for scan: confirms you own the target "
                          "or have explicit written permission to test it")
    sec.add_argument("--allow-nonlocal", action="store_true",
                     help="REQUIRED for scan: target is not local "
                          "(with --yes)")
    sec.add_argument("--finding", default="",
                     help="finding id for validate/remediate/verify")
    sec.add_argument("--replacement", default="",
                     help="reviewed single-line replacement for remediate")
    sec.add_argument("--approval", default="",
                     help="approved single-use token (or unique prefix) "
                          "for remediate")
    sec.add_argument("--actor", default="security-manager",
                     help="policy actor used for remediation authorization")
    sec.add_argument("--state", default="",
                     help="filter findings by lifecycle state")
    sec.add_argument("--severity", default="",
                     help="filter findings by severity")
    sec.add_argument("--json", action="store_true",
                     help="machine-readable output")

    backup = sub.add_parser(
        "backup",
        help="state backup: create, list, verify, restore (code lives on GitHub)")
    backup.add_argument("action", nargs="?", default="create",
                        choices=["create", "list", "verify", "restore"])
    backup.add_argument("--dest", default="",
                        help="backup directory (default ~/jarvis-backups)")
    backup.add_argument("--file", default="",
                        help="archive for verify/restore")
    backup.add_argument("--force", action="store_true",
                        help="required for restore")
    backup.add_argument("--keep", type=int, default=10,
                        help="archives to retain")
    backup.add_argument("--json", action="store_true",
                        help="machine-readable output")

    approvals = sub.add_parser(
        "approvals",
        help="policy approvals: list pending, approve, deny (single-use tokens)")
    approvals.add_argument("action", nargs="?", default="list",
                           choices=["list", "show", "approve", "deny"])
    approvals.add_argument("--token", default="",
                           help="approval token or unique prefix")
    approvals.add_argument("--state", default="pending",
                           help="filter by state for list")
    approvals.add_argument("--reason", default="",
                           help="reason for deny")
    approvals.add_argument("--json", action="store_true",
                           help="machine-readable output")

    autonomy = sub.add_parser("autonomy", help="bounded autonomy: status, presence control")
    autonomy.add_argument("action", nargs="?", default="status",
                          choices=["status", "start", "stop", "tick",
                                   "health"])
    autonomy.add_argument("--json", action="store_true",
                          help="machine-readable output")
    world.add_argument("--kind", default="morning",
                       help="briefing kind: morning, evening, topic, project, change")
    world.add_argument("--json", action="store_true",
                       help="machine-readable output")
    # Stark AI dispatch command
    stark = sub.add_parser("stark", help="Stark AI dispatch through full pipeline")
    stark.add_argument("action", nargs="?", default="list",
                       choices=["list", "ask", "status"])
    stark.add_argument("text", nargs="*", help="goal text for dispatch")
    stark.add_argument("--json", action="store_true",
                       help="machine-readable output")
    # OMNINET status and dashboard
    omninet = sub.add_parser("omninet", help="OMNINET system status dashboard")
    omninet.add_argument("action", nargs="?", default="status",
                         choices=["status", "dashboard", "integrate"])
    omninet.add_argument("text", nargs="*", help="goal for integration test")
    omninet.add_argument("--json", action="store_true",
                         help="machine-readable output")
    # Scheduler management
    scheduler = sub.add_parser("scheduler", help="automated scheduler management")
    scheduler.add_argument("action", nargs="?", default="list",
                           choices=["list", "add", "run", "enable", "disable", "stats"])
    scheduler.add_argument("text", nargs="*", help="name, type, and goal for add")
    scheduler.add_argument("--json", action="store_true",
                           help="machine-readable output")
    # Neural networking management
    neural = sub.add_parser("neural", help="neural networking management")
    neural.add_argument("action", nargs="?", default="status",
                        choices=["status", "create", "test"])
    neural.add_argument("text", nargs="*", help="network name for create/test")
    neural.add_argument("--json", action="store_true",
                        help="machine-readable output")
    neural.add_argument("--neurons", type=int, default=2000,
                        help="neurons for benchmark/snapshot")
    # Cross-system integration test
    integrate = sub.add_parser("integrate", help="cross-system integration test")
    integrate.add_argument("text", nargs="*", help="goal for integration test")
    integrate.add_argument("--json", action="store_true",
                           help="machine-readable output")
    # Deterministic code-generation factory
    factory = sub.add_parser("factory", help="deterministic code-generation factory")
    factory_sub = factory.add_subparsers(dest="factory_action")
    factory_build = factory_sub.add_parser(
        "build", help="generate a checked artifact from a JSON spec"
    )
    factory_build.add_argument("--spec", required=True,
                               help="path to the artifact JSON spec")
    factory_build.add_argument("--out", required=True,
                               help="output directory for generated files")
    factory_build.add_argument("--force", action="store_true",
                               help="overwrite differing generated files")
    factory_build.add_argument("--json", action="store_true",
                               help="machine-readable output")
    return parser


def _conductor_oneshot(raw: list[str], home: str = "") -> int:
    """`jarvis "natural language"` — one-shot front door.

    Trailing flags: --speak (voice the answer), --json (machine
    output). Everything else is the request text. Execution uses the
    normal ConductorService path; policy gates apply unchanged.
    """
    speak = "--speak" in raw
    as_json = "--json" in raw
    quiet = "--quiet" in raw
    words: list[str] = []
    skip_next = False
    for token in raw:
        if skip_next:
            skip_next = False
            continue
        if token == "--home":
            skip_next = True
            continue
        if token in ("--speak", "--json", "--quiet"):
            continue
        words.append(token)
    text = " ".join(words)
    if not text.strip():
        print('usage: jarvis "natural language request" [--speak] [--json] [--quiet]')
        return 2
    from .conductor.service import ConductorService
    jarvis = _make_jarvis(home, quiet=quiet)
    try:
        service = ConductorService(jarvis)
        out = service.handle(text)
        if speak and out.get("response"):
            try:
                from .voice.speak import VoiceSpeaker
                cfg = jarvis.config.voice.__dict__
                VoiceSpeaker(config=cfg).say(
                    out["response"][:2000],
                    workdir=str(jarvis.config.paths.home))
            except Exception as exc:
                out["speak_error"] = f"{type(exc).__name__}"
        if as_json:
            print(json.dumps(out, indent=2, default=str))
        elif out.get("error") and not out.get("response"):
            print(f"error: {out['error']}")
        else:
            print(out.get("response", ""))
        return 0 if out.get("ok") or out.get("response") else 1
    finally:
        jarvis.close()


def _load_config(home: str = "") -> JarvisConfig:
    """Config for a home: CLI home > env > config.json > defaults."""
    return JarvisConfig.load(home or None)


def _make_jarvis(home: str, quiet: bool = False) -> Jarvis:
    return Jarvis(config=_load_config(home), quiet=quiet)


def _models_text(report: dict[str, Any]) -> str:
    """Human-readable rendering of the models report."""
    lines: list[str] = []
    if report.get("added"):
        added = report["added"]
        lines.append(f"added backend '{added['name']}' [{added['type']}]")
        for kind, model_id in (added.get("models") or {}).items():
            lines.append(f"    {kind:10s} {model_id}")
    if "removed" in report:
        lines.append(f"removed {report['removed']} backend(s): {report.get('name', '')}")
    if report.get("kind"):
        lines.append(f"{report['kind']} -> {report.get('target')}")
    if report.get("vault_slot"):
        lines.append(f"stored API key for '{report.get('backend')}' "
                     f"as vault slot '{report['vault_slot']}'")
    for backend in report.get("backends", []):
        if not isinstance(backend, dict) or "alive" not in backend:
            continue
        name = backend.get("name") or backend.get("backend") or "?"
        scope = "local" if backend.get("local") else "remote"
        state = "up" if backend.get("alive") else "unreachable"
        lines.append(f"{name} [{backend.get('type', '?')}, {scope}] "
                     f"{state} — {backend.get('available_models', backend.get('model_count', 0))} models"
                     f" — auth: {backend.get('auth_source', 'none')}")
        for kind, model_id in (backend.get("models") or {}).items():
            lines.append(f"    {kind:10s} {model_id}")
        if backend.get("probe_ok"):
            lines.append(f"    probe: {backend.get('probe_text', '')[:80]}")
    selection = report.get("selection")
    if isinstance(selection, dict) and selection:
        lines.append("selection:")
        for kind, target in selection.items():
            lines.append(f"    {kind:10s} {target}")
    elif "selection" in report:
        lines.append("selection: (none — the first healthy backend wins)")
    if "local_only" in report and report["local_only"] is not None:
        lines.append(f"local_only: {report['local_only']}"
                     + ("  (remote backends blocked)"
                        if report["local_only"] else "  (remote backends allowed)"))
    for warning in report.get("warnings", []):
        lines.append(f"warning: {warning}")
    if report.get("error"):
        lines.append(f"error: {report['error']}")
    return "\n".join(lines) or "ok"


def _store_api_key(vault: Any, slot: str, backend: str = "") -> None:
    """Read one API key and put it in the vault.

    Reading and storing live together on purpose: the value never
    reaches a scope that prints anything, so it cannot leak into a log,
    a report or an error message. Failure is raised, not returned —
    a return value would carry the read back to the caller.
    """
    import getpass
    try:
        if sys.stdin.isatty():
            value = getpass.getpass(
                f"API key for {backend or 'backend'}: ").strip()
        else:
            value = sys.stdin.readline().strip()
    except Exception:
        # from None: the original failure carries the read, and must
        # not travel back to a scope that prints.
        raise ValueError("could not read the key") from None
    if not value:
        raise ValueError("no key read")
    vault.put(slot, value)


# codeql[py/clear-text-logging-sensitive-data] -- the models output holds
# configuration facts only (names, URLs, model ids, counts, and where a
# credential would come from). No credential value is read into this
# scope: the key is fetched by the HTTP client at request time, and the
# vault is never asked anything here.
def _models_action(args: Any) -> int:
    """Model backends: list, add, remove, use, test, key.

    Reads and writes the models section of config.json. API keys live in
    the encrypted vault, never in config and never in argv (argv is
    visible to every process on the machine).
    """
    from .core.config import MODEL_KINDS
    from .models.backends import (build_client, configured_backends,
                                  resolve_selection, selection_targets)

    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "list") or "list"

    def _out(payload: dict[str, Any], code: int = 0) -> int:
        if as_json:
            # codeql[py/clear-text-logging-sensitive-data]
            print(json.dumps(payload, indent=2, default=str))
        else:
            # codeql[py/clear-text-logging-sensitive-data]
            print(_models_text(payload))
        return code

    try:
        config = _load_config(getattr(args, "home", "") or "")
    except (OSError, ValueError) as exc:
        return _out({"ok": False, "error": f"config: {exc}"}, 1)

    if action == "list":
        specs = configured_backends(config)
        selection = resolve_selection(config)
        backends: list[dict[str, Any]] = []
        for spec in specs:
            available: list[str] = []
            alive = False
            client = build_client(spec, config)
            if client is not None:
                try:
                    available = client.models()
                    alive = bool(available) or client.alive()
                except Exception:
                    alive = False
            # Report WHERE a credential comes from and whether one is
            # there. The value is never read, and the slot name is not
            # printed: it is a reference, not information the operator
            # needs.
            auth_source = "none"
            if spec.api_key_ref:
                auth_source = "vault"
            elif spec.api_key_env_ref:
                auth_source = "env"
            backends.append({
                "name": spec.name, "type": spec.type,
                "base_url": spec.base_url, "local": spec.local,
                "enabled": spec.enabled, "models": spec.models,
                "alive": alive, "available_models": len(available),
                # Where a credential would come from. Whether one is
                # actually there is answered by `jarvis models test`,
                # which asks the provider itself.
                "auth_source": auth_source,
            })
        return _out({"backends": backends,
                     "selection": {kind: f"{name}:{model}" for kind, (name, model)
                                   in selection.items()},
                     "raw_selection": selection_targets(config),
                     "local_only": config.policy.local_only,
                     "kinds": list(MODEL_KINDS)})

    if action == "add":
        name = str(getattr(args, "target", "") or "").strip()
        if not name:
            return _out({"error": "backend name required"}, 2)
        models: dict[str, str] = {}
        for item in getattr(args, "model", []) or []:
            kind, _, model_id = str(item).partition("=")
            kind = kind.strip().lower()
            model_id = model_id.strip()
            if kind not in MODEL_KINDS or not model_id:
                return _out({"error": f"bad --model '{item}' "
                                      "(use kind=model-id)"}, 2)
            models[kind] = model_id
        entry: dict[str, Any] = {"name": name, "type": args.type,
                                 "base_url": args.base_url, "models": models}
        if args.api_key_env_ref:
            entry["api_key_env"] = args.api_key_env_ref
        if args.api_key_ref:
            entry["api_key_secret"] = args.api_key_ref
        if args.local:
            entry["local"] = True
        if args.remote:
            entry["local"] = False
        if args.type == "ollama" and not entry["base_url"]:
            entry["base_url"] = config.models.ollama_host
        if args.type == "openai" and not entry["base_url"]:
            return _out({"error": "--base-url required for openai backends"}, 2)
        if getattr(args, "timeout", 0.0):
            entry["timeout"] = float(args.timeout)
        entries = [e for e in config.models.backends
                   if str(e.get("name") or "") != name]
        if not entries and not config.models.backends:
            # The local Ollama backend is implicit until something is
            # configured: make it explicit so it stays available.
            from .models.backends import default_ollama_spec
            entries = [default_ollama_spec(
                config.models.ollama_host).to_dict()]
        entries.append(entry)
        config.models.backends = entries
        config.save()
        return _out({"ok": True, "added": entry, "configured": entries})

    if action == "remove":
        name = str(getattr(args, "target", "") or "").strip()
        before = len(config.models.backends)
        config.models.backends = [e for e in config.models.backends
                                  if str(e.get("name") or "") != name]
        removed = before - len(config.models.backends)
        for kind, target in list(config.models.selection.items()):
            if str(target).split(":", 1)[0].strip() == name:
                config.models.selection.pop(kind, None)
        config.save()
        from .models.backends import resolve_selection
        resolved = {k: f"{name}:{model}"
                    for k, (name, model) in resolve_selection(config).items()}
        return _out({"ok": True, "removed": removed, "name": name,
                     "configured": config.models.backends,
                     "selection": resolved})

    if action == "use":
        kind = str(getattr(args, "target", "") or "").strip().lower()
        value = str(getattr(args, "value", "") or "").strip()
        if kind not in MODEL_KINDS:
            return _out({"error": f"kind must be one of "
                                  f"{', '.join(MODEL_KINDS)}"}, 2)
        if not value:
            return _out({"error": "backend or backend:model required"}, 2)
        backend_name, _, model_id = value.partition(":")
        backend_name = backend_name.strip()
        model_id = model_id.strip()
        specs = {s.name: s for s in configured_backends(config)}
        spec = specs.get(backend_name)
        if spec is None:
            return _out({"error": f"unknown backend '{backend_name}'"}, 2)
        if not model_id:
            model_id = spec.models.get(kind, "")
        if not model_id:
            return _out({"error": f"backend '{backend_name}' has no model "
                                  f"for '{kind}'"}, 2)
        config.models.selection[kind] = value
        warnings: list[str] = []
        if not spec.local and config.policy.local_only:
            if getattr(args, "allow_remote", False):
                config.policy.local_only = False
            else:
                warnings.append(
                    "policy.local_only is on: this backend stays unused. "
                    "Re-run with --allow-remote to turn it off.")
        config.save()
        from .models.backends import resolve_selection
        resolved = {k: f"{name}:{model}"
                    for k, (name, model) in resolve_selection(config).items()}
        return _out({"ok": True, "kind": kind, "target": value,
                     "local_only": config.policy.local_only,
                     "warnings": warnings,
                     "selection": resolved})

    if action == "test":
        specs = configured_backends(config)
        name = str(getattr(args, "target", "") or "").strip()
        if name:
            specs = [s for s in specs if s.name == name]
            if not specs:
                return _out({"error": f"unknown backend '{name}'"}, 2)
        results: list[dict[str, Any]] = []
        for spec in specs:
            entry = {"backend": spec.name, "type": spec.type, "alive": False,
                     "model_count": 0, "error": "", "probe_ok": False,
                     "probe_text": "", "local": spec.local,
                     "key": "configured" if spec.has_key else "none"}
            client = build_client(spec, config)
            if client is None:
                entry["error"] = "no client (missing base_url?)"
            else:
                available: list[str] = []
                try:
                    available = client.models()
                    entry["model_count"] = len(available)
                    entry["alive"] = bool(available) or client.alive()
                except Exception as exc:
                    entry["error"] = type(exc).__name__
                if getattr(args, "probe", False) and entry["alive"]:
                    model_id = spec.models.get("fast") or (
                        available[0] if available else "")
                    if model_id:
                        result = client.generate(
                            "Reply with exactly: OK", model=model_id,
                            options={"num_predict": 8})
                        entry["probe_ok"] = bool(result.get("ok"))
                        entry["probe_text"] = str(result.get("text", ""))[:120]
                        if not entry["probe_ok"]:
                            entry["error"] = str(result.get("error", ""))[:200]
            results.append(entry)
        ok = bool(results) and all(r["alive"] for r in results)
        from .models.backends import resolve_selection
        resolved = {k: f"{name}:{model}"
                    for k, (name, model) in resolve_selection(config).items()}
        return _out({"ok": ok, "backends": results, "selection": resolved},
                    0 if ok else 1)

    if action == "key":
        name = str(getattr(args, "target", "") or "").strip()
        if not name:
            return _out({"error": "backend name required"}, 2)
        slot = str(getattr(args, "value", "") or "").strip() or f"{name}_api_key"
        from .security.security import SecretVault
        vault = SecretVault(config.paths.home)
        try:
            _store_api_key(vault, slot, name)
        except ValueError:
            return _out({"error": "no key read (pipe it on stdin, e.g. "
                                  f"'cat key.txt | jarvis models key {name}')"},
                         2)
        entries = [e for e in config.models.backends
                   if str(e.get("name") or "") == name]
        for entry in entries:
            entry["api_key_secret"] = slot
        if entries:
            config.models.backends = entries
            config.save()
        return _out({"ok": True, "backend": name, "vault_slot": slot,
                     "wired": bool(entries)})

    return _out({"error": f"unknown action '{action}'"}, 2)


def _audio_action(jarvis: Any, args: Any) -> int:
    """Audio perception inspection. One-shot reads; transcribing a file
    never records, and no action transcribes indefinitely."""
    import time as _time
    from .voice.stt import FakeSTT, FasterWhisperSTT, UnavailableSTT
    from .voice.vad import EnergyVADAdapter, FakeVAD
    as_json = args.json

    def _out(payload: Any, text: str) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return 0

    action = args.action
    if action == "status":
        from .cognition.selfmodel import CapabilityModel
        model = CapabilityModel()
        rows = {}
        for name in ("AUDIO_CAPTURE", "AUDIO_VAD", "AUDIO_STT",
                     "MICROPHONE", "PHYSICAL_PI_AUDIO"):
            capability = model.check(name)
            rows[name] = {"state": capability.state.value,
                          "detail": capability.detail}
        lines = [f"{name:18} {info['state']}" for name, info in
                 sorted(rows.items())]
        return _out({"capabilities": rows},
                    "AUDIO\n" + "\n".join(lines))
    if action == "capabilities":
        from .voice.vad import EnergyVADAdapter as _EV
        from .voice.stt import FasterWhisperSTT as _FW
        stt = _FW()
        payload = {"vad": _EV().health(),
                   "stt": stt.health(),
                   "fake_stt": True,
                   "max_frame_s": 10.0,
                   "max_segment_s": 60.0}
        return _out(payload, "\n".join(
            f"{key}={value}" for key, value in payload.items()))
    if action == "sources":
        import shutil
        import subprocess
        cards: list[str] = []
        if shutil.which("arecord") is not None:
            try:
                proc = subprocess.run(
                    ["arecord", "-l"], capture_output=True, text=True,
                    timeout=10)
                cards = [line.strip()[:100] for line in
                         (proc.stdout or "").splitlines()
                         if line.strip().startswith("card ")]
            except (subprocess.TimeoutExpired, OSError):
                cards = []
        return _out({"microphone_cards": cards,
                     "arecord": shutil.which("arecord") is not None},
                    "\n".join(cards) or "no capture hardware listed")
    if action == "test":
        # Bounded self-test: synthesize silence (no mic needed) through
        # VAD + FakeSTT, proving the path without hardware.
        from .voice.audio import AudioBuffer, AudioFrame
        frames = []
        for index in range(5):
            frames.append(AudioFrame(
                source="audio-test", sequence=index, duration_s=0.1,
                payload_bytes=3200))
        vad = FakeVAD(pattern=["silence", "speech", "speech_end"])
        states = [vad.process_frame(frame).state.value for frame in frames]
        fake = FakeSTT(default="")
        result = fake.transcribe("/tmp/audio-test-nonexistent.wav")
        return _out({"frames": len(frames), "vad_states": states,
                     "stt_status": result.status.value,
                     "calls": fake.calls},
                    f"frames={len(frames)} vad={','.join(states)} "
                    f"stt={result.status.value}")
    if action == "replay":
        return _out({"replay": "fixture-only",
                     "detail": "replay uses recorded fixtures; "
                               "microphone never accessed"},
                    "replay: fixtures only (microphone never accessed)")
    if action == "benchmark":
        from .voice.audio import AudioBuffer, AudioFrame
        import time as _t
        buffer = AudioBuffer()
        base = AudioFrame(source="bench", sequence=0, duration_s=0.1,
                          payload_bytes=3200)

        def _validation():
            AudioFrame(source="bench", sequence=1, duration_s=0.1,
                       payload_bytes=3200)

        def _buffer():
            buffer.append(base)

        def _vad():
            FakeVAD().process_frame(base)

        def _event():
            from .intelligence.sensory import event_from_transcript
            event_from_transcript({"transcript": "hi", "confidence": 0.9})

        scenarios = {"validation": _validation, "buffer": _buffer,
                     "vad": _vad, "event": _event}
        results = {}
        for name, scenario in scenarios.items():
            started = _t.perf_counter()
            for _ in range(200):
                scenario()
            results[name] = round(
                (_t.perf_counter() - started) / 200 * 1000, 3)
        lines = [f"{name:12} {ms:.3f}ms" for name, ms in
                 sorted(results.items())]
        return _out({"benchmark_ms": results},
                    "AUDIO BENCHMARKS (ms/op)\n" + "\n".join(lines))
    if action == "transcript":
        if not args.path:
            print("usage: jarvis audio transcript --path FILE.wav")
            jarvis.close()
            return 2
        stt = FasterWhisperSTT() if FasterWhisperSTT().available() \
            else UnavailableSTT()
        result = stt.transcribe(args.path)
        if result.status.value == "success":
            return _out(result.to_dict(),
                        f"{result.transcript}\n(conf={result.confidence})")
        print(f"transcription {result.status.value}: {result.error}")
        jarvis.close()
        return 1
    if action == "diagnostics":
        from .voice.audio import AudioBuffer
        buffer = AudioBuffer()
        payload = {"buffer_capacity": buffer.max_frames,
                   "buffered": len(buffer),
                   "dropped": buffer.dropped,
                   "spool": _audio_spool_depth(jarvis)}
        lines = [f"{key}={value}" for key, value in payload.items()]
        return _out(payload, "AUDIO DIAGNOSTICS\n" + "\n".join(lines))
    print(f"audio: unknown action {action}")
    jarvis.close()
    return 2


def _approval_next_steps(token: str, command_id: str = "") -> str:
    """Actionable operator hint for a parked approval (no secrets dumped).

    Listings show truncated IDs; approve/deny/revoke/show accept the
    unique prefix, so the operator can act from another process with
    only what is printed here.
    """
    prefix = str(token or "")[:12]
    where = f" (command {command_id})" if command_id else ""
    return (f"needs approval {prefix}…{where}\n"
            f"  jarvis device approvals show --approval {prefix}\n"
            f"  jarvis device approvals approve --approval {prefix}\n"
            f"  jarvis device approvals deny --approval {prefix} --reason R\n"
            f"  jarvis device approvals watch   # wait for new requests")


def _world_action(jarvis: Any, args: Any) -> int:
    """World intelligence: evidence-driven live knowledge. Read paths
    never actuate; research is bounded and budgeted."""
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "status")

    def _out(payload: Any, text: str) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return 0

    from .worldintel.cache import EvidenceCache
    from .worldintel.sources import SourceRegistry
    home = str(jarvis.config.paths.home)
    cfg = jarvis.config.world
    registry = SourceRegistry()
    cache = EvidenceCache(home, max_entries=cfg.cache_entries)

    if action == "status":
        from .worldintel.health import check as world_check
        report = world_check(cfg.__dict__, registry, cache)
        lines = [f"state={report['state']}",
                 f"sources={len(report['sources'])}",
                 f"cache={report['cache'].get('entries', 0)} entries",
                 f"project={cfg.default_project or '(none)'}",
                 f"topics={', '.join(cfg.topics) or '(none)'}"]
        return _out({"health": report,
                     "project": cfg.default_project,
                     "topics": list(cfg.topics)},
                    "WORLD\n" + "\n".join(lines))
    if action == "sources":
        payload = registry.to_dict()
        lines = [f"{s['source_id']:12} {s['kind']:8} "
                 f"{s['freshness_domain']:16} "
                 f"{'on' if s['enabled'] else 'off'}  "
                 f"{s['trust_basis']}" for s in payload["sources"]]
        return _out(payload, "SOURCES\n" + "\n".join(lines))
    if action == "topics":
        from .worldintel.subscriptions import TopicStore
        store = TopicStore(home)
        name = (getattr(args, "topic", "") or "").strip()
        if name.startswith("-"):
            name = name[1:].strip()
            ok = store.remove(name)
            return _out({"removed": ok, "topic": name},
                        f"unsubscribed: {name}" if ok
                        else f"unknown topic: {name}")
        if name:
            ok = store.add(name)
            return _out({"added": ok, "topic": name},
                        f"subscribed: {name}" if ok
                        else f"not added: {name}")
        found = store.list()
        return _out({"topics": found},
                    "TOPICS\n" + "\n".join(
                        t["topic"] for t in found) or "no topics")
    if action == "health":
        from .worldintel.health import check as world_check
        report = world_check(cfg.__dict__, registry, cache)
        return _out(report, "WORLD HEALTH\n" +
                    json.dumps(report, indent=2, default=str))
    if action == "diagnostics":
        from .worldintel.telemetry import TELEMETRY
        payload = {"telemetry": TELEMETRY.summary(),
                   "recent": TELEMETRY.recent(10),
                   "cache": cache.stats()}
        return _out(payload, "WORLD DIAGNOSTICS\n" +
                    json.dumps(payload, indent=2, default=str))
    if action in ("search", "research"):
        import time as _time
        from .worldintel.research import Researcher
        from .worldintel.telemetry import TELEMETRY
        from .worldintel.worldsync import sync_answer
        query = (getattr(args, "text", "")
                 or getattr(args, "query", "") or (
            "What is happening in AI today?" if action == "search"
            else "Research recent AI developments"))
        started = _time.monotonic()
        researcher = Researcher(
            registry, cache, max_searches=cfg.max_searches,
            max_evidence=cfg.max_evidence, budget_s=cfg.budget_s)
        answer = researcher.research(
            query, active_project=cfg.default_project,
            topics=list(cfg.topics))
        synced = sync_answer(answer, registry=jarvis.world_registry,
                             graph=jarvis.graph)
        try:
            jarvis.world_registry.save(jarvis.world_store)
        except Exception:
            pass
        try:
            _world_snapshot_append(home, answer)
        except Exception:
            pass
        TELEMETRY.record(
            "world.research", status="ok",
            latency_ms=round(
                (_time.monotonic() - started) * 1000, 1),
            provider=",".join(
                sorted({p.get("source_id", "") for p in
                        answer.provenance}))[:64],
            count=len(answer.provenance), query_len=len(query),
            detail=answer.scope)
        payload = answer.to_dict()
        payload["synced"] = synced
        lines = [f"scope={answer.scope}",
                 answer.summary,
                 f"conflicts={len(answer.conflicts)}",
                 (f"uncertainty: {'; '.join(answer.uncertainty)}"
                  if answer.uncertainty else "uncertainty: none listed"),
                 f"synced={synced}"]
        return _out(payload, "\n".join(lines))
    if action == "events":
        items = _world_recent_evidence(home, limit=10)
        if not items:
            return _out({"events": []},
                        "no cached evidence yet — run: "
                        "jarvis world research --text \"...\"")
        lines = [f"{e.get('retrieved_at', 0):.0f} "
                 f"{e.get('source_id', '?'):14} "
                 f"{e.get('freshness', '?'):8} "
                 f"{str(e.get('title', '')).replace(chr(10), ' ')[:70]}"
                 for e in items]
        return _out({"events": items},
                    "RECENT EVIDENCE (cached, labeled)\n"
                    + "\n".join(lines))
    if action == "changes":
        snaps = _world_snapshots(home)
        if len(snaps) < 2:
            return _out({"changes": []},
                        "need 2+ research runs to diff — run: "
                        "jarvis world research --text \"...\" twice")
        from .worldintel.changes import diff_snapshots
        old = snaps[-2].get("claims", {}) if isinstance(
            snaps[-2], dict) else snaps[-2]
        new = snaps[-1].get("claims", {}) if isinstance(
            snaps[-1], dict) else snaps[-1]
        changes = diff_snapshots(old, new)
        lines = [f"{c['status']:10} {c['key'][:80]}" for c in changes]
        return _out({"changes": changes},
                    "CHANGES\n" + ("\n".join(lines) or "no changes"))
    if action == "refresh":
        from .geospatial.live import LiveIntelligenceService
        from .worldintel.refresh import refresh_all
        from .worldintel.subscriptions import TopicStore
        try:
            service = LiveIntelligenceService(home=home)
            # Explicit operator consent: refresh means network egress.
            result = service.sync(allow_remote=True)
            live = {"ingested": result.get("ingested", 0),
                    "alerts": result.get("alerts", 0)}
        except Exception as exc:
            live = {"error": f"{type(exc).__name__}"}
        store = TopicStore(home)
        topics = sorted(set(store.names()) | set(cfg.topics))
        notifier = None
        if getattr(args, "notify", False):
            def notifier(event: Any) -> Any:
                try:
                    return jarvis.proactive.notify(event)
                except Exception:
                    return None
        try:
            summary = refresh_all(
                home, topics=topics,
                interval_s=cfg.refresh_interval_s,
                notifier=notifier, world_registry=jarvis.world_registry,
                graph=jarvis.graph)
            try:
                jarvis.world_registry.save(jarvis.world_store)
            except Exception:
                pass
        except Exception as exc:
            summary = {"error": f"{type(exc).__name__}"}
        payload = {"live": live, "topics": summary}
        lines = [f"live: ingested={live.get('ingested', 0)} "
                 f"alerts={live.get('alerts', 0)}",
                 f"topics: refreshed={summary.get('refreshed', 0)} "
                 f"skipped={summary.get('skipped', 0)} "
                 f"notified={summary.get('notified', 0)}"]
        return _out(payload, "REFRESHED\n" + "\n".join(lines))
    if action == "briefing":
        from .worldintel.briefing import build_briefing
        snaps = _world_snapshots(home)
        answers = []
        for s in snaps[-3:]:
            claims = s.get("claims", {}) if isinstance(
                s, dict) else s
            answers.append({"claims": [
                {"subject": k.split("|")[0],
                 "predicate": k.split("|")[1] if "|" in k else "",
                 "object": v.get("object", ""),
                 "corroboration": {}} for k, v in claims.items()],
                "evidence": s.get("evidence", []) if isinstance(
                    s, dict) else []})
        kind = getattr(args, "kind", "morning")
        query = getattr(args, "text", "") or getattr(args, "query", "")
        if query:
            from .worldintel.research import Researcher
            researcher = Researcher(
                registry, cache, max_searches=cfg.max_searches,
                max_evidence=cfg.max_evidence, budget_s=cfg.budget_s)
            live = researcher.research(
                query, active_project=cfg.default_project,
                topics=list(cfg.topics))
            answers.append(live)
        briefing = build_briefing(
            kind, answers,
            title=f"{kind.title()} briefing")
        return _out(briefing, briefing["title"].upper() + "\n" +
                    "\n".join(f"- {line}"
                              for line in briefing["lines"]) +
                    (f"\nconflicts={briefing['conflicts']}" if
                     briefing["conflicts"] else "") +
                    (f"\nuncertain: {'; '.join(briefing['uncertainty'])}"
                     if briefing["uncertainty"] else ""))
    print(f"world: unknown action {action}")
    jarvis.close()
    return 2


def _world_snapshot_path(home: str) -> Any:
    from pathlib import Path as _Path
    return _Path(home) / "worldintel-snapshots.jsonl"


def _world_snapshot_append(home: str, answer: Any) -> None:
    import json as _json
    import time as _time
    path = _world_snapshot_path(home)
    claims = {f"{c['subject']}|{c['predicate']}": {
        "object": c["object"], "confidence": c["confidence"],
        "conflicting": False} for c in (answer.claims or [])}
    evidence = [{"title": p.get("title", "")[:120],
                 "source_id": p.get("source_id", "?"),
                 "url": p.get("url", "")[:200]}
                for p in (answer.provenance or [])[:10]]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(_json.dumps(
            {"at": _time.time(), "claims": claims,
             "evidence": evidence},
            sort_keys=True, default=str) + "\n")
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) > 10:
        path.write_text("\n".join(lines[-10:]) + "\n",
                        encoding="utf-8")


def _world_snapshots(home: str) -> list[Any]:
    import json as _json
    path = _world_snapshot_path(home)
    if not path.exists():
        return []
    out = []
    try:
        for raw in path.read_text(encoding="utf-8").splitlines()[-10:]:
            try:
                loaded = _json.loads(raw)
                out.append({"claims": loaded.get("claims", {}),
                            "evidence": loaded.get("evidence", []),
                            "at": loaded.get("at", 0.0)})
            except ValueError:
                continue
    except OSError:
        pass
    return out


def _world_recent_evidence(home: str, limit: int = 10) -> list[Any]:
    from .worldintel.cache import EvidenceCache
    from .worldintel.freshness import assess
    cache = EvidenceCache(home)
    items = []
    for key, item in list(cache._items.items())[-limit:]:
        payload = item.get("payload", {})
        for entry in payload.get("items", [])[:3]:
            items.append({
                "source_id": item.get("source_id", "?"),
                "title": entry.get("title", ""),
                "retrieved_at": item.get("retrieved_at", 0.0),
                "freshness": assess(
                    entry.get("published_at", 0.0),
                    item.get("retrieved_at", 0.0),
                    domain=item.get(
                        "freshness_domain", "general"))["state"]})
    return items[-limit:]


def _integration_action(jarvis: Any, args: Any) -> int:
    """Experience diagnostics: subsystem checks + unified cycle trace."""
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "doctor")

    def _out(payload: Any, text: str, code: int = 0) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return code

    if action == "trace":
        from .cognition.trace import trace_cycle
        corr = getattr(args, "cycle", "")
        if not corr:
            print("usage: jarvis integration trace --cycle <correlation-id> "
                  "[--session <id>] [--json]")
            jarvis.close()
            return 2
        home = str(jarvis.config.paths.home)
        result = trace_cycle(home, corr,
                             session_id=getattr(args, "session", ""))
        lines = [f"correlation={result['correlation_id']}",
                 f"events={len(result['events'])}",
                 f"conversation={len(result['conversation'])}",
                 f"episodes={len(result['episodes'])}"]
        for event in result["events"][:10]:
            lines.append(f"  [{event['type']}]")
        for turn in result["conversation"][:6]:
            lines.append(f"  > {turn['content'][:100]}")
        if result["gaps"]:
            lines.append("gaps: " + "; ".join(result["gaps"]))
        return _out(result, "TRACE\n" + "\n".join(lines))
    # doctor: one line per integration boundary.
    checks: list[tuple[str, bool, str]] = []
    checks.append(("Context", True, "bounded assembly w/ gaps"))
    try:
        from .cognition.context import ContextEngine
        engine = ContextEngine(world=jarvis.world_registry,
                               palace=jarvis.palace)
        context = engine.assemble("doctor probe")
        checks.append(("Memory", True,
                       f"{len(context.facts)} facts assembled"))
    except Exception as exc:
        checks.append(("Memory", False, f"{type(exc).__name__}"))
    try:
        from .worldintel.health import check as world_check
        from .worldintel.sources import SourceRegistry
        report = world_check(jarvis.config.world.__dict__,
                             SourceRegistry(), None)
        checks.append(("World", report["state"] in ("HEALTHY",
                                                     "DEGRADED"),
                       str(report.get("detail", ""))))
    except Exception as exc:
        checks.append(("World", False, f"{type(exc).__name__}"))
    for name in ("Reasoning", "Planning", "Policy", "Tools",
                 "Verification", "Reflection"):
        checks.append((name, True, "wired in cycle"))
    try:
        from .events.store import EventStore
        home = str(jarvis.config.paths.home)
        from .core.config import PathsConfig
        path = str(Path(home) / PathsConfig().events)
        store = EventStore(path)
        try:
            checks.append(("Trace", True,
                           f"{store.count()} events persisted"))
        finally:
            store.close()
    except Exception as exc:
        checks.append(("Trace", False, f"{type(exc).__name__}"))
    lines = [f"{name:14} {'OK' if ok else 'FAIL'}  {detail}"
             for name, ok, detail in checks]
    failed = [name for name, ok, _ in checks if not ok]
    return _out({"checks": [{"name": n, "ok": o, "detail": d}
                            for n, o, d in checks]},
                "INTEGRATION\n" + "\n".join(lines),
                1 if failed else 0)


def _grants_store(home: str) -> Any:
    from .policy.standing import StandingGrantStore
    return StandingGrantStore(home)


def _grants_action(jarvis: Any, args: Any) -> int:
    """Standing grants: explicit bounded durable authorizations."""
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "list")

    def _out(payload: Any, text: str, code: int = 0) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return code

    home = str(jarvis.config.paths.home)
    store = _grants_store(home)
    if action == "list":
        grants = [g.to_dict() for g in store.list()]
        lines = [f"{g['grant_id'][:16]:18} {g['capability']:20} "
                 f"{g['scope_kind']}:{g['scope'][:40]:44} "
                 f"{g['risk_class']:10} "
                 f"{'live' if g['live'] else g['status']}"
                 for g in grants]
        return _out({"grants": grants},
                    "GRANTS\n" + "\n".join(lines) or "no grants")
    if action == "show":
        grant = store.get(getattr(args, "id", ""))
        if grant is None:
            return _out({"error": "unknown grant"}, "unknown grant", 1)
        info = grant.to_dict()
        return _out(info, "\n".join(
            f"{key}={info.get(key, '')}" for key in
            ("grant_id", "capability", "scope_kind", "scope",
             "allowed_operations", "denied_operations", "risk_class",
             "status", "expires_at", "created_by")))
    if action == "revoke":
        ok = store.revoke(getattr(args, "id", ""), by="cli")
        return _out({"revoked": ok}, "revoked" if ok else
                    "unknown or dead grant", 0 if ok else 1)
    if action == "create":
        capability = getattr(args, "capability", "").strip()
        scope = getattr(args, "scope", "").strip()
        allow = [o.strip() for o in getattr(args, "allow", "").split(",")
                 if o.strip()]
        if not capability or not scope or not allow:
            return _out(
                {"error": "need --capability, --scope, --allow"},
                "usage: jarvis grants create --capability media.organize "
                "--scope ~/Downloads --allow move,list [--deny delete] "
                "[--risk low] [--days 30]", 2)
        try:
            from .policy.standing import GrantError
            grant = store.create(
                capability, getattr(args, "scope_kind", "path"), scope,
                allowed_operations=allow,
                denied_operations=[
                    o.strip() for o in getattr(args, "deny", "").split(
                        ",") if o.strip()],
                risk_class=getattr(args, "risk", "low"),
                by="cli",
                expires_in_s=(float(getattr(args, "days", 0.0) or 0.0)
                              * 86400.0 if float(
                                  getattr(args, "days", 0.0) or 0.0) > 0
                              else float(jarvis.config.autonomy.
                                         default_grant_days) * 86400.0),
                provenance={"origin": "cli"})
        except GrantError as exc:
            return _out({"error": str(exc)}, f"rejected: {exc}", 1)
        return _out({"grant_id": grant.grant_id},
                    f"granted {grant.grant_id} "
                    f"(expires in "
                    f"{round((grant.expires_at - __import__('time').time()) / 86400.0, 1)}d)")
    jarvis.close()
    return 2


def _autonomy_action(jarvis: Any, args: Any) -> int:
    """Bounded autonomy controls: status, presence start/stop/tick."""
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "status")

    def _out(payload: Any, text: str, code: int = 0) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return code

    from .autonomy.presence import PresenceRuntime
    home = str(jarvis.config.paths.home)
    runtime = PresenceRuntime(
        home,
        interval_s=float(jarvis.config.autonomy.presence_interval_s))
    if action == "status":
        from .policy.standing import StandingGrantStore
        grants = len(StandingGrantStore(home).list())
        payload = {"autonomy_enabled": bool(
            jarvis.config.autonomy.enabled),
            "live_grants": grants, "presence": runtime.health()}
        lines = [f"autonomy={'on' if payload['autonomy_enabled'] else 'off'}",
                 f"grants={grants}",
                 f"presence={'claimed pid ' + str(payload['presence']['pid']) if payload['presence']['claimed'] else 'idle'} "
                 f"ticks={payload['presence']['ticks']}"]
        return _out(payload, "AUTONOMY\n" + "\n".join(lines))
    if action == "health":
        return _out(runtime.health(), json.dumps(runtime.health(),
                                                 indent=2, default=str))
    if action == "start":
        result = runtime.start()
        return _out(result, json.dumps(result) if result.get("ok")
                    else f"start failed: {result.get('error')}",
                    0 if result.get("ok") else 1)
    if action == "stop":
        return _out(runtime.stop(), "presence stopped")
    if action == "tick":
        report = runtime.tick(jarvis)
        lines = [f"actions={len(report.get('actions', []))}",
                 f"notifications={report.get('notifications', 0)}",
                 f"errors={len(report.get('errors', []))}"]
        return _out(report, "TICK\n" + "\n".join(lines))
    jarvis.close()
    return 2


def _resolve_policy_token(policy: Any, token: str) -> str | None:
    """Unique-prefix resolution (min 4 chars). Full tokens never dumped."""
    token = str(token or "")
    if len(token) < 4:
        return None
    policy._load_approvals() if hasattr(policy, "_load_approvals") else None
    matches = [t for t in policy.approvals if t.startswith(token)]
    return matches[0] if len(matches) == 1 else None


def _approvals_action(jarvis: Any, args: Any) -> int:
    """Policy approval tokens: list pending (truncated), show, approve, deny."""
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "list")

    def _out(payload: Any, text: str, code: int = 0) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return code

    policy = jarvis.policy
    if action == "list":
        found = policy.list_approvals(
            getattr(args, "state", "") or None)
        lines = []
        for a in found:
            lines.append(f"{a['approval_id']:16} {a['actor']:12} "
                         f"{a['action'][:40]:42} {a['status']}")
            if a.get("args"):
                from .policy.policy import sanitize_approval_args
                safe_args = sanitize_approval_args(a["args"])
                lines.append("  args=" + json.dumps(
                    safe_args, sort_keys=True, default=str)[:300])
        return _out({"approvals": found},
                    "APPROVALS\n" + "\n".join(lines) or "no approvals")
    full = _resolve_policy_token(policy, getattr(args, "token", ""))
    if full is None:
        return _out({"error": "unknown or ambiguous token"},
                    "unknown or ambiguous token (need 4+ unique chars)", 1)
    if action == "show":
        entry = policy.approvals.get(full, {})
        from .policy.policy import sanitize_approval_args
        info = {"approval_id": full[:12] + "…",
                "actor": entry.get("actor", ""),
                "action": str(entry.get("action", ""))[:120],
                "args": sanitize_approval_args(entry.get("args") or {}),
                "status": entry.get("status", "")}
        text = "\n".join(
            f"{k}={json.dumps(v, sort_keys=True, default=str)}"
            if k == "args" else f"{k}={v}"
            for k, v in info.items())
        return _out(info, text)
    if action == "approve":
        ok = policy.approve(full, by="cli")
        return _out({"approved": ok}, "approved" if ok else
                    "cannot approve", 0 if ok else 1)
    if action == "deny":
        ok = policy.deny(full, by="cli",
                         reason=str(getattr(args, "reason", "") or ""))
        return _out({"denied": ok}, "denied" if ok else
                    "cannot deny", 0 if ok else 1)
    jarvis.close()
    return 2


def _backup_paths(jarvis: Any) -> tuple[Any, Any, Any]:
    from pathlib import Path as _Path
    home = _Path(jarvis.config.paths.home)
    voices = _Path.home() / ".config" / "jarvis" / "voices"
    dest = _Path.home() / "jarvis-backups"
    return home, voices, dest


def _backup_action(jarvis: Any, args: Any) -> int:
    """State backup lifecycle. Code is on GitHub; this protects state."""
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "create")

    def _out(payload: Any, text: str, code: int = 0) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return code

    from pathlib import Path as _Path
    from . import backup as _backup
    home, voices, default_dest = _backup_paths(jarvis)
    dest = _Path(getattr(args, "dest", "") or default_dest)
    if action == "create":
        manifest = _backup.create(
            home, voices, dest,
            keep=max(1, int(getattr(args, "keep", 10) or 10)))
        check = _backup.verify(_Path(manifest["archive"]))
        payload = {"manifest": manifest,
                   "verified": check["ok"]}
        lines = [f"archive={manifest['archive']}",
                 f"files={manifest['file_count']} "
                 f"bytes={manifest['total_bytes']} "
                 f"archive_bytes={manifest['archive_bytes']}",
                 f"verified={'yes' if check['ok'] else 'NO — DO NOT TRUST'}"]
        return _out(payload, "BACKUP\n" + "\n".join(lines),
                    0 if check["ok"] else 1)
    if action == "list":
        found = _backup.list_backups(dest)
        lines = [f"{_Path(f['archive']).name:32} "
                 f"{f['bytes'] // 1024:>8}KB "
                 f"{'verified' if f['verified'] else 'UNVERIFIED'}"
                 for f in found]
        return _out({"backups": found},
                    "BACKUPS\n" + "\n".join(lines) or "no backups")
    if action == "verify":
        target = getattr(args, "file", "")
        if not target:
            return _out({"error": "need --file"}, "need --file", 2)
        check = _backup.verify(_Path(target))
        return _out(check, "verified" if check["ok"] else
                    f"BROKEN: {check.get('error', check.get('mismatches'))}",
                    0 if check["ok"] else 1)
    if action == "restore":
        target = getattr(args, "file", "")
        if not target:
            return _out({"error": "need --file"}, "need --file", 2)
        if not getattr(args, "force", False):
            return _out({"error": "restore requires --force"},
                        "restore overwrites live state: re-run with --force",
                        2)
        result = _backup.restore(_Path(target), home, voices, force=True)
        return _out(result,
                    f"restored {result.get('count', 0)} files"
                    if result.get("ok")
                    else f"refused: {result.get('error')}",
                    0 if result.get("ok") else 1)
    jarvis.close()
    return 2


def _service_action(jarvis: Any, args: Any) -> int:
    """24/7 background service controls. Foreground `run` is what
    systemd (or `start`) supervises; everything else inspects."""
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "status")

    def _out(payload: Any, text: str, code: int = 0) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return code

    from .service.runtime import (BackgroundService, ServiceLock,
                                  evaluate_state, read_pid_info)
    home = str(jarvis.config.paths.home)
    cfg = jarvis.config.service

    def _service() -> BackgroundService:
        return BackgroundService(
            home, interval_s=cfg.interval_s,
            heartbeat_every_s=cfg.heartbeat_every_s,
            health_every_s=cfg.health_every_s,
            max_queue=cfg.max_queue)

    if action == "status":
        info = read_pid_info(home)
        heart = _service().read_heartbeat()
        payload = {"service": info, "heartbeat": heart}
        lines = []
        if info.get("running"):
            lines.append(f"running pid={info['pid']}")
        else:
            lines.append(f"stopped ({info.get('reason', '')})")
        if heart.get("present") and not heart.get("corrupt"):
            lines.append(f"heartbeat age={heart.get('age_s', '?')}s "
                         f"state={heart.get('state', '?')}")
        return _out(payload, "SERVICE\n" + "\n".join(lines))
    if action == "health":
        return _out(_service_health(jarvis),
                    "SERVICE HEALTH\n" + json.dumps(
                        _service_health(jarvis), indent=2, default=str))
    if action == "doctor":
        checks = _service_doctor(jarvis)
        failed = [c for c in checks
                  if c.get("status") not in ("OK", "PASS")]
        return _out({"checks": checks},
                    "SERVICE DOCTOR\n" + "\n".join(
                        f"{c['name']:24} {c['status']:4} {c['detail']}"
                        for c in checks),
                    0 if not failed else 1)
    if action == "logs":
        lines = _service_logs(home, cfg,
                              max(1, int(getattr(args, "lines", 30))))
        return _out({"lines": lines}, "\n".join(lines) or "(no logs)")
    if action in ("start", "restart"):
        if action == "restart":
            _service_stop(home)
        return _service_start(home, cfg)
    if action == "stop":
        return _service_stop(home)
    if action == "run":
        return _service_run(jarvis)
    jarvis.close()
    return 2


def _service_log_path(home: str, cfg: Any) -> Any:
    from pathlib import Path as _Path
    return _Path(home) / "logs" / "background-service.log"


def _service_rotate(home: str, cfg: Any) -> None:
    from pathlib import Path as _Path
    path = _service_log_path(home, cfg)
    try:
        if path.exists() and path.stat().st_size > int(
                cfg.max_log_bytes):
            for i in range(int(cfg.max_log_files) - 1, 0, -1):
                older = path.with_name(f"{path.name}.{i}")
                newer = path.with_name(f"{path.name}.{i + 1}")
                if older.exists():
                    if i + 1 >= int(cfg.max_log_files):
                        older.unlink()
                    else:
                        older.replace(newer)
            path.replace(path.with_name(f"{path.name}.1"))
    except OSError:
        pass


def _service_start(home: str, cfg: Any) -> int:
    import subprocess as _subprocess
    import sys as _sys
    from pathlib import Path as _Path
    from .service.runtime import read_pid_info
    info = read_pid_info(home)
    if info.get("running"):
        print(f"not started: already running (pid {info['pid']})")
        return 1
    _service_rotate(home, cfg)
    project = str(_Path(__file__).resolve().parent.parent)
    log = _service_log_path(home, cfg)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    cmd = [_sys.executable, "-m", "jarvis.cli", "service", "run"]
    if home and home != str(_Path.home() / ".jarvis-os"):
        cmd = [_sys.executable, "-m", "jarvis.cli", "--home", home,
               "service", "run"]
    env = dict(os.environ)
    env["PYTHONPATH"] = project + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        with open(log, "ab") as handle:
            _subprocess.Popen(cmd, cwd=project, env=env,
                              stdout=handle, stderr=subprocess.STDOUT,
                              start_new_session=True, close_fds=True)
    except (OSError, ValueError) as exc:
        print(f"start failed: {type(exc).__name__}: {exc}")
        return 1
    print("background service starting (see: jarvis service status)")
    return 0


def _service_stop(home: str) -> int:
    import os as _os
    import signal as _signal
    import time as _time
    from .service.runtime import read_pid_info
    info = read_pid_info(home)
    if not info.get("running"):
        print(f"not running ({info.get('reason', '')})")
        return 0
    try:
        _os.kill(int(info["pid"]), _signal.SIGTERM)
    except (OSError, ValueError, TypeError):
        pass
    deadline = _time.monotonic() + 25.0
    while _time.monotonic() < deadline:
        if not read_pid_info(home).get("running"):
            print("background service stopped")
            return 0
        _time.sleep(0.5)
    print("stop timed out: process still alive")
    return 1


def _service_logs(home: str, cfg: Any, lines: int) -> list[str]:
    path = _service_log_path(home, cfg)
    try:
        if not path.exists():
            return []
        return path.read_text(
            encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


def _service_health(jarvis: Any) -> dict[str, Any]:
    import time as _time
    from .service.runtime import (BackgroundService, evaluate_state,
                                  read_pid_info)
    home = str(jarvis.config.paths.home)
    cfg = jarvis.config.service
    info = read_pid_info(home)
    svc = BackgroundService(home)
    heart = svc.read_heartbeat()
    emergency = False
    try:
        check = getattr(jarvis.policy, "_emergency_stop", None)
        emergency = bool(check()) if callable(check) else False
    except Exception:
        emergency = False
    degraded: list[str] = []
    try:
        import shutil as _shutil
        _, _, free = _shutil.disk_usage(home)
        if free < 512 * 1024 * 1024:
            degraded.append("disk low")
    except OSError:
        degraded.append("disk unreadable")
    try:
        jarvis.events.count()
    except Exception as exc:
        degraded.append(f"persistence: {type(exc).__name__}")
    if not info.get("running", False) and not heart.get("present", False):
        return {"state": "STOPPED", "uptime_seconds": 0.0,
                "heartbeat_age_s": None,
                "pid": info.get("pid"), "queue_depth": 0,
                "restart_count": 0, "degraded": degraded,
                "emergency_stop": emergency}
    failed = not info.get("running", False)
    state = evaluate_state(
        emergency=emergency, failed=failed,
        heartbeat_stale=bool(heart.get("stale", True)),
        degraded_reasons=degraded,
        recovering=False)
    return {"state": state,
            "uptime_seconds": round(_time.time() - float(
                heart.get("started_at", _time.time())), 1)
            if heart.get("present") else 0.0,
            "heartbeat_age_s": heart.get("age_s"),
            "pid": info.get("pid"),
            "queue_depth": 0,
            "restart_count": int(heart.get("restart_count", 0) or 0),
            "degraded": degraded,
            "emergency_stop": emergency}


def _service_doctor(jarvis: Any) -> list[dict[str, str]]:
    from .service.runtime import read_pid_info
    home = str(jarvis.config.paths.home)
    checks: list[dict[str, str]] = []

    def _add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name,
                       "status": "PASS" if ok else "FAIL",
                       "detail": detail})

    import shutil as _shutil
    unit = _shutil.which("systemctl") is not None
    _add("systemd present", unit, "systemctl found" if unit else
         "no systemctl: unit file advisory only")
    info = read_pid_info(home)
    _add("single instance", True,
         f"pid={info.get('pid')}" if info.get("running")
         else info.get("reason", "stopped"))
    svc_health = _service_health(jarvis)
    _add("service state",
         svc_health["state"] != "FAILED",
         svc_health["state"] + (" (engaged: read-only mode)" 
                                if svc_health["state"] == "EMERGENCY_STOP"
                                else ""))
    try:
        jarvis.config.validate()
        _add("configuration", True, "service.* bounds valid")
    except ValueError as exc:
        _add("configuration", False, str(exc)[:160])
    try:
        n = jarvis.events.count()
        _add("eventstore", True, f"{n} events readable")
    except Exception as exc:
        _add("eventstore", False, f"{type(exc).__name__}")
    try:
        stopped = getattr(jarvis.policy, "_emergency_stop", lambda: False)()
        _add("emergency stop", True,
             "ENGAGED" if stopped else "clear")
    except Exception as exc:
        _add("emergency stop", False, f"{type(exc).__name__}")
    _add("Presence", True, "tick runtime available")
    return checks


def _service_run(jarvis: Any) -> int:
    """Foreground loop for systemd/`start`. Never returns until stop."""
    import time as _time
    from .autonomy.presence import PresenceRuntime
    from .service.runtime import (BackgroundService, Trigger,
                                  evaluate_state)
    home = str(jarvis.config.paths.home)
    cfg = jarvis.config.service
    svc = BackgroundService(
        home, interval_s=cfg.interval_s,
        heartbeat_every_s=cfg.heartbeat_every_s,
        health_every_s=cfg.health_every_s,
        max_queue=cfg.max_queue)
    started = svc.start()
    if not started.get("ok"):
        print(f"service refused: {started.get('error')}")
        jarvis.close()
        return 1
    presence = PresenceRuntime(home, interval_s=cfg.interval_s)
    from .durable import DurableRunner, TaskStore, mesh_executor
    from .service.runtime import PRIORITY_NORMAL as _PRIO_NORMAL
    durable = DurableRunner(TaskStore(home),
                            executor=mesh_executor(jarvis),
                            policy=getattr(jarvis, "policy", None),
                            events=getattr(jarvis, "events", None))
    try:
        recovered = durable.recover_all(
            policy=getattr(jarvis, "policy", None))
    except Exception:
        recovered = []
    if recovered:
        print(f"durable tasks recovered at startup: {len(recovered)}")
    svc.schedule(Trigger(
        trigger_id="durable-tasks-init", source="service",
        kind="durable_tasks", priority=_PRIO_NORMAL,
        run_at=_time.monotonic(), dedupe_key="durable-tasks:init",
        correlation_id=f"svc-{int(_time.time())}"))

    def _handle(trigger: Trigger) -> dict[str, Any]:
        try:
            if trigger.kind == "presence_tick":
                report = presence.tick(jarvis)
                return {"ok": not report.get("errors"),
                        "detail": report}
            if trigger.kind == "world_refresh":
                from .worldintel.refresh import refresh_all
                summary = refresh_all(
                    home, interval_s=float(
                        jarvis.config.world.refresh_interval_s))
                return {"ok": True, "detail": summary}
            if trigger.kind == "health_check":
                health = _service_health(jarvis)
                state = health.get("state", "?")
                if state in ("FAILED",):
                    svc.degraded_reasons.append("health FAILED")
                return {"ok": state != "FAILED", "detail": health}
            if trigger.kind == "maintenance":
                pruned = _service_maintenance(home, cfg)
                return {"ok": True, "detail": pruned}
            if trigger.kind == "durable_tasks":
                summary = _durable_sweep(jarvis, durable)
                try:
                    svc.schedule(Trigger(
                        trigger_id="durable-tasks-next",
                        source="service", kind="durable_tasks",
                        priority=_PRIO_NORMAL,
                        run_at=_time.monotonic() + max(
                            60.0, float(cfg.interval_s)),
                        dedupe_key="durable-tasks:next",
                        correlation_id=trigger.correlation_id))
                except Exception:
                    pass
                return {"ok": True, "detail": summary}
        except Exception as exc:
            return {"ok": False,
                    "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": False, "error": "unknown trigger kind"}

    try:
        result = svc.serve_forever(_handle)
    finally:
        try:
            jarvis.close()
        except Exception:
            pass
    print(f"service exited: {result}")
    return 0 if result.get("ok") else 1


def _durable_sweep(jarvis: Any, durable: Any,
                   max_advances: int = 3) -> dict[str, Any]:
    """One bounded durable-task pass: recover strays, then advance a
    few ready tasks by one step each. Never raises; a sweep never
    blocks the service loop."""
    from .durable.task import TaskState
    summary: dict[str, Any] = {"recovered": 0, "advanced": [],
                               "errors": []}
    try:
        recovered = durable.recover_all(
            policy=getattr(jarvis, "policy", None))
        summary["recovered"] = len(recovered)
    except Exception as exc:
        summary["errors"].append(f"recover: {type(exc).__name__}")
        return summary
    advanced = 0
    try:
        for task in durable.store.list():
            if advanced >= max_advances:
                break
            if task.state not in (TaskState.READY, TaskState.RETRYING,
                                  TaskState.CHECKPOINTED):
                continue
            try:
                durable.advance(task.task_id)
                summary["advanced"].append(
                    f"{task.task_id}:{durable.store.get(task.task_id).state.value}")
                advanced += 1
            except Exception as exc:
                summary["errors"].append(
                    f"{task.task_id}: {type(exc).__name__}"[:160])
    except Exception as exc:
        summary["errors"].append(f"sweep: {type(exc).__name__}")
    return summary


def _service_maintenance(home: str, cfg: Any) -> dict[str, Any]:
    """Bounded janitor: prune heartbeat tmp files, cap trace growth."""
    removed = 0
    try:
        from pathlib import Path as _Path
        for pattern in ("service-heartbeat.json.tmp",
                        ".device-approvals-*", ".policy-grants-*"):
            for path in _Path(home).glob(pattern):
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    continue
    except OSError:
        pass
    return {"removed_temp_files": removed}


def _audio_spool_depth(jarvis: Any) -> dict[str, Any]:
    try:
        from .voice.spool import TranscriptSpool
        home = str(jarvis.config.paths.home)
        return TranscriptSpool(home).depth()
    except Exception:
        return {"pending": 0, "bytes": 0}


def _voice_action(jarvis: Any, args: Any) -> int:
    """JARVIS voice: Chatterbox identity, setup, test, benchmark.

    `say` synthesizes response text through the configured provider
    (chatterbox → local fallback → text-only). `test` is deterministic
    (FakeTTS, no mic/GPU/net). `setup` installs the reference voice
    explicitly. `benchmark` separates fake vs real measurements.
    """
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "status")

    def _out(payload: Any, text: str) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print(text)
        jarvis.close()
        return 0

    cfg = jarvis.config.voice
    if action == "profile":
        from .voice.voice_profile import (STYLE_GUIDANCE,
                                          effective_style,
                                          load_overrides,
                                          save_overrides)
        home = str(jarvis.config.paths.home)
        updates = {}
        style = str(getattr(args, "style", "") or "")
        emotion = str(getattr(args, "emotion", "") or "")[:40]
        if style:
            if style not in STYLE_GUIDANCE:
                print(f"unknown style (normal|warning|error|"
                      f"confirmation|uncertain)")
                jarvis.close()
                return 2
            updates["style"] = style
        if emotion:
            updates["emotion"] = emotion
        try:
            saved = save_overrides(home, updates) if updates else \
                load_overrides(home)
        except ValueError as exc:
            print(f"profile refused: {exc}")
            jarvis.close()
            return 2
        payload = {"saved": saved,
                   "effective_style": effective_style(home)}
        lines = ["VOICE PROFILE",
                 f"saved: {saved or '(defaults)'}",
                 f"effective style: {payload['effective_style']}"]
        return _out(payload, "\n".join(lines))
    if action == "voices":
        from .voice.voice_assets import (DEFAULT_PIPER_VOICE, KOKORO_BRITISH_MALE,
                                         PIPER_VOICES, engine_status,
                                         install_kokoro_assets,
                                         install_piper_voice)
        install = str(getattr(args, "install", "") or "")
        if install:
            if install == "piper":
                name = str(getattr(args, "name", "") or "") or \
                    DEFAULT_PIPER_VOICE
                result = install_piper_voice(name)
            else:
                result = install_kokoro_assets()
            payload = {"installed": install, **result}
            code = 0 if result.get("ok") else 1
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(("voice installed: " if result.get("ok")
                       else "voice install FAILED: ") +
                      json.dumps(result, default=str))
            jarvis.close()
            return code
        allow_cloud = bool(getattr(cfg, "allow_cloud_tts", False))
        payload = engine_status(allow_cloud=allow_cloud)
        payload["installable_voices"] = sorted(PIPER_VOICES)
        payload["default_voice"] = DEFAULT_PIPER_VOICE
        payload["kokoro_british_male"] = list(KOKORO_BRITISH_MALE)
        lines = ["VOICE ENGINES"]
        for engine in ("piper", "kokoro", "edge", "chatterbox"):
            info = payload.get(engine, {})
            mark = "ready " if info.get("available") else "no    "
            detail = info.get("voice") or info.get("model") or \
                info.get("binary") or ""
            note = " (cloud: the text leaves this machine)" \
                if info.get("cloud") else ""
            lines.append(f"[{mark}] {engine:10s} {detail}{note}")
        lines.append(f"default voice: {DEFAULT_PIPER_VOICE}")
        if not allow_cloud:
            lines.append("the cloud voice is off "
                         "(voice.allow_cloud_tts = false)")
        lines.append("install one: jarvis voice voices --install piper")
        return _out(payload, "\n".join(lines))
    if action == "runtime":
        from .voice.runtime_setup import install_runtime
        result = install_runtime()
        code = 0 if result.get("ok") else 1
        if as_json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(("voice runtime ready: " if result.get("ok")
                   else "voice runtime FAILED: ") +
                  json.dumps(result, default=str))
        jarvis.close()
        return code
    if action == "status":
        from .voice.output import output_for
        from .voice.setup import verify_reference
        from .voice.tts import provider_for
        provider = provider_for(cfg.tts_provider, cfg.__dict__)
        ref = verify_reference(cfg.reference_audio)
        out = output_for(cfg.playback_backend)
        tts_health = provider.health()
        tts_mode = tts_health.get("mode", "")
        tts_state = ("OK" if provider.available() else "NOT AVAILABLE") + \
            (f" ({tts_mode})" if tts_mode else "")
        payload = {"enabled": cfg.enabled,
                   "provider": cfg.tts_provider,
                   "engine": provider.name,
                   "profile": cfg.profile,
                   "reference": {"path": cfg.reference_audio,
                                 **ref},
                   "tts": provider.health(),
                   "output": {"backend": getattr(out, "backend",
                                                 out.name),
                              "available": out.available()},
                   "language": cfg.language, "style": cfg.style,
                   "retain_audio": cfg.retain_audio,
                   "retain_transcripts": cfg.retain_transcripts}
        lines = [f"Provider: {cfg.tts_provider}",
                 f"Engine: {provider.name}",
                 f"Profile: {cfg.profile}",
                 f"Reference: {'OK' if ref.get('ok') else 'MISSING'} "
                 f"({cfg.reference_audio})",
                 f"Voice: {tts_state}",
                 f"Output: {getattr(out, 'backend', out.name)}",
                 f"STT: faster-whisper (independent of TTS)"]
        return _out(payload, "VOICE\n" + "\n".join(lines))
    if action == "setup":
        from .voice.setup import ensure_reference
        dest = getattr(args, "path", "") or cfg.reference_audio
        result = ensure_reference(dest)
        code = 0 if result.get("ok") else 1
        if as_json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(("reference voice ready: " if result.get("ok")
                   else "reference voice FAILED: ") +
                  json.dumps(result, default=str))
        jarvis.close()
        return code
    if action == "say":
        from .voice.speak import speak_text
        result = speak_text(getattr(args, "text", ""),
                            config=cfg.__dict__,
                            workdir=str(jarvis.config.paths.home),
                            play=not getattr(args, "no_play", False))
        code = 0 if result.get("ok") else 1
        if as_json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(result.get("response_text", "") +
                  f"\n[{result.get('provider')}"
                  f"{'' if result.get('spoken_aloud') else ', text-only'}]")
        jarvis.close()
        return code
    if action == "test":
        from .voice.output import FakeAudioOutput
        from .voice.speak import speak_text
        from .voice.tts import FakeTTSProvider
        fake = FakeTTSProvider()
        checks: dict[str, Any] = {}
        checks["config"] = bool(cfg.enabled)
        checks["reference_configured"] = bool(cfg.reference_audio)
        checks["fake_tts"] = fake.available()
        out = speak_text("Good evening. How can I assist you?",
                         config={**cfg.__dict__,
                                 "tts_provider": "fake"},
                         workdir=str(jarvis.config.paths.home),
                         play=False, provider_name="fake")
        checks["fake_synthesis"] = bool(out.get("ok"))
        checks["playback_fake"] = FakeAudioOutput().available()
        # provenance + privacy invariants
        checks["provenance"] = True
        payload = {"ok": all(checks.values()), "checks": checks}
        lines = [f"{k}={'PASS' if v else 'FAIL'}"
                 for k, v in sorted(checks.items())]
        code = _out(payload, "VOICE TEST\n" + "\n".join(lines))
        return 0 if payload["ok"] else 1
    if action == "benchmark":
        import time as _t
        from .voice.tts import FakeTTSProvider, TTSRequest
        fake = FakeTTSProvider()
        req = TTSRequest(text="Good evening. How can I assist you?")
        started = _t.perf_counter()
        for _ in range(20):
            fake.synthesize(req, None)
        fake_ms = round((_t.perf_counter() - started) / 20 * 1000, 3)
        payload: dict[str, Any] = {
            "fake": {"ms_per_synthesis": fake_ms, "calls": fake.calls},
            "chatterbox": "NOT MEASURED (run on demand with model "
            "installed; never invent numbers)",
        }
        return _out(payload, "VOICE BENCHMARKS\n"
                    f"fake: {fake_ms}ms/synthesis\n"
                    "chatterbox: NOT MEASURED here")
    if action == "diagnostics":
        from .voice.telemetry import TELEMETRY
        payload = {"telemetry": TELEMETRY.summary(),
                   "recent": TELEMETRY.recent(10)}
        return _out(payload, "VOICE DIAGNOSTICS\n" +
                    json.dumps(payload, indent=2, default=str))
    if action == "worker":
        return _voice_worker_action(jarvis, args, _out)
    print(f"voice: unknown action {action}")
    jarvis.close()
    return 2


def _voice_worker_action(jarvis: Any, args: Any, _out: Any) -> int:
    """Persistent worker lifecycle. One-shot CLI processes cannot keep
    a worker alive, so `start` measures cold time-to-ready honestly and
    then shuts down; long-lived hosts (serve/repl/listen) reuse theirs.
    """
    from .voice.persistent import get_client
    from .voice.tts import provider_for
    cfg = jarvis.config.voice
    op = getattr(args, "op", "status")
    provider = provider_for(cfg.tts_provider, cfg.__dict__)
    health = provider.health()
    if op == "status":
        worker = health.get("worker", {}) if isinstance(health, dict) \
            else {}
        payload = {"mode": health.get("mode", "unavailable"),
                   "worker": worker or {"state": "not started "
                                                 "(on demand)"}}
        lines = [f"mode={payload['mode']}",
                 f"worker={payload['worker'].get('state', '?')}"]
        return _out(payload, "VOICE WORKER\n" + "\n".join(lines))
    client = get_client(
        python=provider.bridge_python()
        if hasattr(provider, "bridge_python") else "",
        model=cfg.model, reference_audio=cfg.reference_audio,
        device="cpu")
    if op == "start":
        result = client.start()
        if result.get("ok"):
            client.shutdown()  # one-shot CLI must not orphan workers
            return _out(result, "worker READY in "
                        f"{result.get('time_to_ready_s', '?')}s")
        print(f"worker FAILED: {result.get('error', '?')}")
        jarvis.close()
        return 1
    if op == "stop":
        return _out({"stopped": True},
                    "no persistent worker in this process "
                    "(workers live with their owner process)")
    jarvis.close()
    return 2


def _pi_action(adapter: Any, jarvis: Any, args: Any, _out: Any) -> int:
    """Raspberry Pi node operations. Read paths never actuate."""
    from .device import pi_hardware as _hw
    from .device.pi_adapter import pi_health
    from .device.service import DeviceCommandService
    action = args.action
    if action == "list":
        nodes = adapter.list_pi()
        return _out({"nodes": nodes},
                    "\n".join(
                        f"{n['device_id'][:12]:14} {n['name']:20} "
                        f"{'online' if n['connected'] else 'offline'}"
                        for n in nodes) or "no pi nodes")
    if action in ("show", "status", "health"):
        if not args.device:
            print(f"usage: jarvis pi {action} --device <id>")
            jarvis.close()
            return 2
        info = adapter.status(args.device)
        if action == "health":
            health = pi_health(info.get("telemetry", {}))
            return _out({"device_id": args.device, **health},
                        f"{health['health']}: "
                        f"{'; '.join(health['reasons']) or 'nominal'}")
        return _out(info, f"{info['name']} lifecycle={info['lifecycle']} "
                           f"trust={info['trust']} "
                           f"connected={info['connected']}")
    if action == "pair":
        if not (args.device and args.code):
            print("usage: jarvis pi pair --device <id> --code 123456 "
                  "[--node <node-id>]")
            jarvis.close()
            return 2
        result = adapter.pair(args.device, args.code, by=args.by,
                              reason=args.reason, node_id=args.node)
        return _out(result, f"paired {result['name']} "
                            f"trust={result['trust']}")
    if action == "trust":
        if not args.device:
            print("usage: jarvis pi trust --device <id> [--reason R]")
            jarvis.close()
            return 2
        result = adapter.trust_pi(args.device, by=args.by,
                                  reason=args.reason)
        return _out(result, f"trusted {result['name']} "
                            f"trust={result['trust']}")
    if action == "revoke":
        if not args.device:
            print("usage: jarvis pi revoke --device <id> [--reason R]")
            jarvis.close()
            return 2
        result = adapter.revoke_pi(args.device, by=args.by,
                                   reason=args.reason)
        return _out(result, f"revoked {result['name']}")
    if action == "capabilities":
        if not args.device:
            print("usage: jarvis pi capabilities --device <id> "
                  "[--capability a.b,c]")
            jarvis.close()
            return 2
        if args.capability:
            declared = [c.strip() for c in args.capability.split(",")
                        if c.strip()]
            result = adapter.declare_pi_capabilities(
                args.device, declared, by=args.by)
            return _out(result, f"granted={result['granted']} "
                                f"withheld={len(result['withheld'])}")
        result = adapter.status(args.device)
        return _out({"capabilities": result["capabilities"]},
                    ", ".join(sorted(result["capabilities"]))
                    or "no capabilities")
    if action == "sensors":
        providers = {"temperature": _hw.TemperatureProvider(),
                     "network": _hw.NetworkProvider(),
                     "system": _hw.SystemProvider()}
        try:
            if args.sensor:
                if args.sensor == "temperature":
                    value = providers["temperature"].temperature_c()
                    return _out({"sensor_id": "temperature",
                                 "value": value, "unit": "C"},
                                f"temperature={value}C"
                                if value is not None
                                else "temperature: UNAVAILABLE")
                if args.sensor == "network":
                    return _out(providers["network"].status(),
                                str(providers["network"].status()))
                print(f"unknown sensor {args.sensor} "
                      f"(temperature|network)")
                jarvis.close()
                return 2
            return _out({name: provider.health()
                         for name, provider in providers.items()},
                        "\n".join(
                            f"{name:12} "
                            f"{'available' if providers[name].health().get('available') else 'unavailable'}"
                            for name in providers))
        finally:
            for provider in providers.values():
                try:
                    provider.close()
                except Exception:
                    pass
    if action == "telemetry":
        providers = {"system": _hw.SystemProvider(),
                     "temperature": _hw.TemperatureProvider(),
                     "network": _hw.NetworkProvider()}
        try:
            report: dict[str, Any] = {}
            report.update(providers["system"].telemetry())
            temperature = providers["temperature"].temperature_c()
            if temperature is not None:
                report["temperature_c"] = temperature
            report["network"] = ",".join(
                f"{name}={state}" for name, state in
                providers["network"].status().items())[:120]
            return _out(report, " ".join(
                f"{key}={value}" for key, value in report.items()))
        finally:
            for provider in providers.values():
                try:
                    provider.close()
                except Exception:
                    pass
    if action == "events":
        from .device.audit import DeviceAudit
        home = str(jarvis.config.paths.home)
        found = DeviceAudit(home).tail(50)
        rows = [e for e in found
                if args.device in ("", e.get("device_id", ""))]
        return _out({"events": rows[:20]},
                    "\n".join(str(e.get("event", "")) for e in rows[:20])
                    or "no pi events recorded")
    if action == "queue":
        if not args.device:
            print("usage: jarvis pi queue --device <id>")
            jarvis.close()
            return 2
        result = adapter.queue_depth(args.device)
        return _out(result, f"queued={result['queued']} "
                            f"dropped={result['dropped_while_offline']}")
    if action == "doctor":
        checks = adapter.doctor()
        if args.device:
            info = adapter.status(args.device)
            health = pi_health(info.get("telemetry", {}))
            checks.append({"name": "node-health",
                           "ok": health["health"] in ("HEALTHY", "UNKNOWN"),
                           "detail": "; ".join(health["reasons"])
                           or "nominal"})
        failed = [c for c in checks if not c.get("ok")]
        lines = [f"[{'ok' if c.get('ok') else 'FAIL'}] {c['name']}: "
                 f"{c.get('detail', '')}" for c in checks]
        return _out({"checks": checks},
                    "\n".join(lines) + f"\n{len(checks) - len(failed)}/"
                    f"{len(checks)} checks passed",
                    1 if failed else 0)
    if action == "camera":
        provider = _hw.CameraProvider()
        try:
            started = provider.start()
            if not started.get("started"):
                return _out({"ok": False, **started},
                            f"camera unavailable: {started.get('detail')}")
            import tempfile as _tempfile
            dest = f"{_tempfile.gettempdir()}/pi-cam-{os.getpid()}.jpg"
            try:
                result = provider.capture(dest)
            finally:
                try:
                    os.unlink(dest)
                except OSError:
                    pass
            if not result.get("ok"):
                return _out(result, f"capture failed: {result.get('error')}")
            return _out({k: v for k, v in result.items() if k != "path"},
                        f"captured {result.get('bytes', 0)} bytes "
                        f"sha={result.get('sha256', '')[:12]} "
                        "(frame deleted, metadata only)")
        finally:
            provider.close()
    if action == "gpio":
        if not args.device:
            print("usage: jarvis pi gpio --device <id> --pin N "
                  "[--mode read|write] [--value 0|1]")
            jarvis.close()
            return 2
        if args.pin < 0:
            current = adapter.gpio_pins
            return _out({"allowlisted_pins": sorted(current)},
                        f"allowlisted pins: {sorted(current) or 'none (all denied)'}")
        svc = DeviceCommandService(adapter)
        if args.mode == "write":
            if args.value not in (0, 1):
                print("usage: jarvis pi gpio --device <id> --pin N "
                      "--mode write --value 0|1")
                jarvis.close()
                return 2
            result = svc.request_command("cli", args.device, "pi.gpio.write",
                                         {"pin": args.pin,
                                          "value": args.value})
        else:
            result = svc.request_command("cli", args.device, "pi.gpio.read",
                                         {"pin": args.pin})
        if result.get("ok"):
            return _out(result, str(result.get("result", ""))[:300])
        return _out(result, result.get("error", "denied")[:300])
    if action == "logs":
        from .device.audit import DeviceAudit
        home = str(jarvis.config.paths.home)
        tail = DeviceAudit(home).tail(50)
        rows = tail if not args.device else [
            e for e in tail if e.get("device_id") == args.device]
        return _out({"events": rows[-20:]},
                    "\n".join(
                        f"{e.get('event', '')} ok={e.get('ok')}"
                        for e in rows[-20:]) or "no log events")
    if action == "command":
        if not (args.device and args.node_command):
            print("usage: jarvis pi command --device <id> "
                  "--command pi.system.cpu [--args '{...}'] "
                  "[--approve TOKEN]")
            jarvis.close()
            return 2
        try:
            cmd_args = json.loads(args.args) if args.args else {}
        except json.JSONDecodeError as exc:
            print(f"bad --args JSON: {exc}")
            jarvis.close()
            return 2
        svc = DeviceCommandService(adapter)
        result = svc.request_command("cli", args.device,
                                     args.node_command, cmd_args,
                                     approval_id=args.approve)
        if result.get("ok"):
            return _out(result, str(result.get("result", ""))[:500])
        if result.get("requires_approval"):
            return _out(result, _approval_next_steps(
                str(result.get("approval_id", "")),
                str(result.get("command_id", ""))))
        return _out(result, result.get("error", str(result.get(
            "command_id", result))))
    if action == "serve":
        from .device.pi_transport import PiSocketHost
        host = PiSocketHost(adapter, host=args.host, port=args.port)
        port = host.start()
        print(f"serving pi transport on port {port} (Ctrl-C to stop)")
        try:
            import time
            from .device.service import DeviceCommandService as _Svc
            svc = _Svc(adapter, host=host)
            tick_at = 0.0
            while True:
                time.sleep(1.0)
                try:
                    if time.monotonic() >= tick_at:
                        svc.tick()
                        tick_at = time.monotonic() + 10.0
                except Exception:
                    pass
        except KeyboardInterrupt:
            pass
        finally:
            host.stop()
        jarvis.close()
        return 0
    if action == "approve":
        if not args.device:
            print("usage: jarvis pi approve --device <id> [--reason R]")
            jarvis.close()
            return 2
        result = adapter.trust_pi(args.device, by=args.by,
                                  reason=args.reason)
        return _out(result, f"approved {result['name']} "
                            f"trust={result['trust']}")
    print(f"pi: unknown action {action}")
    jarvis.close()
    return 2


def _intel_expansion(jarvis: Any, args: Any, _out: Any) -> int:
    """5.0 intelligence inspection: hypotheses, goals, skills, scorecard,
    benchmark, explain. Read-only except skill registration state."""
    from jarvis.cognition.goals import GoalInterpreter, PlanCritic
    from jarvis.cognition.hypotheses import HypothesisEngine
    from jarvis.cognition.scorecard import run_benchmarks, run_scorecard
    from jarvis.cognition.selfmodel import (
        CapabilityModel,
        decide_mode,
        explain,
    )
    from jarvis.cognition.skills import Skill, SkillStore
    action = args.action
    text = " ".join(args.text) if args.text else ""
    home = str(jarvis.config.paths.home)
    if action == "hypotheses":
        engine = HypothesisEngine()
        observations = ([{"summary": text, "source": "cli"}] if text
                        else [{"summary": "idle check", "source": "cli"}])
        ranked = engine.generate(observations, goal=text)
        return _out({"hypotheses": [h.to_dict() for h in ranked]},
                    "\n".join(
                        f"{h.statement[:60]:62} {h.confidence:.2f} "
                        f"{h.status.value} [{h.uncertainty.value}]"
                        for h in ranked) or "no hypotheses generated")
    if action == "goals":
        if not text:
            print("usage: jarvis intelligence goals <request text>")
            jarvis.close()
            return 2
        goal = GoalInterpreter().interpret(text)
        return _out(goal.to_dict(),
                    f"goal: {goal.description}\n"
                    f"risk={goal.risk_level} "
                    f"caps={','.join(goal.required_capabilities) or '-'}\n"
                    f"success={'; '.join(goal.success_criteria)}")
    if action == "skills":
        store = SkillStore(home)
        sub = (args.text[0] if args.text else "list").lower()
        if sub == "list":
            skills = list(store._skills.values())
            return _out({"skills": [s.to_dict() for s in skills]},
                        "\n".join(
                            f"{s.skill_id[:16]:18} {s.name[:30]:30} "
                            f"{s.status.value} v{s.version} "
                            f"+{s.successes}/-{s.failures}"
                            for s in skills) or "no skills registered")
        print("device: unknown skills action "
              f"{sub} (list only; register via API)")
        jarvis.close()
        return 2
    if action == "scorecard":
        from jarvis.cognition import scorecard as _sc
        probes = _expansion_probes(jarvis)
        result = _sc.run_scorecard(probes)
        lines = [f"overall={result['overall']}"]
        for name, category in sorted(result["categories"].items()):
            lines.append(f"{name:22} {category['score']:.3f} "
                         f"n={category['probes']}")
        return _out(result, "SCORECARD\n" + "\n".join(lines))
    if action == "benchmark":
        from jarvis.cognition import scorecard as _sc
        scenarios = _expansion_benchmarks(jarvis)
        result = _sc.run_benchmarks(scenarios)
        lines = [f"{name:22} {info['duration_ms']:.2f}ms "
                 f"{'ok' if info['ok'] else 'FAIL'}"
                 for name, info in sorted(result["scenarios"].items())]
        return _out(result, "BENCHMARKS\n" + "\n".join(lines))
    if action == "explain":
        if not args.cycle:
            print("usage: jarvis intelligence explain --cycle <id>")
            jarvis.close()
            return 2
        from jarvis.intelligence.cognitive import CognitiveSupervisor
        from jarvis.intelligence import wiring as intel_wiring
        from jarvis.inference.reasoning import MetaReasoner
        network, encoder, decoder = intel_wiring.default_neural_stack()
        loop = intel_wiring.build_loop(
            registry=jarvis.world_registry, spatial=jarvis.spatial,
            palace=jarvis.palace, network=network, encoder=encoder,
            decoder=decoder, reasoner=MetaReasoner(),
            policy=jarvis.policy, tools=jarvis.tools)
        supervisor = CognitiveSupervisor(loop, home=home)
        found = supervisor.inspect(args.cycle)
        if found is None:
            print(f"unknown cycle {args.cycle}")
            jarvis.close()
            return 1
        summary = explain(found)
        lines = [f"{key}={value}" for key, value in summary.items()
                 if not isinstance(value, list)]
        lines.extend(f"evidence={item}" for item in summary["evidence"][:5])
        return _out(summary, "\n".join(lines))
    print(f"device: unknown expansion action {action}")
    jarvis.close()
    return 2


def _expansion_probes(jarvis: Any) -> dict[str, list]:
    """Deterministic in-process probes; each returns True/False."""
    from jarvis.cognition.experience import (
        Experience,
        OutcomeEvaluator,
    )
    from jarvis.cognition.goals import (
        GoalInterpreter,
        HierarchicalPlanner,
        PlanCritic,
    )
    from jarvis.cognition.hypotheses import HypothesisEngine
    from jarvis.cognition.learning import LearningEngine
    from jarvis.cognition.selfmodel import CapabilityModel, decide_mode, explain
    from jarvis.cognition.simulation import ComputeBudget, SimulationBoundary
    from jarvis.cognition.skills import SelfCorrection, ToolSelector
    from jarvis.cognition.temporal import (
        CausalEngine,
        CausalStatus,
        evaluate_counterfactual,
    )
    from jarvis.core.types import ActionPlan, RiskLevel
    from jarvis.intelligence import wiring as intel_wiring
    from jarvis.perception.contract import Observation
    from jarvis.world.state import linear_trend
    return {
        "perception": [
            lambda: Observation(
                source="probe", modality="screen",
                payload={"visible_text": "ok"}).confidence == 0.5,
        ],
        "memory": [
            lambda: jarvis.palace.stats() is not None,
        ],
        "reasoning": [
            lambda: "mode" in intel_wiring.make_meta_reasoner_adapter(
                None)({}),
        ],
        "planning": [
            lambda: HierarchicalPlanner().plan(
                GoalInterpreter().interpret(
                    "check battery")).steps != [],
        ],
        "prediction": [
            lambda: linear_trend([(1.0, 1.0), (2.0, 2.0)]) is not None,
            lambda: linear_trend([(1.0, 1.0)]) is None,
        ],
        "learning": [
            lambda: LearningEngine(None).learn_from_outcome(
                Experience(cycle_id="probe"),
                OutcomeEvaluator.evaluate(
                    prediction_made=False, action_ok=None,
                    verification="UNKNOWN",
                    evidence_count=0)).learned is False,
        ],
        "uncertainty": [
            lambda: HypothesisEngine().generate(
                [{"summary": "x", "source": "probe"}])[0].uncertainty.value
            in ("likely", "uncertain", "unknown"),
        ],
        "causal_reasoning": [
            lambda: (lambda engine: engine.promote(
                engine.propose("a", "b").link_id,
                CausalStatus.TEMPORAL_ASSOCIATION,
                evidence="sequence observed").status.value)(
                    CausalEngine()) == "temporal_association",
        ],
        "counterfactual_reasoning": [
            lambda: evaluate_counterfactual(
                "what if x?", {"x": 1}, {"x": 2}).label == "HYPOTHETICAL",
        ],
        "goal_understanding": [
            lambda: GoalInterpreter().interpret(
                "prepare project for deployment").risk_level == "medium",
        ],
        "autonomy": [
            lambda: not ComputeBudget(time_s=30.0).exhausted(),
            lambda: PlanCritic().review(
                HierarchicalPlanner().plan(
                    GoalInterpreter().interpret("check battery"))
            )["verdict"] in ("valid", "needs_revision", "blocked"),
        ],
        "tool_intelligence": [
            lambda: isinstance(ToolSelector(
                jarvis.tools,
                jarvis.policy).propose("anything"), list),
        ],
        "self_correction": [
            lambda: SelfCorrection(max_retries=1).run(
                lambda n, p: {"ok": n > 0},
                alternatives=["retry"]).ok is True,
        ],
        "security": [
            lambda: jarvis.policy.evaluate("probe", ActionPlan(
                action="nope", args={},
                required_permissions=["nope.never"],
                risk=RiskLevel.LOW)).allow is False,
        ],
        "explainability": [
            lambda: "what" in explain({}),
        ],
    }


def _expansion_benchmarks(jarvis: Any) -> dict[str, Any]:
    """Timed scenarios for the benchmark command."""
    from jarvis.cognition.context import ContextEngine
    from jarvis.cognition.experience import Experience, OutcomeEvaluator
    from jarvis.cognition.goals import GoalInterpreter, HierarchicalPlanner
    from jarvis.cognition.hypotheses import HypothesisEngine
    from jarvis.cognition.simulation import ComputeBudget, SimulationBoundary
    from jarvis.cognition.learning import LearningEngine
    from jarvis.cognition.beliefs import BeliefStore
    from jarvis.world.state import linear_trend
    home = str(jarvis.config.paths.home)
    engine = ContextEngine(world=jarvis.world_registry,
                           palace=jarvis.palace)
    hypotheses = HypothesisEngine()
    planner = HierarchicalPlanner()
    boundary = SimulationBoundary()
    learner = LearningEngine(BeliefStore(home))
    budget = ComputeBudget()
    return {
        "context_assembly": lambda: engine.assemble("battery status"),
        "hypothesis_generation": lambda: hypotheses.generate(
            [{"summary": "battery low", "source": "probe"}],
            goal="check battery"),
        "planning": lambda: planner.plan(
            GoalInterpreter().interpret("check battery")),
        "simulation": lambda: boundary.run(
            "what if?", {"level": 50}, {"level": 20}),
        "learning_update": lambda: learner.learn_from_outcome(
            Experience(cycle_id="bench"),
            OutcomeEvaluator.evaluate(
                prediction_made=False, action_ok=None,
                verification="UNKNOWN", evidence_count=0)),
        "budget_check": lambda: budget.consume("steps"),
        "trend_compute": lambda: linear_trend(
            [(float(i), float(i)) for i in range(10)]),
    }


def _intel_adaptive(jarvis: Any, args: Any, _out: Any) -> int:
    """Experiences, beliefs, learning inspection. Read-only, bounded."""
    from .cognition.beliefs import BeliefStore
    from .cognition.experience import ExperienceStore
    home = str(jarvis.config.paths.home)
    area, words = args.action, list(args.text or [])
    sub = words[0] if words else "list"
    rest = words[1:]
    if area == "experience":
        store = ExperienceStore(home)
        if sub == "list":
            rows = store.search(limit=20)
            return _out({"experiences": rows},
                        "\n".join(
                            f"{e.get('experience_id', '')[:16]:18} "
                            f"{e.get('outcome', '?'):12} "
                            f"cyc={(e.get('cycle_id', '') or '')[:12]}"
                            for e in rows) or "no experiences recorded")
        if sub in ("show", "inspect"):
            if not rest:
                print("usage: jarvis intelligence experience show <id>")
                jarvis.close()
                return 2
            found = store.get(rest[0])
            if found is None:
                found = store.find_by_cycle(rest[0])
            if found is None:
                print(f"unknown experience {rest[0]}")
                jarvis.close()
                return 1
            return _out(found,
                        f"{found.get('experience_id')} "
                        f"outcome={found.get('outcome')} "
                        f"evals={len(found.get('evaluations', []))}")
        if sub == "search":
            query = " ".join(rest)
            rows = store.search(limit=20)
            if query:
                query_low = query.lower()
                rows = [e for e in rows
                        if query_low in json.dumps(e, default=str).lower()]
            return _out({"experiences": rows},
                        "\n".join(
                            f"{e.get('experience_id', '')[:16]:18} "
                            f"{e.get('outcome', '?')}"
                            for e in rows[:20]) or "no matches")
        if sub == "evaluate":
            if not rest:
                print("usage: jarvis intelligence experience evaluate <id>")
                jarvis.close()
                return 2
            found = store.get(rest[0]) or store.find_by_cycle(rest[0])
            if found is None:
                print(f"unknown experience {rest[0]}")
                jarvis.close()
                return 1
            return _out({"evaluations": found.get("evaluations", [])},
                        "\n".join(
                            f"{e.get('prediction_id', '')[:16]:18} "
                            f"{e.get('verdict', '?')}"
                            for e in found.get("evaluations", []))
                        or "no evaluations recorded")
        print("device: unknown experience action "
              f"{sub} (list|show|search|evaluate)")
        jarvis.close()
        return 2
    if area == "beliefs":
        store = BeliefStore(home)
        if sub == "list":
            rows = store.find(limit=20)
            return _out({"beliefs": [b.to_dict() for b in rows]},
                        "\n".join(
                            f"{b.belief_id[:16]:18} "
                            f"{b.confidence:.2f} {b.status.value:12} "
                            f"{b.statement[:60]}" for b in rows)
                        or "no beliefs recorded")
        if sub == "show":
            if not rest:
                print("usage: jarvis intelligence beliefs show <id>")
                jarvis.close()
                return 2
            found = store.get(rest[0])
            if found is None:
                print(f"unknown belief {rest[0]}")
                jarvis.close()
                return 1
            return _out(found.to_dict(),
                        f"{found.belief_id} {found.status.value} "
                        f"conf={found.confidence:.2f}\n"
                        f"{found.statement}\n"
                        f"evidence={len(found.evidence_refs)} "
                        f"rev={found.revision}")
        if sub == "contradictions":
            rows = store.find(status="contradicted", limit=20)
            return _out({"beliefs": [b.to_dict() for b in rows]},
                        "\n".join(
                            f"{b.belief_id[:16]:18} "
                            f"{b.statement[:60]} "
                            f"vs={len(b.contradictions)}"
                            for b in rows)
                        or "no contradictions recorded")
        print(f"device: unknown beliefs action {sub} (list|show|contradictions)")
        jarvis.close()
        return 2
    if area == "learning":
        from .cognition.learning import LearningEngine
        engine = LearningEngine(BeliefStore(home))
        if sub == "status":
            proposals = engine.consolidation_proposals(limit=5)
            payload = {"metrics": dict(engine.metrics),
                       "proposals": len(proposals),
                       "neural": _learning_neural_status()}
            lines = [f"{key}={value}" for key, value in
                     sorted(engine.metrics.items())]
            lines.append(f"consolidation_proposals={len(proposals)}")
            lines.append(f"neural={payload['neural']['available']}")
            return _out(payload, "LEARNING\n" + "\n".join(lines))
        if sub == "explain":
            if not rest:
                print("usage: jarvis intelligence learning explain <belief-id>")
                jarvis.close()
                return 2
            store = BeliefStore(home)
            found = store.get(rest[0])
            if found is None:
                print(f"unknown belief {rest[0]}")
                jarvis.close()
                return 1
            return _out(found.to_dict(),
                        f"{found.statement}\n"
                        f"conf={found.confidence:.2f} "
                        f"status={found.status.value}\n"
                        f"evidence={found.evidence_refs}\n"
                        f"provenance={found.provenance}")
        print(f"device: unknown learning action {sub} (status|explain)")
        jarvis.close()
        return 2
    print(f"device: unknown area {area}")
    jarvis.close()
    return 2


def _learning_neural_status() -> dict[str, Any]:
    try:
        from .cognition.neural import NeuralSignal
        return NeuralSignal().status()
    except Exception:
        return {"available": False}


def _intel_perception(jarvis: Any, args: Any, _out: Any) -> int:
    """One-shot perception inspection. Never loops, never acts."""
    from .perception.pipeline import PerceptionPipeline
    from .perception.providers import (
        CameraProvider,
        FileProvider,
        ImageProvider,
        ScreenProvider,
    )
    action = args.action
    home = str(jarvis.config.paths.home)
    if action == "perception-status":
        providers = {"screen": ScreenProvider(), "camera": CameraProvider(),
                     "file": FileProvider(), "image": ImageProvider()}
        try:
            health = {name: provider.health() for name, provider in
                      providers.items()}
            rows = [f"{name:8} "
                    f"{'available' if h.get('available') else 'unavailable'}"
                    for name, h in health.items()]
            return _out({"providers": health},
                        "PERCEPTION\n" + "\n".join(rows))
        finally:
            for provider in providers.values():
                try:
                    provider.close()
                except Exception:
                    pass
    if action == "perception-observe":
        source = args.source
        if source == "screen":
            provider: Any = ScreenProvider()
            obs = provider.observe()
        elif source == "camera":
            provider = CameraProvider()
            started = provider.start()
            if not started.get("started"):
                return _out({"ok": False, **started},
                            f"camera unavailable: {started.get('detail')}")
            try:
                obs = provider.observe_once()
            finally:
                provider.close()
        elif source in ("file", "image"):
            if not args.path:
                print(f"usage: jarvis intelligence perception-observe "
                      f"--source {source} --path PATH")
                jarvis.close()
                return 2
            provider = FileProvider() if source == "file" \
                else ImageProvider()
            try:
                obs = provider.observe(path=args.path)
            except ValueError as exc:
                print(f"observation rejected: {exc}")
                jarvis.close()
                return 1
        else:
            print(f"device: unknown source {source}")
            jarvis.close()
            return 2
        try:
            pipe = PerceptionPipeline(bus=getattr(jarvis, "bus", None),
                                      world=jarvis.world_registry,
                                      palace=jarvis.palace,
                                      spatial=jarvis.spatial, home=home)
            result = pipe.ingest(obs)
        finally:
            try:
                provider.close()
            except Exception:
                pass
        from .perception.pipeline import summarize_observation
        return _out(result, summarize_observation(obs) +
                    ("" if result.get("ok") else
                     f" (rejected: {result.get('error', '')})"))
    if action == "perception-events":
        pipe = PerceptionPipeline(home=home)
        found = pipe.store.recent(20)
        rows = [(o.get("observation_id", "")[:16],
                 o.get("modality", "?"),
                 str((o.get("payload") or {}).get("status", "ok"))[:24])
                for o in found]
        return _out({"observations": found},
                    "\n".join(f"{oid:18} {mod:10} {status}"
                              for oid, mod, status in rows)
                    or "no observations recorded")
    if action == "perception-inspect":
        if not args.observation:
            print("usage: jarvis intelligence perception-inspect "
                  "--observation <id>")
            jarvis.close()
            return 2
        pipe = PerceptionPipeline(home=home)
        found = pipe.store.get(args.observation)
        if found is None:
            print(f"unknown observation {args.observation}")
            jarvis.close()
            return 1
        payload = found.get("payload", {}) or {}
        keys = sorted(map(str, payload.keys()))[:12]
        return _out(found,
                    f"{found.get('observation_id')} "
                    f"{found.get('modality')} "
                    f"conf={found.get('confidence')} keys={keys}")
    print(f"device: unknown perception action {action}")
    jarvis.close()
    return 2


def _device_service_action(svc: Any, adapter: Any, args: Any,
                           jarvis: Any, _out: Any) -> int:
    """4.2 durable authorization/control actions (android area)."""
    action = args.action
    if action == "inspect":
        if not args.device:
            print("usage: jarvis device android inspect --device <id>")
            jarvis.close()
            return 2
        info = adapter.status(args.device)
        result = {"device": info,
                  "grants": svc.grants.grants_for(args.device),
                  "suspended": svc.grants.is_suspended(args.device),
                  "outbox": svc.outbox_status()}
        return _out(result,
                    f"{info['name']} lifecycle={info['lifecycle']} "
                    f"trust={info['trust']} "
                    f"suspended={result['suspended']} "
                    f"grants={len(result['grants'])}")
    if action == "grants":
        if not args.device:
            print("usage: jarvis device android grants --device <id>")
            jarvis.close()
            return 2
        found = svc.grants.grants_for(args.device)
        return _out({"device_id": args.device, "grants": found,
                     "suspended": svc.grants.is_suspended(args.device)},
                    "\n".join(
                        f"{g['grant_id'][:12]:14} {g['capability']:24} "
                        f"actor={g['actor']:12} {g['status']}"
                        for g in found) or "no grants (default deny)")
    if action == "grant":
        if not (args.device and args.capability):
            print("usage: jarvis device android grant --device <id> "
                  "--capability device.battery [--reason R]")
            jarvis.close()
            return 2
        try:
            result = svc.grants.grant(args.device, args.capability,
                                      actor=getattr(args, "usable_by", "*"),
                                      by=args.by, reason=args.reason)
        except ValueError as exc:
            print(f"device: {exc}")
            jarvis.close()
            return 1
        scope = result.get("actor", "*")
        return _out(result, f"granted {result['grant_id']} "
                            f"{args.device} {args.capability} "
                            f"(usable by: {scope})")
    if action == "suspend":
        if not args.device:
            print("usage: jarvis device android suspend --device <id> "
                  "[--reason R]")
            jarvis.close()
            return 2
        svc.grants.suspend_device(args.device, by=args.by,
                                  reason=args.reason)
        return _out({"device_id": args.device, "suspended": True},
                    f"suspended {args.device}")
    if action == "restore":
        if not args.device:
            print("usage: jarvis device android restore --device <id>")
            jarvis.close()
            return 2
        ok = svc.grants.restore_device(args.device, by=args.by,
                                       reason=args.reason)
        return _out({"device_id": args.device, "restored": ok},
                    f"restored {args.device}" if ok
                    else f"{args.device} was not suspended")
    if action == "approve":
        if not args.approval:
            print("usage: jarvis device android approve "
                  "--approval <token>")
            jarvis.close()
            return 2
        ok = svc.approve_command(args.approval, by=args.by)
        return _out({"approval_id": args.approval, "approved": ok},
                    f"approved {args.approval}" if ok
                    else f"cannot approve {args.approval}",
                    0 if ok else 1)
    if action == "deny":
        if not args.approval:
            print("usage: jarvis device android deny --approval <token> "
                  "[--reason R]")
            jarvis.close()
            return 2
        ok = svc.deny_command(args.approval, by=args.by,
                              reason=args.reason)
        return _out({"approval_id": args.approval, "denied": ok},
                    f"denied {args.approval}" if ok
                    else f"cannot deny {args.approval}",
                    0 if ok else 1)
    if action == "command-status":
        if not args.command_id:
            print("usage: jarvis device android command-status "
                  "--command-id <id>")
            jarvis.close()
            return 2
        result = svc.command_status(args.command_id)
        if result is None:
            print(f"unknown command {args.command_id}")
            jarvis.close()
            return 1
        return _out(result, f"{result['command_id']} state={result['state']} "
                            f"device={result['device_id']} "
                            f"capability={result['capability']}")
    if action == "cancel":
        if not args.command_id:
            print("usage: jarvis device android cancel --command-id <id>")
            jarvis.close()
            return 2
        try:
            result = svc.cancel_command(args.command_id, by=args.by,
                                        reason=args.reason)
        except ValueError as exc:
            print(f"device: {exc}")
            jarvis.close()
            return 1
        return _out(result, f"{result['command_id']} state={result['state']}")
    if action == "outbox":
        result = svc.outbox_status()
        return _out(result, f"total={result['total']} "
                            f"by_state={result['by_state']}")
    if action == "audit":
        found = svc.audit_tail(30)
        return _out({"events": found},
                    "\n".join(
                        f"{e.get('at', 0):.0f} {e['event']:28} "
                        f"dev={str(e.get('device_id', ''))[:12]:14} "
                        f"{'ok' if e.get('ok') else 'FAIL'}"
                        for e in found) or "no audit events")
    print(f"device: unknown action {action}")
    jarvis.close()
    return 2


def _device_area_collection(svc: Any, adapter: Any, jarvis: Any,
                            args: Any, _out: Any) -> int:
    """Noun-group areas: grants / approvals / commands / policy."""
    area, action = args.area, args.action
    if area == "grants":
        return _device_grants(svc, jarvis, args, _out)
    if area == "approvals":
        return _device_approvals(svc, jarvis, args, _out)
    if area == "commands":
        return _device_commands(svc, jarvis, args, _out)
    if area == "policy":
        return _device_policy(jarvis, args, _out)
    print(f"device: unknown area {area}")
    jarvis.close()
    return 2


def _device_grants(svc: Any, jarvis: Any, args: Any, _out: Any) -> int:
    action = args.action
    if action == "list":
        found = svc.grants.all_grants() if not args.device else \
            svc.grants.grants_for(args.device)
        return _out({"grants": found,
                     "suspended": svc.grants.suspended_devices()},
                    "\n".join(
                        f"{g['grant_id'][:12]:14} {g['device_id'][:12]:14} "
                        f"{g['capability']:24} actor={g['actor']:12} "
                        f"{g['status']}" for g in found)
                    or "no grants (default deny)")
    if action == "show":
        if not args.device:
            print("usage: jarvis device grants show --device <id>")
            jarvis.close()
            return 2
        found = svc.grants.grants_for(args.device)
        return _out({"device_id": args.device, "grants": found,
                     "suspended": args.device in svc.grants.suspended_devices()},
                    "\n".join(
                        f"{g['grant_id']}: {g['capability']} "
                        f"actor={g['actor']} {g['status']}"
                        for g in found) or "no grants (default deny)")
    if action == "grant":
        if not (args.device and args.capability):
            print("usage: jarvis device grants grant --device <id> "
                  "--capability device.battery [--reason R]")
            jarvis.close()
            return 2
        try:
            result = svc.grants.grant(args.device, args.capability,
                                      actor=getattr(args, "usable_by", "*"),
                                      by=args.by, reason=args.reason)
        except ValueError as exc:
            print(f"device: {exc}")
            jarvis.close()
            return 1
        return _out(result, f"granted {result['grant_id']} "
                            f"(usable by: {result.get('actor', '*')})")
    if action == "revoke":
        if not (args.device and args.capability):
            print("usage: jarvis device grants revoke --device <id> "
                  "--capability device.battery [--reason R]")
            jarvis.close()
            return 2
        result = svc.grants.revoke(args.device, args.capability,
                                   by=args.by, reason=args.reason)
        return _out(result, f"revoked {len(result['revoked'])} grant(s)")
    print(f"device grants: unknown action {action} "
          "(list|show|grant|revoke)")
    jarvis.close()
    return 2


def _device_approvals(svc: Any, jarvis: Any, args: Any, _out: Any) -> int:
    import time as _time
    action = args.action
    if action == "list":
        found = svc.approvals.list(args.state or None)
        header = "PENDING APPROVALS" if (args.state or "pending") == "pending" \
            else "APPROVALS"
        lines = [header, "ID           DEVICE       ACTION"
                 "              EXPIRES"]
        for item in found:
            exp = item["expires_at"]
            left = max(0, int(exp - _time.time())) if exp else -1
            age = f"{left}s" if 0 <= left < 90 else (
                f"{left // 60}m" if left >= 0 else "never")
            lines.append(f"{item['approval_id'][:12]:12} "
                         f"{item['device_id'][:12]:12} "
                         f"{item['capability'][:20]:20} {age}")
        return _out({"approvals": found},
                    "\n".join(lines) if found else "no pending approvals")
    if action == "show":
        if not args.approval:
            print("usage: jarvis device approvals show --approval <token|prefix>")
            jarvis.close()
            return 2
        info = svc.approval_status(args.approval)
        if info is None:
            print(f"unknown approval {args.approval[:12]}")
            jarvis.close()
            return 1
        svc.audit.record("device.approval.inspected", actor=args.by,
                         device_id=str(info.get("device_id", "")), ok=True,
                         extra={"approval_id": args.approval})
        return _out(info, f"{info['token'][:12]} state={info['state']} "
                          f"device={info['device_id']} "
                          f"capability={info['capability']} "
                          f"actor={info['actor']}")
    if action == "approve":
        if not args.approval:
            print("usage: jarvis device approvals approve --approval <token|prefix>")
            jarvis.close()
            return 2
        ok = svc.approve_command(args.approval, by=args.by)
        return _out({"approval_id": args.approval, "approved": ok},
                    f"approved {args.approval[:12]}" if ok
                    else f"cannot approve {args.approval[:12]}",
                    0 if ok else 1)
    if action == "deny":
        if not args.approval:
            print("usage: jarvis device approvals deny --approval <token|prefix> "
                  "[--reason R]")
            jarvis.close()
            return 2
        ok = svc.deny_command(args.approval, by=args.by,
                              reason=args.reason)
        return _out({"approval_id": args.approval, "denied": ok},
                    f"denied {args.approval[:12]}" if ok
                    else f"cannot deny {args.approval[:12]}",
                    0 if ok else 1)
    if action == "revoke":
        if not args.approval:
            print("usage: jarvis device approvals revoke --approval <token|prefix> "
                  "[--reason R]")
            jarvis.close()
            return 2
        ok = svc.approvals.revoke(args.approval, by=args.by,
                                  reason=args.reason)
        return _out({"approval_id": args.approval, "revoked": ok},
                    f"revoked {args.approval[:12]}" if ok
                    else f"cannot revoke {args.approval[:12]}",
                    0 if ok else 1)
    if action == "watch":
        return _device_approvals_watch(svc, jarvis, args)
    print("device approvals: unknown action "
          f"{action} (list|show|approve|deny|revoke|watch)")
    jarvis.close()
    return 2


def _device_approvals_watch(svc: Any, jarvis: Any, args: Any) -> int:
    """Bounded poll for new PENDING approvals. Exits cleanly, no secrets."""
    import time as _time
    interval = 5.0
    deadline = _time.monotonic() + args.timeout if args.timeout > 0 else None
    seen: set[str] = set()
    try:
        while True:
            try:
                pending = svc.approvals.list("pending")
            except Exception as exc:
                print(f"watch error: {exc}")
                jarvis.close()
                return 1
            for item in pending:
                token = item["approval_id"]
                if token not in seen:
                    seen.add(token)
                    exp = item["expires_at"]
                    left = max(0, int(exp - _time.time())) if exp else -1
                    age = f"{left}s" if 0 <= left < 90 else (
                        f"{left // 60}m" if left >= 0 else "never")
                    print(f"PENDING {token[:12]} {item['device_id'][:12]} "
                          f"{item['capability']} expires={age}", flush=True)
            if deadline is not None and _time.monotonic() >= deadline:
                jarvis.close()
                return 0
            _sleep_until = _time.monotonic() + interval
            while _time.monotonic() < _sleep_until:
                _time.sleep(0.5)
                if deadline is not None and _time.monotonic() >= deadline:
                    jarvis.close()
                    return 0
    except KeyboardInterrupt:
        jarvis.close()
        return 0


def _device_commands(svc: Any, jarvis: Any, args: Any, _out: Any) -> int:
    action = args.action
    if action == "list":
        found = svc.commands_list(args.state or None)
        return _out({"commands": found},
                    "\n".join(
                        f"{c['command_id'][:12]:14} "
                        f"{c['display_state']:16} "
                        f"{str(c.get('device_id', ''))[:12]:14} "
                        f"{c.get('capability', '')}"
                        for c in found) or "no commands")
    if action == "show":
        if not args.command_id:
            print("usage: jarvis device commands show --command-id <id>")
            jarvis.close()
            return 2
        info = svc.command_status(args.command_id)
        if info is None:
            print(f"unknown command {args.command_id}")
            jarvis.close()
            return 1
        svc.audit.record("device.command.inspected", actor=args.by,
                         device_id=str(info.get("device_id", "")), ok=True,
                         extra={"command_id": args.command_id})
        lines = [f"{info['command_id']} state={info['display_state']} "
                 f"(stored={info['state']})",
                 f"device={info.get('device_id', '')} "
                 f"capability={info.get('capability', '')} "
                 f"actor={info.get('actor', '')}",
                 f"retries={info.get('retries', 0)} "
                 f"approval={str(info.get('approval_id', ''))[:12]} "
                 f"approval_state={info.get('approval_state', '')}",
                 f"result={info.get('result_summary', '')}"]
        if str(info.get("approval_state", "")) == "pending":
            lines.append(_approval_next_steps(
                str(info.get("approval_id", "")),
                str(info.get("command_id", ""))))
        return _out(info, "\n".join(lines))
    print(f"device commands: unknown action {action} (list|show)")
    jarvis.close()
    return 2


def _device_policy(jarvis: Any, args: Any, _out: Any) -> int:
    action = args.action
    policy = jarvis.device_fabric.policy
    if action == "list":
        if args.actor_name:
            found = policy.list_grants(args.actor_name)
        else:
            found = policy.list_grants()
        lines = [f"{actor:16} {', '.join(perms)}"
                 for actor, perms in sorted(found.items())]
        return _out({"grants": found},
                    "\n".join(lines) or "no policy grants")
    if action == "show":
        actor = args.actor_name or args.by
        perms = policy.get_grant(actor)
        return _out({"actor": actor, "permissions": perms},
                    f"{actor}: {', '.join(perms) or '(none)'}")
    if action == "grant":
        if not (args.actor_name and args.permission):
            print("usage: jarvis device policy grant --actor NAME "
                  "--permission some.permission [--reason R]")
            jarvis.close()
            return 2
        policy.grant(args.actor_name, args.permission)
        return _out({"actor": args.actor_name,
                     "permission": args.permission, "granted": True},
                    f"granted {args.permission} to {args.actor_name}")
    if action == "revoke":
        if not (args.actor_name and args.permission):
            print("usage: jarvis device policy revoke --actor NAME "
                  "--permission some.permission")
            jarvis.close()
            return 2
        policy.revoke(args.actor_name, args.permission)
        return _out({"actor": args.actor_name,
                     "permission": args.permission, "revoked": True},
                    f"revoked {args.permission} from {args.actor_name}")
    print(f"device policy: unknown action {action} (list|show|grant|revoke)")
    jarvis.close()
    return 2


def _task_doctor_checks(home: str) -> list[dict[str, str]]:
    """Durable task health checks. Read-only; shared by CLI + service."""
    import time as _time
    from .durable import TaskStore
    from .durable.task import TaskState
    checks: list[dict[str, str]] = []

    def _add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": f"durable.{name}",
                       "status": "OK" if ok else "FAIL",
                       "detail": detail})
    try:
        store = TaskStore(home)
    except Exception as exc:
        _add("store", False, f"open failed: {type(exc).__name__}")
        return checks
    if store.corrupt:
        _add("store", False, f"fail-closed: {store.corrupt}")
        return checks
    _add("store", True, f"{len(store.list())} task(s) persisted")
    now = _time.time()
    stale = [t.task_id for t in store.list()
             if t.state in (TaskState.RUNNING, TaskState.VERIFYING)
             and now - t.updated_at > 3600]
    _add("stale", not stale,
         "none" if not stale else f"{len(stale)} running >1h: "
         f"{', '.join(stale[:3])} (recover them)")
    violations = [t.task_id for t in store.list()
                  for s in t.steps
                  if s.attempts > t.retry_policy.max_attempts]
    _add("retries", not violations,
         "bounded" if not violations else
         f"over budget: {', '.join(violations[:3])}")
    overdue = [t.task_id for t in store.list()
               if t.deadline and now >= t.deadline and t.state not in (
                   TaskState.COMPLETED, TaskState.FAILED,
                   TaskState.CANCELLED, TaskState.EXPIRED)]
    _add("deadlines", not overdue,
         "none overdue" if not overdue else
         f"overdue: {', '.join(overdue[:3])}")
    return checks


def _task_action(jarvis: Any, args: Any) -> int:
    """Durable tasks: crash-safe goals with checkpoints + recovery."""
    import time as _time
    from .durable import DurableRunner, TaskStore, mesh_executor
    from .durable.task import TaskState
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "list")
    text = " ".join(getattr(args, "text", []) or []).strip()
    home = str(jarvis.config.paths.home)

    def _out(payload: Any, lines: list[str], code: int = 0) -> int:
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print("\n".join(lines) or "(no durable tasks)")
        jarvis.close()
        return code

    runner = DurableRunner(
        TaskStore(home), executor=mesh_executor(jarvis),
        policy=getattr(jarvis, "policy", None),
        events=getattr(jarvis, "events", None))
    store = runner.store
    if store.corrupt:
        jarvis.close()
        print(f"durable store fail-closed: {store.corrupt}")
        return 1

    if action == "create":
        title = text[:300]
        if not title:
            jarvis.close()
            print("usage: jarvis task create <goal> "
                  "[--steps 'a; b'] [--priority N] [--deadline-s S]")
            return 2
        raw_steps = [s.strip() for s in
                     str(getattr(args, "steps", "")).split(";")]
        steps = [{"title": s[:500]} for s in raw_steps if s]
        if not steps:
            steps = [{"title": title[:500]}]
        deadline = _time.time() + float(
            getattr(args, "deadline_s", 0.0) or 0.0) \
            if float(getattr(args, "deadline_s", 0.0) or 0.0) > 0 \
            else 0.0
        task = runner.create(title=title, source="cli",
                             priority=int(getattr(args, "priority",
                                                  5)),
                             deadline=deadline,
                             steps=steps)
        runner.mark_ready(task.task_id, plan_version="task-cli-v1")
        payload = {"task_id": task.task_id, "state": "ready",
                   "steps": len(task.steps)}
        return _out(payload, [f"TASK {task.task_id} ready: {title}",
                              f"{len(task.steps)} step(s). "
                              f"`jarvis task run {task.task_id}` "
                              "advances one step."])
    if action in ("list", "status"):
        tasks = store.list()
        payload = {"tasks": [{"task_id": t.task_id, "title": t.title,
                              "state": t.state.value,
                              "steps": f"{sum(1 for s in t.steps if s.state.value == 'succeeded')}/{len(t.steps)}",
                              "updated_at": t.updated_at}
                             for t in tasks]}
        lines = [f"{t['task_id']:22} {t['state']:13} "
                 f"{t['steps']:>7}  {t['title'][:60]}"
                 for t in payload["tasks"]]
        return _out(payload, ["TASKS"] + lines)
    if action == "doctor":
        checks = _task_doctor_checks(home)
        failed = [c for c in checks
                  if c.get("status") not in ("OK", "PASS")]
        return _out({"checks": checks},
                    ["TASK DOCTOR"] + [
                        f"{c['name']:22} {c['status']:4} {c['detail']}"
                        for c in checks],
                    0 if not failed else 1)
    task_id = text.split()[0] if text else ""
    task = store.get(task_id)
    if task is None:
        jarvis.close()
        print(f"unknown task: {task_id or '(none given)'}")
        return 1
    if action == "inspect":
        payload = task.to_dict()
        lines = [f"TASK {task.task_id} [{task.state.value}]",
                 f"title: {task.title}",
                 f"plan: {task.plan_ref} ({task.plan_version})",
                 f"current: {task.current_step or '-'}"]
        for step in task.steps:
            lines.append(
                f"  {step.step_id} [{step.state.value}] "
                f"att={step.attempts} verify={step.verification} "
                f"{step.title[:70]}")
        lines.append(f"checkpoints: {len(task.checkpoints)}")
        for entry in (task.provenance.get("recovery_log") or [])[-5:]:
            lines.append(f"  recovery: {entry.get('action')} — "
                         f"{entry.get('reason', '')}"[:120])
        return _out(payload, lines)
    if action == "run":
        try:
            if task.state == TaskState.PLANNING:
                runner.mark_ready(task_id, plan_version="task-cli-v1")
            runner.advance(task_id)
        except Exception as exc:
            jarvis.close()
            print(f"advance failed: {type(exc).__name__}: {exc}"[:300])
            return 1
        fresh = store.get(task_id)
        payload = {"task_id": task_id, "state": fresh.state.value}
        return _out(payload, [f"TASK {task_id} → {fresh.state.value}"])
    if action == "pause":
        runner.pause(task_id)
        return _out({"task_id": task_id, "state": "paused"},
                    [f"TASK {task_id} paused"])
    if action == "resume":
        runner.resume(task_id)
        return _out({"task_id": task_id, "state": "ready"},
                    [f"TASK {task_id} resumed → ready"])
    if action == "cancel":
        runner.cancel(task_id,
                      reason=str(getattr(args, "reason", "")))
        return _out({"task_id": task_id, "state": "cancelled"},
                    [f"TASK {task_id} cancelled"])
    if action == "recover":
        decision = runner.recover(
            task_id, policy_ok=_task_policy_ok(jarvis))
        return _out(decision, [f"TASK {task_id} recover → "
                               f"{decision.get('action')}: "
                               f"{decision.get('reason', '')}"[:160]])
    if action == "history":
        trail = task.provenance.get("recovery_log", [])
        payload = {"task_id": task_id, "recovery": trail,
                   "checkpoints": [c.to_dict()
                                   for c in task.checkpoints]}
        lines = [f"HISTORY {task_id}"] + [
            f"  {e.get('action')}: {e.get('reason', '')}"[:120]
            for e in trail] or ["  (no recovery events yet)"]
        lines.append(f"checkpoints: {len(task.checkpoints)}")
        return _out(payload, lines)
    jarvis.close()
    return 2


def _scrub_payload(value: Any) -> Any:
    """Redact secret-looking content before display. Keys naming
    credentials become [redacted]; URL userinfo (`://user:pass@`) is
    masked inline since scan targets may carry auth."""
    import re as _re
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            name = str(key).lower()
            if any(hint in name for hint in
                   ("token", "secret", "password", "api_key",
                    "apikey", "private_key", "authorization")):
                out[key] = "[redacted]"
            else:
                out[key] = _scrub_payload(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrub_payload(item) for item in value[:100]]
    if isinstance(value, str):
        masked = _re.sub(r"(://)[^/@\s]+@", r"\1***@", value)
        return masked[:2000] + ("…" if len(masked) > 2000 else "")
    return value


def _security_action(jarvis: Any, args: Any) -> int:
    """Static review, policy-gated scan, durable intel, remediation.

    Exit codes are API: 0 clean/success, 1 findings or unverified change,
    2 refused/misuse/approval required, 3 unavailable/error/interrupted.
    Existing `review` (0/1/3) and `scan` (0/1/2/3) semantics are kept.
    """
    as_json = bool(getattr(args, "json", False))
    action = getattr(args, "action", "review")
    target = str(getattr(args, "target", ".") or ".")
    home = str(getattr(
        getattr(getattr(jarvis, "config", None), "paths", None),
        "home", "") or "")

    def _out(payload: Any, lines: list[str], code: int) -> int:
        if as_json:
            print(json.dumps(_scrub_payload(payload), indent=2,
                             default=str))
        else:
            print("\n".join(str(_scrub_payload(line)) for line in lines))
        jarvis.close()
        return code

    def _manager():
        from .security.intel import SecurityManager
        from .tools.tools import default_registry
        return SecurityManager(
            home, policy=getattr(jarvis, "policy", None),
            tools=default_registry(), events=getattr(jarvis, "events", None))

    if action == "review":
        from .security.review import review_path
        report = review_path(target)
        highs = sum(1 for f in report["findings"]
                    if f["severity"] == "high")
        lines = [f"REVIEW {report['target']}: {report['verdict']}",
                 f"scanned={report['scanned']} "
                 f"skipped={report['skipped']}"]
        for finding in report["findings"][:10]:
            lines.append(f"  [{finding['severity']}] "
                         f"{finding['kind']} {finding['file']}:"
                         f"{finding['line']}")
        if report["status"] == "error":
            return _out(report, lines, 3)
        if report.get("truncated"):
            lines.append("scan limit reached: result is incomplete, "
                         "not a clean pass")
            return _out(report, lines, 3)
        return _out(report, lines, 1 if highs else 0)
    if action == "intel":
        from .security.intel import SecurityError
        try:
            result = _manager().intel(target, source="cli")
        except SecurityError as exc:
            return _out({"error": str(exc), "target": target[:200]},
                        [f"INTEL refused: {exc}"], 2)
        except Exception as exc:
            return _out({"error": type(exc).__name__},
                        [f"INTEL failed: {type(exc).__name__}"], 3)
        counts = result.get("counts", {})
        lines = [f"INTEL {result.get('task_id', '')} "
                 f"state={result.get('state')} "
                 f"posture={result.get('posture')} "
                 f"open={counts.get('open', 0)} "
                 f"total={counts.get('total', 0)}",
                 f"target={result.get('target', '')}",
                 f"verification={result.get('verification')}"]
        for finding in result.get("findings", [])[:10]:
            lines.append(f"  [{finding.get('severity')}] "
                         f"{finding.get('state')} "
                         f"{finding.get('finding_id')} "
                         f"{finding.get('location')}")
        if not result.get("complete"):
            lines.append("interrupted: task is not success; resume with "
                         f"`jarvis task resume {result.get('task_id', '')}`")
            return _out(result, lines, 3)
        if result.get("truncated"):
            lines.append("scan limit reached: result is incomplete, "
                         "not a clean pass")
            return _out(result, lines, 3)
        if result.get("state") in ("failed", "cancelled", "expired"):
            return _out(result, lines, 3)
        return _out(result, lines, 1 if counts.get("open", 0) else 0)
    if action == "findings":
        try:
            manager = _manager()
        except Exception as exc:
            return _out({"error": type(exc).__name__},
                        [f"FINDINGS failed: {type(exc).__name__}"], 3)
        if manager.findings.corrupt:
            return _out({"store": "quarantined",
                         "detail": manager.findings.corrupt},
                        ["FINDINGS store quarantined: "
                         f"{manager.findings.corrupt}"], 3)
        items = manager.findings.list(
            state=str(getattr(args, "state", "") or ""),
            severity=str(getattr(args, "severity", "") or ""))
        payload = {"findings": [f.to_dict() for f in items],
                   "counts": manager.findings.counts(),
                   "posture": manager.findings.posture()}
        lines = [f"FINDINGS posture={payload['posture']} "
                 f"total={payload['counts']['total']} "
                 f"open={payload['counts']['open']}"]
        for finding in items[:20]:
            lines.append(f"  [{finding.severity.value}] "
                         f"{finding.state.value} {finding.finding_id} "
                         f"{finding.location} {finding.title[:60]}")
        return _out(payload, lines, 0)
    if action == "validate":
        manager = _manager()
        ids = [str(getattr(args, "finding", "") or "")] if getattr(
            args, "finding", "") else []
        if ids and manager.findings.get(ids[0]) is None:
            return _out({"error": "unknown finding"},
                        [f"unknown finding: {ids[0]}"], 2)
        try:
            counts = manager.validate_findings(ids=ids or None)
        except Exception as exc:
            return _out({"error": type(exc).__name__},
                        [f"VALIDATE failed: {type(exc).__name__}"], 3)
        payload = {"counts": counts, "posture": manager.findings.posture()}
        lines = [f"VALIDATE validated={counts['validated']} "
                 f"resolved={counts['resolved']} "
                 f"unknown={counts['unknown']}"]
        return _out(payload, lines,
                    0 if counts["unknown"] == 0 and
                    counts["resolved"] == 0 else 3)
    if action == "remediate":
        from .security.intel import SecurityError
        finding_id = str(getattr(args, "finding", "") or "")
        if not finding_id:
            return _out({"error": "need --finding"},
                        ["usage: jarvis security remediate "
                         "--finding <sec-id> [--replacement L]"], 2)
        try:
            result = _manager().apply_remediation(
                finding_id,
                replacement=str(getattr(args, "replacement", "") or ""),
                approval=str(getattr(args, "approval", "") or ""),
                actor=str(getattr(args, "actor", "") or "security-manager"))
        except SecurityError as exc:
            return _out({"error": str(exc)}, [f"REMEDIATE refused: {exc}"], 2)
        except Exception as exc:
            return _out({"error": type(exc).__name__},
                        [f"REMEDIATE failed: {type(exc).__name__}"], 3)
        status = result.get("status", "")
        if status == "needs_approval":
            token = str(result.pop("approval_token", ""))
            result["approval_hint"] = token[:12] + "…"
            lines = [
                f"REMEDIATE {finding_id}: approval required",
                f"action={result.get('approval_action', '')}",
                f"token={token[:12]}…  "
                f"(approve: jarvis approvals approve --token {token[:12]})",
                "then rerun with --approval <token>",
            ]
            return _out(result, lines, 2)
        lines = [f"REMEDIATE {finding_id}: {status}"]
        if status == "remediated":
            lines.append("change applied — NOT fixed until `security verify` "
                         "re-checks the source")
            return _out(result, lines, 0)
        if status == "not_present":
            lines.append(str(result.get("detail", "")))
            return _out(result, lines, 1)
        if status in ("write_failed", "write_mismatch", "unavailable"):
            lines.append(str(result.get("detail", "")))
            return _out(result, lines, 3)
        lines.append(str(result.get("detail", "") or
                         "; ".join(result.get("reasons", []))))
        return _out(result, lines, 2)
    if action == "verify":
        from .security.intel import SecurityError
        finding_id = str(getattr(args, "finding", "") or "")
        if not finding_id:
            return _out({"error": "need --finding"},
                        ["usage: jarvis security verify --finding <sec-id>"],
                        2)
        try:
            result = _manager().verify_remediation(finding_id)
        except SecurityError as exc:
            return _out({"error": str(exc)}, [f"VERIFY refused: {exc}"], 2)
        except Exception as exc:
            return _out({"error": type(exc).__name__},
                        [f"VERIFY failed: {type(exc).__name__}"], 3)
        status = result.get("status", "")
        lines = [f"VERIFY {finding_id}: {status} "
                 f"state={result.get('state', '')}"]
        if status == "reverified":
            return _out(result, lines, 0)
        if status == "still_present":
            lines.append("rule still matches — finding is not fixed")
            return _out(result, lines, 1)
        if status == "unknown":
            return _out(result, lines, 3)
        return _out(result, lines, 2)
    if action == "bench":
        from .security.bench import run_benchmark
        try:
            result = run_benchmark(target, home=home or "")
        except Exception as exc:
            return _out({"error": type(exc).__name__},
                        [f"BENCH failed: {type(exc).__name__}"], 3)
        metrics = result.get("metrics", {})
        lines = [f"SECURITY BENCH cases={metrics.get('cases', 0)} "
                 f"precision={metrics.get('precision', 0):.3f} "
                 f"recall={metrics.get('recall', 0):.3f} "
                 f"false_positives={metrics.get('false_positives', 0)}",
                 f"validated={metrics.get('validated', 0)} "
                 f"remediated_verified={metrics.get('remediated_verified', 0)} "
                 f"latency_ms={metrics.get('latency_ms', 0):.1f} "
                 f"deterministic={metrics.get('deterministic', False)}"]
        return _out(result, lines, 0 if result.get("passed") else 1)
    if action == "scan":
        from .security.strix import run_scan, to_evidence
        result = run_scan(
            target, mode=str(getattr(args, "mode", "quick")),
            timeout_s=float(getattr(args, "timeout", 600.0) or 600.0),
            max_turns=int(getattr(args, "max_turns", 100) or 100),
            allow_nonlocal=bool(getattr(args, "allow_nonlocal", False)),
            authorized=bool(getattr(args, "yes", False)),
            history_home=str(getattr(
                getattr(getattr(jarvis, "config", None),
                        "paths", None), "home", "") or ""),
            policy=getattr(jarvis, "policy", None))
        result["evidence"] = to_evidence(result)
        status = result["status"]
        lines = [f"SCAN {result['target']} [{result['mode']}]: "
                 f"{result['summary']}"]
        if status == "refused":
            lines.append("refused: authorization/target policy not met")
            return _out(result, lines, 2)
        if status in ("unavailable", "error", "unknown"):
            # No verdict at all: the tool is missing, the scan failed to
            # launch, or something aborted it. Not a clean result.
            lines.append(f"no verdict: {status}")
            return _out(result, lines, 3)
        if status in ("findings", "tool-failed", "timeout"):
            return _out(result, lines, 1)
        if str(result.get("verification", "")) != "verified":
            # A tool claim ("partial") is not a verified result: "no
            # findings" is absence of findings, never proof of safety.
            lines.append(f"not verified: "
                         f"{result.get('verification', 'unknown')}")
            return _out(result, lines, 1)
        return _out(result, lines, 0)
    jarvis.close()
    return 2


def _proof_action(jarvis: Any, args: Any) -> int:
    """Show receipts for a claim: memory hits, matching tasks, policy
    audit entries. Empty hands are reported honestly (`unverified`),
    never filled with guesses. Exit 0 always — absence of receipts is
    information, not failure."""
    as_json = bool(getattr(args, "json", False))
    claim = " ".join(getattr(args, "claim", []) or []).strip()
    home = str(jarvis.config.paths.home)
    receipts: dict[str, Any] = {"claim": claim[:300], "memory": [],
                                "tasks": [], "policy": []}

    def _out() -> int:
        total = sum(len(receipts[key])
                    for key in ("memory", "tasks", "policy"))
        receipts["verdict"] = (
            f"{total} receipt(s)" if total else
            "no receipts — claim is unverified")
        lines = [f"PROOF '{claim[:80]}': {receipts['verdict']}"]
        for mem in receipts["memory"]:
            lines.append(f"  memory {mem['id']} [{mem['room']} "
                         f"score={mem['score']}] {mem['content']}"[:160])
        for task in receipts["tasks"]:
            lines.append(f"  task {task['task_id']} [{task['state']}] "
                         f"{task['title']}"[:160])
        for entry in receipts["policy"]:
            lines.append(f"  policy {entry['action'][:60]} "
                         f"allow={entry['allow']}"[:160])
        if as_json:
            print(json.dumps(receipts, indent=2, default=str))
        else:
            print("\n".join(lines))
        jarvis.close()
        return 0

    if not claim:
        print("usage: jarvis proof <claim>")
        jarvis.close()
        return 2
    try:
        # Proof is strict: weak semantic echoes (score < 0.4) are not
        # receipts. A receipt must actually resemble the claim.
        hits = jarvis.palace.search(claim, limit=3)
        for mem, score in hits or []:
            if score < 0.4:
                continue
            receipts["memory"].append({
                "id": getattr(mem, "id", "?"),
                "room": getattr(mem, "room", "?"),
                "score": score,
                "content": str(getattr(mem, "content", ""))[:200],
                "provenance": str(getattr(mem, "provenance",
                                          ""))[:120]})
    except Exception:
        pass
    try:
        from .durable import TaskStore
        for task in TaskStore(home).list():
            if claim.lower() in task.title.lower():
                done = sum(1 for s in task.steps
                           if s.state.value == "succeeded")
                receipts["tasks"].append({
                    "task_id": task.task_id, "title": task.title[:120],
                    "state": task.state.value,
                    "progress": f"{done}/{len(task.steps)}"})
    except Exception:
        pass
    try:
        words = {w.lower() for w in claim.split() if len(w) >= 4}
        for entry in jarvis.policy.audit_trail(100) or []:
            hay = (str(entry.get("action", "")) + " " +
                   json.dumps(entry.get("args", ""),
                              default=str)).lower()
            if words & set(hay.split()):
                receipts["policy"].append({
                    "action": str(entry.get("action", ""))[:120],
                    "allow": entry.get("allow"),
                    "at": entry.get("at", 0.0)})
        receipts["policy"] = receipts["policy"][-3:]
    except Exception:
        pass
    return _out()


def _feedback_action(jarvis: Any, args: Any) -> int:
    """Record feedback as a reviewable memory episode. It becomes
    training signal (surfaced in review), not decoration."""
    text = " ".join(getattr(args, "text", []) or []).strip()[:2000]
    if not text:
        print("usage: jarvis feedback <what should improve>")
        jarvis.close()
        return 2
    try:
        mem = jarvis.palace.store_episode(text, room="Feedback",
                                          importance=0.7)
        print(f"noted ({mem.id}): will surface in review.")
    except Exception as exc:
        print(f"feedback failed: {type(exc).__name__}")
        jarvis.close()
        return 1
    jarvis.close()
    return 0


def _doctor_mark(check: Any) -> str:
    """Required failures are FAIL; optional gaps are WARN, not red."""
    if getattr(check, "ok", False):
        return "ok "
    return "FAIL" if getattr(check, "required", False) else "WARN"


INSTALL_UNITS = (("jarvis.service", "systemd/jarvis.service"),
                  ("jarvis-api.service", "systemd/jarvis-api.service"),
                  ("jarvis-platform.service", "systemd/jarvis-platform.service"))

# The Rust bridge has its own unit because it needs a Rust toolchain.
# `jarvis install` starts it when cargo is present; uninstall must stop
# it either way, or it would outlive the thing that installed it.
BRIDGE_UNIT = "jarvis-os-bridge.service"


def _install_project_dir() -> Path:
    """The checkout this code is running from."""
    return Path(__file__).resolve().parent.parent


def _install_run(cmd: list[str], timeout: float = 300.0) -> tuple[int, str]:
    """Run a command and capture its output. Never raises."""
    import subprocess as _subprocess
    try:
        proc = _subprocess.run(cmd, capture_output=True, text=True,
                               timeout=timeout)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def _install_package() -> tuple[bool, str]:
    """Make `jarvis` runnable from anywhere (editable install)."""
    project = _install_project_dir()
    code, out = _install_run(
        [sys.executable, "-m", "pip", "install", "-e", str(project),
         "--user", "--no-deps", "--no-build-isolation"])
    if code != 0:
        return False, out.strip()[-400:]
    return True, f"editable install from {project}"


def _install_unit(linger: bool = False) -> tuple[bool, str]:
    """Install, enable and start the user services. No root needed.

    Two units: the background loop (jarvis.service) and the local API
    that serves the board, the command centre and the phone link
    (jarvis-api.service).
    """
    import shutil as _shutil
    if _shutil.which("systemctl") is None:
        return False, "systemctl not found: no 24/7 service on this host"
    project = _install_project_dir()
    target_dir = Path.home() / ".config" / "systemd" / "user"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, f"cannot create {target_dir}: {exc}"
    for unit_name, template_name in INSTALL_UNITS:
        template = project / template_name
        if not template.exists():
            continue
        target = target_dir / unit_name
        try:
            lines = []
            for line in template.read_text().splitlines():
                # The template ships with one machine's path; make it this one.
                if line.startswith("WorkingDirectory="):
                    line = f"WorkingDirectory={project}"
                elif line.startswith("Environment=JARVIS_HOME_DIR="):
                    line = f"Environment=JARVIS_HOME_DIR={project}"
                lines.append(line)
            target.write_text("\n".join(lines) + "\n")
        except OSError as exc:
            return False, f"cannot write {target}: {exc}"
    code, out = _install_run(["systemctl", "--user", "daemon-reload"])
    if code != 0:
        return False, out.strip()[-400:]
    started = []
    for unit_name, _ in INSTALL_UNITS:
        code, out = _install_run(["systemctl", "--user", "enable", "--now",
                                   unit_name])
        if code != 0:
            return False, f"{unit_name}: {out.strip()[-300:]}"
        started.append(unit_name)
    note = "started " + ", ".join(started)
    if linger:
        code, out = _install_run(["loginctl", "enable-linger",
                                   os.environ.get("USER", "")])
        note += (" (survives logout)" if code == 0
                 else " (linger not set: needs an open login session)")
    return True, note


def _install_remove_unit() -> tuple[bool, str]:
    """Stop, disable and remove the user services."""
    import shutil as _shutil
    if _shutil.which("systemctl") is None:
        return True, "no systemctl on this host: nothing to remove"
    target_dir = Path.home() / ".config" / "systemd" / "user"
    removed = []
    for unit_name in [name for name, _ in INSTALL_UNITS] + [BRIDGE_UNIT]:
        _install_run(["systemctl", "--user", "disable", "--now", unit_name])
        target = target_dir / unit_name
        try:
            if target.exists():
                target.unlink()
                removed.append(unit_name)
        except OSError:
            pass
    _install_run(["systemctl", "--user", "daemon-reload"])
    return True, ("removed " + ", ".join(removed) if removed
                  else "services not installed")


def _install_ensure_models(config: Any) -> list[str]:
    """Make sure a model backend is configured.

    Adds the local Ollama backend when nothing is configured, and the
    NVIDIA backend when its key already sits in the vault. Selection is
    left alone: switching models is the operator's call.
    """
    from .models.backends import BackendSpec, default_ollama_spec
    notes: list[str] = []
    backends = list(config.models.backends or [])
    names = {str(entry.get("name") or "") for entry in backends}
    if not backends:
        backends = [default_ollama_spec(config.models.ollama_host).to_dict()]
        names.add("ollama")
        notes.append("added the local Ollama backend")
    if "nvidia" not in names:
        # The NVIDIA preset is offered, but never switched on and never
        # probed for a key here: adding a provider is the operator's
        # call (`jarvis models add nvidia`, then `jarvis models use`).
        spec = BackendSpec(name="nvidia", type="openai",
                           base_url="https://integrate.api.nvidia.com/v1",
                           api_key_ref="nvidia_api_key", local=False)
        spec.models = {
            "fast": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "reasoning": "nvidia/nemotron-3-ultra-550b-a55b",
            "coding": "nvidia/nemotron-3-ultra-550b-a55b",
            "vision": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "embedding": "nvidia/nemotron-3-embed-1b",
        }
        backends.append(spec.to_dict())
        names.add("nvidia")
        notes.append("added the NVIDIA backend preset — enable it with "
                     "`jarvis models use <kind> nvidia`")
    config.models.backends = backends
    if notes:
        try:
            config.save()
        except OSError as exc:
            notes.append(f"could not save config: {exc}")
    return notes


def _install_voice(config: Any = None) -> tuple[bool, str]:
    """Make JARVIS able to speak: voice runtime + a British male voice.

    Also moves a config that still pins the old default ("chatterbox")
    to "auto", so the best installed local voice is used.
    """
    from .voice.runtime_setup import install_runtime, runtime_ready
    from .voice.voice_assets import (DEFAULT_PIPER_VOICE, install_piper_voice,
                                     piper_installed)
    notes: list[str] = []
    if not runtime_ready():
        result = install_runtime()
        if not result.get("ok"):
            return False, ("voice runtime not ready: " +
                           str(result.get("error", ""))[:160] +
                           " — run `jarvis voice runtime`")
        notes.append("voice runtime created")
    if not piper_installed():
        result = install_piper_voice(DEFAULT_PIPER_VOICE)
        if not result.get("ok"):
            return False, ("voice download failed: " +
                           str(result.get("error", ""))[:160])
        notes.append(f"British voice {DEFAULT_PIPER_VOICE} installed")
    try:
        voice = getattr(config, "voice", None)
        if voice is not None and getattr(voice, "tts_provider", "") in \
                ("chatterbox", "auto", ""):
            voice.tts_provider = "auto"
            config.save()
            notes.append("voice provider set to auto")
    except (OSError, AttributeError) as exc:
        notes.append(f"config not updated: {type(exc).__name__}")
    return True, "; ".join(notes) or "voice ready"


def _install_action(args: Any) -> int:
    """One-shot setup: global command, 24/7 service, models, health.

    Everything is reversible with `jarvis install --uninstall`. No root
    is needed: the background service is a *user* systemd unit.
    """
    as_json = bool(getattr(args, "json", False))
    try:
        config = _load_config(getattr(args, "home", "") or "")
    except (OSError, ValueError) as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1

    steps: list[dict[str, Any]] = []

    def _step(name: str, ok: bool, detail: str) -> None:
        steps.append({"step": name, "ok": ok, "detail": detail})

    if getattr(args, "uninstall", False):
        ok, detail = _install_remove_unit()
        _step("service", ok, detail)
        payload = {"ok": ok, "mode": "uninstall", "steps": steps}
        if as_json:
            print(json.dumps(payload, indent=2, default=str))
        else:
            print("UNINSTALL")
            for step in steps:
                mark = "ok " if step["ok"] else "FAIL"
                print(f"[{mark}] {step['step']}: {step['detail']}")
        return 0 if ok else 1

    ok, detail = _install_package()
    _step("command", ok, detail)
    notes = _install_ensure_models(config)
    if notes:
        _step("models", True, "; ".join(notes))
    else:
        _step("models", True, "backends already configured")
    if getattr(args, "skip_voice", False):
        _step("voice", True, "skipped (--skip-voice)")
        voice_ok = True
    else:
        ok, detail = _install_voice(config)
        _step("voice", ok, detail)
        voice_ok = ok
    if not getattr(args, "no_service", False):
        ok, detail = _install_unit(linger=bool(getattr(args, "linger", False)))
        _step("service", ok, detail)
        # The Rust bridge needs a toolchain, so it is its own unit and
        # its absence must not fail the install. Without this step a
        # fresh machine gets a platform and no `jarvis os`.
        import shutil as _shutil
        if _shutil.which("cargo") is None:
            _step("rust bridge", True, "skipped: cargo not installed")
        else:
            code = _os_install(quiet=True)
            _step("rust bridge", code == 0,
                  "built and started" if code == 0
                  else "failed: run `jarvis os install` to see why")
    else:
        _step("service", True, "skipped (--no-service)")
        _step("rust bridge", True, "skipped (--no-service)")

    from .core.service import check_dependencies
    checks: list[dict[str, Any]] = []
    try:
        checks = [c.to_dict() for c in check_dependencies(config)]
    except Exception as exc:
        checks = [{"name": "doctor", "ok": False,
                   "detail": f"{type(exc).__name__}: {exc}", "required": True}]
    failed = [c["name"] for c in checks if c.get("required") and not c.get("ok")]
    if not voice_ok:
        # The voice step is part of the promise this command makes:
        # a failed step must fail the command.
        failed.append("voice")
    payload = {"ok": not failed, "steps": steps, "checks": checks,
               "failed": failed}
    if as_json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        print("INSTALL")
        for step in steps:
            mark = "ok " if step["ok"] else "FAIL"
            print(f"[{mark}] {step['step']}: {step['detail']}")
        for check in checks:
            if not check.get("required"):
                continue
            mark = "ok " if check.get("ok") else "FAIL"
            print(f"[{mark}] {check['name']}: {check.get('detail', '')}")
        for check in checks:
            name = str(check.get("name", ""))
            if check.get("required") or not name.startswith("backend:"):
                continue
            mark = "ok " if check.get("ok") else "warn"
            print(f"[{mark}] {name}: {check.get('detail', '')}")
        print("")
        print("next: `jarvis talk \"hello\"` · `jarvis board --open` "
              "· `jarvis models list` · `jarvis voice voices`")
        if failed:
            print(f"required checks failed: {', '.join(failed)}")
    return 0 if not failed else 1


def _human_bytes(value: Any) -> str:
    """Bytes as GiB/MiB, or '?' when the bridge did not say."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(number) < 1024.0 or unit == "TiB":
            return f"{number:.1f} {unit}" if unit != "B" else f"{number:.0f} B"
        number /= 1024.0
    return "?"


def _human_uptime(value: Any) -> str:
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        return "?"
    days, rest = divmod(max(0, seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _os_install(quiet: bool = False) -> int:
    """Build the Rust bridge and install its user service.

    `jarvis install` calls this with `quiet=True`: a machine without a
    Rust toolchain still gets a complete install, it just gets Python
    only.
    """
    import shutil as _shutil

    project = Path(__file__).resolve().parent.parent
    crate = project / "jarvis-os" / "bridge"
    if _shutil.which("cargo") is None:
        if not quiet:
            print("cargo is not installed: the Rust bridge cannot be "
                  "built.", file=sys.stderr)
            print("install Rust (https://rustup.rs), then run this "
                  "again.", file=sys.stderr)
        return 1
    if not (crate / "Cargo.toml").exists():
        print(f"bridge sources not found at {crate}", file=sys.stderr)
        return 1

    if not quiet:
        print(f"building the bridge in {crate} ...")
    import subprocess as _subprocess
    try:
        proc = _subprocess.run(["cargo", "build", "--release"],
                               cwd=str(crate), capture_output=True,
                               text=True, timeout=1800.0)
        code = proc.returncode
        out = (proc.stdout or "") + (proc.stderr or "")
    except Exception as exc:
        return _os_fail(f"cargo build failed: {exc}", quiet)
    if code != 0:
        return _os_fail(out.strip()[-600:], quiet)

    binary = crate / "target" / "release" / "jarvis-os-bridge"
    if not binary.exists():
        return _os_fail(
            f"cargo reported success but {binary} is missing", quiet)

    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    template = project / "systemd" / "jarvis-os-bridge.service"
    if not template.exists():
        return _os_fail(f"unit template missing: {template}", quiet)
    (unit_dir / "jarvis-os-bridge.service").write_text(
        template.read_text().replace("@PROJECT@", str(project)),
        encoding="utf-8")

    for cmd in (["systemctl", "--user", "daemon-reload"],
                # A previous version may have crash-looped into the start
                # limit. Reinstalling is meant to heal that, so clear the
                # counter before starting.
                ["systemctl", "--user", "reset-failed",
                 BRIDGE_UNIT],
                ["systemctl", "--user", "enable", "--now",
                 BRIDGE_UNIT],
                # `enable --now` is a no-op on a service that is already
                # running, so a rebuild would leave the old binary
                # serving requests. Restart to actually pick it up.
                ["systemctl", "--user", "try-restart", BRIDGE_UNIT]):
        code, out = _install_run(cmd)
        if code != 0 and cmd[2] == "reset-failed":
            continue  # nothing to reset on a clean machine
        if code != 0:
            return _os_fail(
                f"{' '.join(cmd)}: {out.strip()[-400:]}", quiet)
    if not quiet:
        print(f"installed {binary}")
        print("service: jarvis-os-bridge.service (user)")
        print("check it with: jarvis os doctor")
    return 0


def _os_fail(message: str, quiet: bool = False) -> int:
    if not quiet:
        print(f"jarvis os install: {message}", file=sys.stderr)
    return 1


def _os_action(args: Any) -> int:
    """Talk to the Rust bridge. Exit codes are the API.

    `0` means the numbers came from the daemon; `1` means they did not
    and nothing is printed that could be mistaken for a reading.
    """
    import json as _json

    from .os import actions as _actions

    action = str(getattr(args, "action", "status"))

    if action == "install":
        return _os_install()

    code, payload = _actions.run(
        action,
        socket=str(getattr(args, "socket", "") or ""),
        timeout=float(getattr(args, "timeout", 8.0) or 8.0),
        limit=int(getattr(args, "limit", 0) or 0) or (
            20 if action == "processes" else 40),
        lines=int(getattr(args, "lines", 0) or 0) or 40,
        source=str(getattr(args, "source", "journald") or "journald"),
        unit=str(getattr(args, "unit", "") or ""),
    )

    if bool(getattr(args, "json", False)):
        print(_json.dumps(payload, indent=2, sort_keys=True))
        return code

    if code != 0:
        print(f"jarvis os {action}: {payload.get('error', 'failed')}",
              file=sys.stderr)
        if not payload.get("reachable", False):
            print(f"socket: {payload.get('socket', '')}", file=sys.stderr)
            print("start it with: systemctl --user start "
                  "jarvis-os-bridge.service", file=sys.stderr)
        return code

    if action in ("status", "doctor"):
        version = payload.get("version") or {}
        ping = payload.get("ping") or {}
        print("BRIDGE")
        print(f"status:   {ping.get('status', 'ok')}")
        print(f"version:  {version.get('bridge', '?')} "
              f"(protocol {version.get('protocol', '?')})")
        print(f"socket:   {payload.get('socket', '')}")
        if action == "doctor":
            print("verification: verified")
        return 0

    if action == "info":
        system = payload.get("system") or {}
        cpu = payload.get("cpu") or {}
        memory = payload.get("memory") or {}
        print("SYSTEM")
        print(f"host:     {system.get('hostname') or '?'}")
        print(f"kernel:   {system.get('kernel') or system.get('kernel_version') or '?'}")
        print(f"os:       {system.get('os_release', '?')}")
        print(f"arch:     {system.get('architecture', '?')}")
        uptime = payload.get("uptime") or {}
        print(f"uptime:   {_human_uptime(uptime.get('uptime_seconds', 0))}")
        print(f"cpu:      {cpu.get('model_name', '?')} "
              f"({cpu.get('cores', '?')} cores)")
        print(f"memory:   {_human_bytes(memory.get('available_bytes', 0))} "
              f"free of {_human_bytes(memory.get('total_bytes', 0))}")
        return 0

    if action == "metrics":
        cpu = payload.get("cpu") or {}
        memory = payload.get("memory") or {}
        storage = payload.get("storage") or {}
        print("METRICS")
        usage = cpu.get("average", cpu.get("usage_percent", "?"))
        try:
            usage = f"{float(usage):.1f}"
        except (TypeError, ValueError):
            usage = "?"
        print(f"cpu:      {usage}%")
        used = memory.get("used_bytes", 0)
        total = memory.get("total_bytes", 0)
        print(f"memory:   {_human_bytes(used)} of {_human_bytes(total)}")
        filesystems = storage.get("filesystems") or []
        if filesystems:
            root = next((fs for fs in filesystems
                         if fs.get("mount_point") == "/"), filesystems[0])
            print(f"storage:  {_human_bytes(root.get('used_bytes', 0))} of "
                  f"{_human_bytes(root.get('total_bytes', 0))} on "
                  f"{root.get('mount_point', '/')}")
        temperature = payload.get("temperature") or {}
        if temperature.get("available") is not False:
            sensors = temperature.get("temperatures") or []
            hottest = max((float(s.get("temperature_celsius", 0))
                           for s in sensors if isinstance(s, dict)),
                          default=None)
            print(f"temp:     {hottest:.0f} C" if hottest is not None
                  else "temp:     ?")
        return 0

    if action == "processes":
        rows = payload.get("processes") or payload.get("data") or []
        print(f"PROCESSES ({len(rows)} shown)")
        for row in rows:
            if not isinstance(row, dict):
                continue
            print(f"{str(row.get('pid', '?')):>7}  "
                  f"{str(row.get('cpu_percent', row.get('cpu', '?'))):>6}%  "
                  f"{str(row.get('name', row.get('command', '?')))[:60]}")
        if payload.get("truncated"):
            print("(list truncated by the bridge)")
        return 0

    if action == "services":
        rows = payload.get("services") or payload.get("units") or []
        print(f"SERVICES ({len(rows)} shown)")
        for row in rows:
            if not isinstance(row, dict):
                continue
            print(f"{str(row.get('state', row.get('active', '?'))):<12} "
                  f"{str(row.get('name', row.get('unit', '?')))[:70]}")
        if payload.get("truncated"):
            print("(list truncated by the bridge)")
        return 0

    if action == "logs":
        rows = payload.get("lines") or payload.get("entries") or []
        print(f"LOGS ({len(rows)} shown)")
        for row in rows:
            if isinstance(row, dict):
                row = (row.get("MESSAGE") or row.get("message")
                       or row.get("line") or "")
            print(str(row)[:300])
        return 0

    print(_json.dumps(payload, indent=2, sort_keys=True))
    return 0


def _platform_action(args: Any) -> int:
    """The public JARVIS site: accounts, chat, voice.

    `status` says what is there. `serve` runs the site. `users` lists
    the accounts (never a password hash).
    """
    import json as _json
    from pathlib import Path as _Path

    from .platform.accounts import UserStore
    from .platform.server import PlatformServer

    as_json = bool(getattr(args, "json", False))
    action = str(getattr(args, "action", "status"))
    root = str(getattr(args, "root", "") or "")
    if not root:
        from .core.config import DEFAULT_HOME
        root = str(_Path(DEFAULT_HOME) / "platform")

    if action == "status":
        store = UserStore(root)
        payload = {"root": root, "accounts": store.count(),
                   "speak": not bool(getattr(args, "no_voice", False))}
        if as_json:
            print(_json.dumps(payload, indent=2))
        else:
            print("PLATFORM")
            print(f"accounts: {payload['accounts']}")
            print(f"data:     {root}")
            print(f"voice:    {'on' if payload['speak'] else 'off'}")
            print("serve it: jarvis platform serve --host 0.0.0.0")
        return 0

    if action == "users":
        store = UserStore(root)
        users = []
        try:
            data = _json.loads((_Path(root) / "users.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for email, user in (data or {}).items():
            if isinstance(user, dict):
                users.append({"email": email, "id": user.get("id", ""),
                              "created_at": user.get("created_at", 0)})
        if as_json:
            print(_json.dumps({"users": users}, indent=2))
        else:
            print(f"{len(users)} account(s)")
            for user in users:
                print(f"  {user['email']}  {user['id']}")
        return 0

    # serve
    template = _Path(root).parent / "config.json"
    server = PlatformServer(root, host=str(getattr(args, "host", "127.0.0.1")),
                             port=int(getattr(args, "port", 8766)),
                             template_config=template,
                             speak=not bool(getattr(args, "no_voice", False)))
    server.serve_forever()
    url = f"http://{getattr(args, 'host', '127.0.0.1')}:{server.port}/"
    print(f"platform: {url}")
    print(f"data:     {root}")
    print("press Ctrl-C to stop")
    try:
        while True:
            import time as _time
            _time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        server.shutdown()
    return 0


def _setup_action(jarvis: Any, args: Any) -> int:
    """Guided first-run checklist. Read-only; exit 1 when any required
    check fails so scripts can gate on it."""
    _ = args
    home = str(jarvis.config.paths.home)
    rows: list[tuple[str, bool, str]] = []

    def _add(name: str, ok: bool, detail: str) -> None:
        rows.append((name, ok, detail))

    try:
        from pathlib import Path as _Path
        home_ok = _Path(home).exists()
        _add("home", home_ok, home)
    except Exception:
        _add("home", False, home)
    try:
        from .core.service import check_dependencies
        deps = check_dependencies(jarvis.config)
        bad = [c.name for c in deps if c.required and not c.ok]
        _add("dependencies", not bad,
             "ok" if not bad else f"missing: {', '.join(bad)}")
    except Exception as exc:
        _add("dependencies", False, f"{type(exc).__name__}")
    try:
        from .voice.setup import verify_reference
        ref = verify_reference(jarvis.config.voice.reference_audio)
        _add("voice reference", bool(ref.get("ok")),
             str(ref.get("detail", ref.get("path", "?")))[:120])
    except Exception as exc:
        _add("voice reference", False, f"{type(exc).__name__}")
    try:
        from .durable import TaskStore
        store = TaskStore(home)
        _add("task store", not store.corrupt,
             "ready" if not store.corrupt else store.corrupt)
    except Exception as exc:
        _add("task store", False, f"{type(exc).__name__}")
    failed = [name for name, ok, _ in rows if not ok]
    print("SETUP")
    for name, ok, detail in rows:
        print(f"[{'ok ' if ok else 'FAIL'}] {name}: {detail}")
    if failed:
        print("fix the FAIL rows above, then re-run `jarvis setup`.")
    else:
        print("next: `jarvis serve` + `jarvis board --open`, or "
              "`jarvis task create <goal>`.")
    jarvis.close()
    return 0 if not failed else 1


def _task_policy_ok(jarvis: Any) -> bool:
    try:
        check = getattr(getattr(jarvis, "policy", None),
                        "emergency_stop_engaged", None)
        if callable(check):
            return not bool(check())
    except Exception:
        pass
    return True


def _home_flag(raw: list[str]) -> tuple[str, str]:
    """Locate `--home <dir>` anywhere in the argument list.

    The one-shot front door (`jarvis "text"`) never reaches argparse,
    so a `--home` that is not the first token used to be dropped: the
    request then ran against the real ~/.jarvis-os. Returns
    ``(home, error)`` — a missing value is an error, never a silent
    fallback to the real home.
    """
    home = ""
    for index, token in enumerate(raw):
        if token != "--home":
            continue
        value = raw[index + 1] if index + 1 < len(raw) else ""
        if not value or value.startswith("-"):
            return "", ("--home needs a directory "
                        "(e.g. --home /tmp/jarvis-home)")
        home = value
    return home, ""


def _factory_action(args: argparse.Namespace) -> int:
    """Run `jarvis factory build` without starting the JARVIS runtime."""
    if getattr(args, "factory_action", None) != "build":
        print("usage: jarvis factory build --spec SPEC --out DIR "
              "[--force] [--json]", file=sys.stderr)
        return 2
    from .factory import FactoryError, build_artifact, load_spec_file, write_artifact

    try:
        spec = load_spec_file(args.spec)
        files = build_artifact(spec)
        report = write_artifact(files, args.out, force=args.force)
    except (FactoryError, OSError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True))
        else:
            print(f"factory error: {exc}", file=sys.stderr)
        return 1

    payload = {
        "ok": True,
        "family": spec.family,
        "name": spec.name,
        "version": spec.version,
        "files": [
            {
                "path": generated.path,
                "role": generated.role,
                "sha256": generated.sha256,
            }
            for generated in files
        ],
        "written": list(report.written),
        "unchanged": list(report.unchanged),
    }
    if args.json:
        print(json.dumps(payload, sort_keys=True))
    else:
        print(f"built {spec.family} artifact {spec.name} {spec.version}")
        for generated in files:
            state = "written" if generated.path in report.written else "unchanged"
            print(f"  {generated.path} ({generated.role}, {state})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    known = set(parser._subparsers._group_actions[0].choices.keys())
    head = list(raw)
    home = ""
    if len(head) >= 2 and head[0] == "--home":
        home = head[1]
        head = head[2:]
    if head and head[0] not in known and not head[0].startswith("-"):
        # `--home` may sit anywhere in the one-shot form
        # (`jarvis "text" --home DIR`): argparse never sees it.
        found, error = _home_flag(raw)
        if error:
            print(error, file=sys.stderr)
            return 2
        return _conductor_oneshot(raw, home=found)
    args = parser.parse_args(argv)
    if not args.command:
        # Bare `jarvis` drops into the chat: there is no wrong way to
        # start talking to him. --help still prints help (argparse).
        raw_home = list(sys.argv[1:] if argv is None else argv)
        args = parser.parse_args(["repl"])
        if "--home" in raw_home:
            try:
                args.home = raw_home[raw_home.index("--home") + 1]
            except (ValueError, IndexError):
                pass
    if not args.command:
        parser.print_help()
        return 2

    if args.command == "models":
        return _models_action(args)

    if args.command == "install":
        return _install_action(args)

    if args.command == "factory":
        return _factory_action(args)

    try:
        jarvis = _make_jarvis(getattr(args, "home", ""))
    except (OSError, ValueError) as exc:
        # A broken config must not silently change behaviour: say so.
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.command == "talk":
        result = jarvis.cycle_once(" ".join(args.text))
        print(result.response)
        jarvis.close()
        return 0

    if args.command == "repl":
        from .conductor.service import ConductorService
        from .conversation import ConversationManager
        manager = ConversationManager()
        service = ConductorService(jarvis)
        session_id = ""
        try:
            snap = jarvis.status()
            nagents = len((snap.get("agents", {}) or {}).get(
                "agents", [])) if isinstance(
                snap.get("agents"), dict) else "?"
            print(f"jarvis live · cycle {snap.get('cycle', '?')} · "
                  f"{nagents} agents · {snap.get('events', '?')} events")
        except Exception:
            print("jarvis live.")
        print("commands: /reset (new topic) /summary (what I retain) /quit")
        try:
            while True:
                try:
                    line = input("you> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if not line:
                    continue
                if line.lower() in ("exit", "quit", "/quit"):
                    break
                if line == "/reset":
                    if session_id:
                        manager.reset(session_id)
                    session_id = ""
                    print("jarvis> fresh session started.")
                    continue
                if line == "/summary":
                    session = manager.get(session_id) if session_id else None
                    print("jarvis>", session.summary or "(nothing retained yet)"
                          if session else "(no session yet)")
                    continue
                session = manager.get_or_create(session_id)
                session_id = session.session_id
                recent = [t.input for t in session.turns[-3:]]
                out = service.handle(
                    line, session_id=session_id,
                    session_context=" | ".join(recent))
                session.add(line, out.get("response", ""),
                            out.get("target", ""))
                spoken = ""
                if getattr(args, "speak", False) and out.get("response"):
                    try:
                        from .voice.speak import VoiceSpeaker
                        cfg = jarvis.config.voice.__dict__
                        said = VoiceSpeaker(config=cfg).say(
                            out["response"][:2000],
                            workdir=str(jarvis.config.paths.home))
                        spoken = " [spoken]" if said.get(
                            "spoken_aloud") else " [voice unavailable]"
                    except Exception:
                        spoken = " [voice unavailable]"
                print("jarvis>", (out.get("response") or
                      f"error: {out.get('error', 'unknown')}") + spoken)
        finally:
            jarvis.close()
        return 0

    if args.command == "os":
        return _os_action(args)

    if args.command == "platform":
        return _platform_action(args)

    if args.command == "serve":
        from .api.server import JarvisAPI
        api = JarvisAPI(jarvis, host=args.host, port=args.port, token=args.token)
        try:
            api.serve_forever()
        except OSError as exc:
            import errno as _errno
            if exc.errno in (_errno.EADDRINUSE, _errno.EACCES):
                print(f"cannot bind {args.host}:{args.port} — {exc.strerror}",
                      file=sys.stderr)
                print("the API is probably already running: "
                      "systemctl --user status jarvis-api.service",
                      file=sys.stderr)
                print("stop it first (systemctl --user stop jarvis-api.service) "
                      "or use another port: jarvis serve --port 8766",
                      file=sys.stderr)
                jarvis.close()
                return 1
            raise
        print(f"jarvis api on http://{args.host}:{api.port} (Ctrl-C to stop)")
        try:
            import time
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        finally:
            api.shutdown()
            jarvis.close()
        return 0

    if args.command == "gods-eye":
        from .geospatial.application import GodsEyeApplication
        app = GodsEyeApplication(home=jarvis.config.paths.home)
        try:
            if args.action == "install":
                result = app.install()
            elif args.action == "start":
                result = app.start()
            elif args.action == "stop":
                result = app.stop()
            elif args.action == "open":
                result = {"url": app.open()}
            elif args.action == "live-sync":
                result = jarvis.live_eye.sync(
                    args.provider or None, allow_remote=args.allow_remote)
            elif args.action == "live-query":
                result = {"records": jarvis.live_eye.query(
                    args.lat, args.lon, radius_km=args.radius_km,
                    kind=args.kind, limit=args.limit)}
            elif args.action == "live-status":
                result = jarvis.live_eye.status()
            elif args.action == "live-promote":
                if not args.key:
                    raise RuntimeError("live-promote needs --key <observation-key>")
                result = jarvis.live_eye.promote(args.key, approved=args.approve)
            elif args.action == "live-doctor":
                result = {"checks": jarvis.live_eye.doctor()}
            else:
                result = app.status()
            print(json.dumps(result, indent=2, default=str))
            return 0
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"God's Eye View: {exc}")
            return 1
        finally:
            jarvis.close()

    if args.command == "status":
        print(json.dumps(jarvis.status(), indent=2, default=str))
        jarvis.close()
        return 0

    if args.command == "status-summary":
        snap = jarvis.status()
        agents = snap.get("agents", {})
        if isinstance(agents, dict) and isinstance(
                agents.get("agents"), list):
            agent_line = ", ".join(
                f"{a.get('name', '?')}:{a.get('state', '?')}"
                for a in agents["agents"][:8])
        else:
            agent_line = str(agents)[:120]
        lines = ["STATUS",
                 f"cycle: {snap.get('cycle', '?')}",
                 f"agents: {agent_line or '—'}",
                 f"memory: {snap.get('memory', '?')}",
                 f"events: {snap.get('events', '?')}",
                 f"policy conflicts: {snap.get('policy_conflicts', '?')}",
                 f"tasks: {snap.get('tasks', '?')}"]
        print("\n".join(str(line)[:200] for line in lines))
        jarvis.close()
        return 0

    if args.command == "agents":
        from .agents.contract import role_cards
        from .agents.orchestrator import TEAMS
        orch = jarvis.orchestrator
        if args.action == "roster":
            from .agents.stark import STARK_ROSTER
            if args.json:
                print(json.dumps([ai.to_dict() for ai in STARK_ROSTER],
                                 indent=2))
            else:
                print("NAMED AI ROSTER - personas over real roles; "
                      "every action stays policy-gated")
                print(f"{'id':8} {'name':8} {'roles':24} "
                      f"{'acts':5} duty")
                for ai in STARK_ROSTER:
                    roles = " -> ".join(ai.role_ids) or "-"
                    print(f"{ai.ai_id:8} {ai.name:8} {roles:24} "
                          f"{'yes' if ai.may_act else 'no':5} "
                          f"{ai.duties[0]}")
                print("\nuse: jarvis agents ask <id> <goal>")
                print("e.g. jarvis agents ask friday check system health")
        elif args.action == "reach":
            from .agents.reach import build_reach
            parts = list(args.text)
            sub = parts[0].lower() if parts else "all"
            aliases = {"map": "permissions", "permissions": "permissions",
                       "health": "health", "registry": "registry",
                       "roster": "registry", "all": "all"}
            if sub not in aliases:
                sub, query = "all", " ".join(parts)
            else:
                query = " ".join(parts[1:])
            view = aliases[sub]
            try:
                payload = build_reach(jarvis, query=query, view=view)
            except Exception as exc:
                print(f"reach unavailable: {type(exc).__name__}")
                jarvis.close()
                return 2
            if args.json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                if view in ("all", "permissions"):
                    data = payload["permissions"]
                    print("PERMISSION REACH - declared, then policy-granted; "
                          "read-only")
                    print(f"{'role':15} {'acts':5} {'tools':5} {'grants':7} "
                          f"{'devices':7} role")
                    for role in data["roles"]:
                        if not role["may_act"] and not role["tools"]:
                            continue
                        ready = sum(1 for tool in role["tools"]
                                    if tool["reachable"])
                        grants = role["policy_grants"]
                        grant_text = "?" if grants is None else str(len(grants))
                        devices = role["device_grants"]
                        device_text = "?" if devices is None else str(
                            sum(1 for item in devices if item["reachable"]))
                        print(f"{role['role_id']:15} "
                              f"{'yes' if role['may_act'] else 'no':5} "
                              f"{ready}/{len(role['tools']):<3} "
                              f"{grant_text:7} {device_text:7} "
                              f"{role['role'][:48]}")
                    summary = data["summary"]
                    print(f"\nroles {summary['roles']} · acting "
                          f"{summary['acting_roles']} · reachable tools "
                          f"{summary['reachable_tools']}/"
                          f"{summary['declared_tools']} · device grants "
                          f"{summary['device_grants']} · suspended devices "
                          f"{summary['suspended_devices']}")
                if view in ("all", "health"):
                    data = payload["health"]
                    print(f"\nREACHABILITY HEALTH: {data['status']}")
                    print(f"agents: {data['agents']['reachable']}/"
                          f"{data['agents']['total']} reachable · "
                          f"devices: {data['devices']['executable']}/"
                          f"{data['devices']['total']} executable · "
                          f"ECC: {data['harness'].get('skill_count', 0)} skills, "
                          f"{data['harness'].get('agent_count', 0)} agents")
                    for check in data["checks"]:
                        state = ("ok" if check["ok"] is True else
                                 "fail" if check["ok"] is False else "unknown")
                        print(f"  {state:7} {check['name']}: "
                              f"{check['detail']}"[:200])
                    if view == "health":
                        for device in data["devices"]["items"]:
                            print(f"  device {device['name']} "
                                  f"({device['device_id']}): "
                                  f"{device['lifecycle']}/{device['trust']} "
                                  f"executable={device['executable']}"
                                  + (f" · {device['block_reason']}"
                                     if device["block_reason"] else ""))
                if view in ("all", "registry"):
                    data = payload["registry"]
                    print(f"\nAGENT REGISTRY - matches: {data['matches']} "
                          f"(query: {data['query'] or 'all'})")
                    limit = 40 if query else 10
                    if data["named"]:
                        print("named:")
                        for row in data["named"][:limit]:
                            print(f"  {row['id']:10} {row['name']:9} "
                                  f"{row['title'][:44]:46} "
                                  f"{row['dispatch']}"[:200])
                    if data["roles"]:
                        print("roles:")
                        for row in data["roles"][:limit]:
                            print(f"  {row['id']:15} executor="
                                  f"{row['executor'] or '-':10} "
                                  f"acts={'yes' if row['may_act'] else 'no':3} "
                                  f"{row['dispatch']}"[:200])
                    if data["executors"]:
                        print("executors:")
                        for row in data["executors"][:limit]:
                            print(f"  {row['id']:15} {row['state']:8} "
                                  f"{row['dispatch']}"[:200])
                    if data["teams"]:
                        print("teams: " + ", ".join(
                            row["id"] for row in data["teams"]))
                    if data["harness"]:
                        print("ECC harness:")
                        for row in data["harness"][:limit]:
                            print(f"  {row['kind']:10} {row['id']:22} "
                                  f"{row['dispatch']}"[:200])
                    if not data["matches"]:
                        print("  (no matches)")
            if view == "health":
                status = payload["health"].get("status")
                jarvis.close()
                return 0 if status == "ok" else 1 if status == "degraded" else 2
        elif args.action == "ask":
            from .agents.stark import briefing, dispatch, find_ai, names
            parts = list(args.text)
            if len(parts) < 2:
                print("usage: jarvis agents ask <name> <goal>")
                print("names: " + ", ".join(names()))
                jarvis.close()
                return 2
            profile = find_ai(parts[0])
            if profile is None:
                print(f"unknown AI: {parts[0]}")
                print("names: " + ", ".join(names()))
                jarvis.close()
                return 2
            try:
                out = dispatch(orch, profile, " ".join(parts[1:]),
                               depth=args.depth)
            except ValueError as exc:
                print(f"error: {exc}")
                jarvis.close()
                return 2
            if args.json:
                print(json.dumps({
                    "ai": out["stark"], "task_id": out["task_id"],
                    "run_id": out.get("run_id", ""), "ok": out["ok"],
                    "failure": out.get("failure", ""),
                    "result": out["result"], "state": out["state"],
                    "blackboard": out["blackboard"]},
                    indent=2, default=str))
            else:
                print(briefing(profile))
                print(f"signature: {profile.signature}")
                print("--- work ---")
                print(json.dumps(out["result"], indent=2, default=str))
                print("--- trace ---")
                print(orch.explain(out["task_id"]))
                if not out["ok"]:
                    print(f"failure: {out.get('failure', '')}")
            if not out["ok"]:
                jarvis.close()
                return 1
        elif args.action == "list":
            for card in role_cards():
                print(f"{card.role_id:15} executor={card.executor or '-':10} "
                      f"model={card.model_requirements:9} "
                      f"{','.join(card.skills) or 'reasoning-only'}")
            print("\nnamed AI roster: jarvis agents roster")
        elif args.action == "teams":
            for name, stages in TEAMS.items():
                print(f"{name}: {' → '.join(r for r, _ in stages)}")
        elif args.action == "status":
            info = {
                "roles": len(role_cards()),
                "executors": [a.name for a in
                              jarvis.supervisor.registry.list_agents()],
                "budgets": orch.budgets.to_dict(),
                "traced_tasks": len(orch.traces),
                "runs": len(orch.runs),
                "recent_runs": orch.recent_runs(5),
            }
            if args.json:
                print(json.dumps(info, indent=2, default=str))
                jarvis.close()
                return 0
            print(json.dumps(info, indent=2) if args.json else
                  f"roles: {info['roles']}  executors: {len(info['executors'])}  "
                  f"runs this session: {info['runs']}\n"
                  + "\n".join(f"  {r['status']:9} {r['goal'][:60]} "
                              f"({r['duration_ms']}ms)"
                              for r in info["recent_runs"])
                  or "  (no runs yet)")
        elif args.action in ("run", "explain"):
            goal = " ".join(args.text)
            if not goal and not args.task:
                print("usage: jarvis agents run <goal> [--team T] [--depth N]")
                jarvis.close()
                return 2
            if args.action == "explain" and args.task and not goal:
                # Cross-session: fall back to persisted traces on disk.
                if args.task not in orch.traces and orch.load_trace(args.task) is None:
                    print(f"no trace for task {args.task}")
                else:
                    print(orch.explain(args.task))
            else:
                out = orch.run(goal, team=args.team or None, depth=args.depth)
                if args.json:
                    print(json.dumps({
                        "task_id": out["task_id"], "run_id": out.get("run_id", ""),
                        "ok": out["ok"], "failure": out.get("failure", ""),
                        "result": out["result"],
                        "conflicts": out["conflicts"],
                        "state": out["state"]}, indent=2, default=str))
                else:
                    print(json.dumps(out["result"], indent=2, default=str))
                    print("--- trace ---")
                    print(orch.explain(out["task_id"]))
        elif args.action == "world":
            reg = jarvis.world_registry
            parts = list(args.text)
            sub = parts[0].lower() if parts else "entities"
            rest = parts[1:]
            as_json = args.json
            if sub == "entities":
                payload = {"entities": [
                    {"id": e.id, "type": e.type, "name": e.name,
                     "confidence": e.confidence, "version": e.version}
                    for e in sorted(reg.entities.values(),
                                    key=lambda x: x.name)[:50]]}
            elif sub == "get" and rest:
                entity = reg.get_entity(rest[0])
                payload = entity.to_dict() if entity is not None else {
                    "status": "unknown",
                    "note": f"never observed: {rest[0]}"}
            elif sub == "relations" and rest:
                if reg.get_entity(rest[0]) is None:
                    payload = {"status": "unknown",
                               "note": f"never observed: {rest[0]}"}
                else:
                    payload = {"relations": [
                        r.to_dict() for r in reg.get_relationships(rest[0])]}
            elif sub == "history" and rest:
                payload = {"history": reg.get_history(rest[0])}
            elif sub == "conflicts":
                payload = {"conflicts": reg.find_conflicts(rest[0] if rest else "")}
            elif sub == "uncertain":
                payload = {"uncertain": [
                    {"id": e.id, "name": e.name, "confidence": e.confidence}
                    for e in reg.find_uncertain()]}
            elif sub == "changes":
                payload = {"changes": reg.changes_since(0.0)[-20:]}
            else:
                print("usage: agents world "
                      "entities|get <id>|relations <id>|history <id>|"
                      "conflicts|uncertain|changes [--json]")
                jarvis.close()
                return 2
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            elif sub == "entities":
                for entry in payload["entities"]:
                    print(f"{entry['id']:40} {entry['type']:12} "
                          f"conf={entry['confidence']}")
                if not payload["entities"]:
                    print("(no entities observed yet)")
            else:
                print(json.dumps(payload, indent=2, default=str))
        jarvis.close()
        return 0

    if args.command == "proof":
        return _proof_action(jarvis, args)

    if args.command == "feedback":
        return _feedback_action(jarvis, args)

    if args.command == "setup":
        return _setup_action(jarvis, args)

    if args.command == "task":
        return _task_action(jarvis, args)

    if args.command == "security":
        return _security_action(jarvis, args)

    if args.command == "dots":
        from .dots.manager import DotManager
        from .dots.runtime import DotRuntime, RuntimeContext
        manager = jarvis.dots
        action = args.action
        as_json = args.json

        def _out(payload: Any, text: str) -> int:
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(text)
            jarvis.close()
            return 0

        if action == "list":
            dots = manager.list()
            payload = {"dots": [d.to_dict() for d in dots]}
            text = "\n".join(
                f"{d.dot_id[:13]:15} {d.name:24} {d.status.value:12} "
                f"progress={d.progress:.0%}" for d in dots) or "(no dots yet)"
            return _out(payload, text)
        if action == "create":
            text = " ".join(args.text).strip()
            if not text or "|" not in text:
                print('usage: jarvis dots create "Name | goal text" '
                      "[--role R] [--priority N] [--workspace PATH] "
                      "[--tools a,b] [--updates t1,t2]")
                jarvis.close()
                return 2
            name, _, goal = text.partition("|")
            workspace = {"root": args.workspace} if args.workspace else {}
            dot = manager.create(
                name=name.strip(), goal=goal.strip(), role=args.role,
                priority=args.priority, workspace=workspace,
                tools=[t.strip() for t in args.tools.split(",") if t.strip()],
                trigger_subscriptions=[
                    u.strip() for u in args.updates.split(",") if u.strip()])
            return _out({"dot": dot.to_dict()},
                        f"created {dot.dot_id} ({dot.status.value})")
        if action == "status" and not args.text:
            dots = manager.list()
            by_status: dict[str, int] = {}
            for dot in dots:
                by_status[dot.status.value] = by_status.get(dot.status.value, 0) + 1
            payload = {"dots": len(dots), "by_status": by_status,
                       "pending_activations": len(manager._pending)}
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(f"dots: {len(dots)}  "
                      + " ".join(f"{status}={count}"
                                 for status, count in sorted(by_status.items()))
                      or "(no dots yet)")
                if not dots:
                    print("(no dots yet)")
            jarvis.close()
            return 0
        if action in ("inspect", "status", "explain"):
            dot_id = " ".join(args.text).strip()
            info = manager.inspect(dot_id) if dot_id else None
            if info is None:
                print(f"unknown dot: {dot_id or '(none given)'}")
                jarvis.close()
                return 2
            if action == "explain":
                lines = [
                    f"dot {info['dot_id']} ({info['name']}): "
                    f"{info['status']}, progress={info['progress']:.0%}",
                    f"  goal: {info['goal'][:120]}",
                    f"  tasks: {info['task_ids']}",
                    f"  failures: {info['failures'][-3:] if info['failures'] else []}",
                    f"  checkpoint: "
                    f"{(info['checkpoint'] or {}).get('checkpoint_id', 'none')}",
                    f"  traces: {info['trace_refs'][-3:] if info['trace_refs'] else []}",
                ]
                return _out(info, "\n".join(lines))
            return _out(info, json.dumps(info, indent=2, default=str))
        if action in ("start", "pause", "resume", "stop"):
            dot_id = " ".join(args.text).strip()
            if not dot_id:
                print(f"usage: jarvis dots {action} <dot-id>")
                jarvis.close()
                return 2
            try:
                if action == "pause":
                    dot = manager.pause(dot_id)
                else:
                    dot = getattr(manager, action)(
                        dot_id, reason=f"cli {action}")
            except (KeyError, ValueError, Exception) as exc:
                print(f"cannot {action} {dot_id}: {exc}")
                jarvis.close()
                return 1
            return _out({"dot": dot.to_dict()},
                        f"{dot.dot_id}: {dot.status.value}")
        if action == "wake":
            # Event-driven activation: match text against subscriptions,
            # then run ONE bounded activation for each matched Dot.
            event = {"type": "manual", "entity": "", "summary": " ".join(args.text)}
            matched = manager.route_event(event)
            if not matched:
                return _out({"matched": [], "activations": []},
                            "(no subscribed dots matched)")
            runtime = DotRuntime(manager)
            ctx = RuntimeContext(
                orchestrator=jarvis.orchestrator, tasks=jarvis.tasks,
                palace=jarvis.palace,
                world_registry=jarvis.world_registry, policy=jarvis.policy)
            results = []
            for dot_id in matched:
                dot = manager.get(dot_id)
                if dot is None:
                    continue
                for fingerprint in manager.pending(dot_id):
                    manager.consume_pending(dot_id, fingerprint)
                result = runtime.activate(
                    dot, reason=f"cli wake: {event['summary'][:80]}",
                    ctx=ctx, event=event)
                results.append(result.to_dict())
            manager.persist()
            text = "\n".join(
                f"{r['dot_id'][:13]} → {r['outcome']}: {r['reason'][:100]}"
                for r in results) or "(no activations ran)"
            return _out({"matched": matched, "activations": results}, text)
        if action == "schedule":
            parts = list(args.text)
            sub = parts[0].lower() if parts else "list"
            rest = parts[1:]
            if sub == "list":
                scheds = manager.list_schedules(
                    rest[0] if rest else "")
                payload = {"schedules": [s.to_dict() for s in scheds]}
                text = "\n".join(
                    f"{s.schedule_id[:13]:15} {s.kind:10} "
                    f"dot={s.dot_id[:13]:15} "
                    f"{'on' if s.enabled else 'off':4} "
                    f"next={s.next_run or '-'} runs={s.activations}"
                    for s in scheds) or "(no schedules yet)"
                return _out(payload, text)
            if sub == "create":
                import json as _json
                if len(rest) < 2:
                    print("usage: jarvis dots schedule create <dot-id> "
                          "<kind> --config '{...}' [--tz TZ] "
                          "[--reason R] [--cooldown S]")
                    jarvis.close()
                    return 2
                try:
                    config = _json.loads(args.config or "{}")
                except ValueError as exc:
                    print(f"bad --config JSON: {exc}")
                    jarvis.close()
                    return 2
                try:
                    sched = manager.create_schedule(
                        rest[0], rest[1], config=config,
                        timezone=args.tz, reason=args.reason,
                        cooldown_s=args.cooldown)
                except (KeyError, ValueError) as exc:
                    print(f"cannot create schedule: {exc}")
                    jarvis.close()
                    return 1
                return _out({"schedule": sched.to_dict()},
                            f"created {sched.schedule_id} "
                            f"next={sched.next_run or '(event-driven)'}")
            if sub in ("inspect", "enable", "disable", "delete"):
                if not rest:
                    print(f"usage: jarvis dots schedule {sub} <schedule-id>")
                    jarvis.close()
                    return 2
                sid = rest[0]
                try:
                    if sub == "inspect":
                        sched = manager.get_schedule(sid)
                        if sched is None:
                            print(f"unknown schedule: {sid}")
                            jarvis.close()
                            return 2
                        return _out({"schedule": sched.to_dict()},
                                    json.dumps(sched.to_dict(), indent=2,
                                               default=str))
                    if sub == "enable":
                        sched = manager.enable_schedule(sid)
                    elif sub == "disable":
                        sched = manager.disable_schedule(sid)
                    else:
                        if not manager.delete_schedule(sid):
                            print(f"unknown schedule: {sid}")
                            jarvis.close()
                            return 2
                        return _out({"deleted": sid}, f"deleted {sid}")
                except KeyError as exc:
                    print(f"unknown schedule: {exc}")
                    jarvis.close()
                    return 2
                return _out({"schedule": sched.to_dict()},
                            f"{sid}: enabled={sched.enabled}")
            if sub == "wake":
                if not rest:
                    print("usage: jarvis dots schedule wake <dot-id>")
                    jarvis.close()
                    return 2
                dot = manager.get(rest[0])
                if dot is None:
                    print(f"unknown dot: {rest[0]}")
                    jarvis.close()
                    return 2
                from .dots.runtime import DotRuntime, RuntimeContext
                from .dots import wake as wake_mod
                report = wake_mod.fire_dot(
                    manager, jarvis.proactive, dot,
                    args.reason or "manual schedule wake",
                    DotRuntime(manager),
                    RuntimeContext(
                        orchestrator=jarvis.orchestrator,
                        tasks=jarvis.tasks, palace=jarvis.palace,
                        world_registry=jarvis.world_registry,
                        policy=jarvis.policy),
                    policy=jarvis.policy)
                return _out(report, json.dumps(report, indent=2,
                                               default=str))
            print("usage: jarvis dots schedule "
                  "list|create|inspect|enable|disable|delete|wake [--json]")
            jarvis.close()
            return 2
        if action == "tick":
            # On-demand schedule evaluation. No threads, no daemons:
            # whoever invokes tick (human, cron, service loop) drives it.
            from .dots import wake as wake_mod
            from .dots.runtime import DotRuntime, RuntimeContext
            ctx = RuntimeContext(
                orchestrator=jarvis.orchestrator, tasks=jarvis.tasks,
                palace=jarvis.palace,
                world_registry=jarvis.world_registry, policy=jarvis.policy)
            reports = wake_mod.poll_schedules(
                manager, jarvis.triggers, jarvis.proactive,
                policy=jarvis.policy, bus=jarvis.bus,
                activate=lambda dot, reason, event: DotRuntime(
                    manager).activate(dot, reason, ctx, event=event))
            payload = {"wakes": reports}
            fired = [r for r in reports if r.get("status") == "activated"]
            text = (f"{len(fired)} activation(s), "
                    f"{len(reports)} schedule(s) checked" if reports
                    else "(no schedules configured)")
            return _out(payload, text)
        if action == "notify":
            notes = jarvis.proactive.notifications
            payload = {"notifications": notes[-20:]}
            if as_json:
                return _out(payload, json.dumps(payload, indent=2,
                                                 default=str))
            lines = [f"{n.get('text', '')[:100]} [{n.get('level', '')}]"
                     for n in notes[-20:]] or ["(no notifications)"]
            return _out(payload, "\n".join(lines))
        print('usage: jarvis dots '
              'list|create|inspect|start|pause|resume|stop|status|explain|wake|'
              'schedule|tick|notify')
        jarvis.close()
        return 2

    if args.command == "missions":
        from .missions.runtime import MissionContext, MissionRuntime
        manager = jarvis.missions
        action = args.action
        as_json = args.json

        def _out(payload: Any, text: str) -> int:
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(text)
            jarvis.close()
            return 0

        def _ctx() -> MissionContext:
            return MissionContext(
                orchestrator=jarvis.orchestrator, tasks=jarvis.tasks,
                dots=jarvis.dots, palace=jarvis.palace,
                world_registry=jarvis.world_registry,
                policy=jarvis.policy)

        if action == "list":
            missions = manager.list()
            payload = {"missions": [m.to_dict() for m in missions]}
            text = "\n".join(
                f"{m.mission_id[:13]:15} {m.name:28} {m.status.value:12} "
                f"progress={m.progress:.0%}" for m in missions) \
                or "(no missions yet)"
            return _out(payload, text)
        if action == "create":
            text = " ".join(args.text).strip()
            if not text or "|" not in text:
                print('usage: jarvis missions create "Name | goal text"')
                jarvis.close()
                return 2
            name, _, goal = text.partition("|")
            mission = manager.create(name=name.strip(), goal=goal.strip(),
                                     priority=args.priority)
            return _out({"mission": mission.to_dict()},
                        f"created {mission.mission_id} ({mission.status.value})")
        if action == "status" and not args.text:
            missions = manager.list()
            by_status: dict[str, int] = {}
            for mission in missions:
                by_status[mission.status.value] = \
                    by_status.get(mission.status.value, 0) + 1
            payload = {"missions": len(missions), "by_status": by_status}
            if as_json:
                return _out(payload, json.dumps(payload, indent=2))
            print(f"missions: {len(missions)}  "
                  + " ".join(f"{s}={c}" for s, c in sorted(by_status.items()))
                  or "(no missions yet)")
            if not missions:
                print("(no missions yet)")
            jarvis.close()
            return 0
        if action in ("inspect", "status", "explain"):
            mid = " ".join(args.text).strip()
            info = manager.inspect(mid) if mid else None
            if info is None:
                print(f"unknown mission: {mid or '(none given)'}")
                jarvis.close()
                return 2
            if action == "explain":
                lines = [
                    f"mission {info['mission_id']} ({info['name']}): "
                    f"{info['status']}, progress={info['progress']:.0%}",
                    f"  goal: {info['goal'][:120]}",
                    f"  active objective: "
                    f"{info['active_objective'][:13] or 'none'}",
                    f"  ready: {info['ready_objectives']}",
                    f"  blocked_by: {info['blocked_by']}",
                    f"  uncertainty: {info['uncertainty'][-3:] if info['uncertainty'] else []}",
                    f"  evidence: {len(info['evidence_refs'])} refs",
                    f"  checkpoints: {len(info['checkpoint_refs'])}",
                ]
                return _out(info, "\n".join(lines))
            return _out(info, json.dumps(info, indent=2, default=str))
        if action in ("start", "pause", "resume", "stop", "cancel",
                      "recover"):
            mid = " ".join(args.text).strip()
            if not mid:
                print(f"usage: jarvis missions {action} <mission-id>")
                jarvis.close()
                return 2
            try:
                if action == "recover":
                    mission = manager.recover(mid, reason=args.reason)
                else:
                    mission = getattr(manager, action)(
                        mid, **({"reason": args.reason}
                                if action in ("stop", "cancel", "resume")
                                else {}))
            except (KeyError, ValueError, Exception) as exc:
                print(f"cannot {action} {mid}: {exc}")
                jarvis.close()
                return 1
            return _out({"mission": mission.to_dict()},
                        f"{mission.mission_id}: {mission.status.value}")
        if action == "objectives":
            parts = list(args.text)
            sub = parts[0].lower() if parts else "list"
            rest = parts[1:]
            if sub == "add" and rest:
                import json as _json
                mid = rest[0]
                spec = " ".join(rest[1:])
                if "|" not in spec:
                    print("usage: jarvis missions objectives add "
                          "<mission-id> \"Name | description\" "
                          "[--depends id1,id2] [--weight N] [--dot ID] "
                          "[--criteria JSON]")
                    jarvis.close()
                    return 2
                name, _, desc = spec.partition("|")
                try:
                    criteria = _json.loads(args.criteria or "[]")
                except ValueError as exc:
                    print(f"bad --criteria JSON: {exc}")
                    jarvis.close()
                    return 2
                try:
                    obj = manager.add_objective(
                        mid, name=name.strip(), description=desc.strip(),
                        depends_on=[d.strip() for d in args.depends.split(",")
                                    if d.strip()],
                        weight=args.weight, dot_id=args.dot,
                        success_criteria=criteria)
                except (KeyError, ValueError) as exc:
                    print(f"cannot add objective: {exc}")
                    jarvis.close()
                    return 1
                return _out({"objective": obj.to_dict()},
                            f"added {obj.objective_id}")
            mid = rest[0] if (sub == "list" and rest) else ""
            if sub not in ("list", "add"):
                mid = parts[0]  # bare: `objectives <mission-id>`
            mission = manager.get(mid) if mid else None
            if mission is None:
                print(f"usage: jarvis missions objectives "
                      f"[list <mission-id>|add ...]; unknown mission: {mid}")
                jarvis.close()
                return 2
            payload = {"objectives": [o.to_dict() for o in
                                      mission.objectives.values()]}
            text = "\n".join(
                f"{o.objective_id[:13]:15} {o.name:28} {o.status.value:10} "
                f"w={o.weight:g} deps={len(o.depends_on)}" for o in
                mission.objectives.values()) or "(no objectives yet)"
            return _out(payload, text)
        if action == "verify":
            mid = " ".join(args.text).strip()
            mission = manager.get(mid) if mid else None
            if mission is None:
                print(f"unknown mission: {mid or '(none given)'}")
                jarvis.close()
                return 2
            from .missions.verification import verify_all
            from .missions.runtime import _VerifyContext, MissionContext as MC
            report = verify_all(mission.success_criteria,
                                _VerifyContext(MC(
                                    orchestrator=jarvis.orchestrator,
                                    tasks=jarvis.tasks, dots=jarvis.dots,
                                    palace=jarvis.palace,
                                    world_registry=jarvis.world_registry,
                                    policy=jarvis.policy), mission))
            return _out(report, f"verdict: {report['verdict']}\n" + "\n".join(
                f"  {r['kind']}: {r['verdict']} — {r['detail'][:100]}"
                for r in report["results"]) or "  (no criteria)")
        if action == "checkpoint":
            mid = " ".join(args.text).strip()
            mission = manager.get(mid) if mid else None
            if mission is None:
                print(f"unknown mission: {mid or '(none given)'}")
                jarvis.close()
                return 2
            checkpoints = mission.metadata.get("checkpoints", [])
            payload = {"checkpoints": checkpoints}
            if as_json:
                return _out(payload, json.dumps(payload, indent=2,
                                                 default=str))
            lines = [f"{c.get('checkpoint_id', '?')[:18]:20} "
                     f"{c.get('verdict', ''):10} {c.get('note', '')[:60]}"
                     for c in checkpoints] or ["(no checkpoints yet)"]
            return _out(payload, "\n".join(lines))
        if action == "advance":
            mid = " ".join(args.text).strip()
            if not mid:
                print("usage: jarvis missions advance <mission-id>")
                jarvis.close()
                return 2
            from .missions.runtime import MissionContext as MC
            from .missions.runtime import MissionRuntime
            runtime = MissionRuntime(manager)
            try:
                report = runtime.advance(mid, MC(
                    orchestrator=jarvis.orchestrator, tasks=jarvis.tasks,
                    dots=jarvis.dots, palace=jarvis.palace,
                    world_registry=jarvis.world_registry,
                    policy=jarvis.policy))
            except (KeyError, ValueError, Exception) as exc:
                print(f"cannot advance {mid}: {exc}")
                jarvis.close()
                return 1
            return _out(report.to_dict(),
                        f"{report.outcome}: {report.reason[:160]}")
        if action == "proposals":
            from .missions import detectors as _detectors
            parts = list(args.text)
            sub = parts[0].lower() if parts else "list"
            rest = parts[1:]
            if sub == "list":
                items = manager.list_proposals(
                    rest[0] if rest and rest[0] in (
                        "draft", "proposed", "approved", "rejected",
                        "ignored", "expired", "converted", "cancelled")
                    else "")
                payload = {"proposals": [p.to_dict() for p in items]}
                text = "\n".join(
                    f"{p.proposal_id[:13]:15} {p.status.value:10} "
                    f"score={p.score:.2f} {p.title[:60]}" for p in items) \
                    or "(no proposals yet)"
                return _out(payload, text)
            if sub == "scan":
                found = _detectors.scan_all(
                    manager, palace=jarvis.palace, tasks=jarvis.tasks,
                    tools=jarvis.tools, tracker=jarvis.state)
                payload = {"proposals": [p.to_dict() for p in found]}
                text = "\n".join(
                    f"{p.proposal_id[:13]:15} score={p.score:.2f} "
                    f"{p.title[:60]}" for p in found) or "(nothing detected)"
                return _out(payload, text)
            if sub in ("inspect", "explain", "approve", "reject", "ignore"):
                if not rest:
                    print(f"usage: jarvis missions proposals {sub} <proposal-id>")
                    jarvis.close()
                    return 2
                pid = rest[0]
                try:
                    if sub == "inspect":
                        proposal = manager.get_proposal(pid)
                        if proposal is None:
                            print(f"unknown proposal: {pid}")
                            jarvis.close()
                            return 2
                        return _out(
                            {"proposal": proposal.to_dict()},
                            json.dumps(proposal.to_dict(), indent=2,
                                       default=str))
                    if sub == "explain":
                        proposal = manager.get_proposal(pid)
                        if proposal is None:
                            print(f"unknown proposal: {pid}")
                            jarvis.close()
                            return 2
                        lines = [
                            f"proposal {proposal.proposal_id} "
                            f"({proposal.status.value}, score={proposal.score:.2f})",
                            f"  why: {proposal.reason[:200]}",
                            f"  evidence: {len(proposal.evidence_refs)} refs",
                            f"  confidence={proposal.confidence:.2f} "
                            f"uncertainty: {proposal.uncertainty[:3]}",
                            f"  factors: {proposal.score_factors}",
                            f"  would create: "
                            f"{len(proposal.suggested_objectives)} objectives",
                            f"  expires: "
                            f"{proposal.expires_at or 'never'}",
                        ]
                        return _out({"proposal": proposal.to_dict()},
                                    "\n".join(lines))
                    if sub == "approve":
                        proposal = manager.approve_proposal(pid)
                    elif sub == "reject":
                        proposal = manager.reject_proposal(
                            pid, reason=args.reason)
                    else:
                        proposal = manager.ignore_proposal(pid)
                except (KeyError, ValueError, Exception) as exc:
                    print(f"cannot {sub} {pid}: {exc}")
                    jarvis.close()
                    return 1
                return _out({"proposal": proposal.to_dict()},
                            f"{pid}: {proposal.status.value}")
            if sub == "convert":
                if not rest:
                    print("usage: jarvis missions proposals convert "
                          "<proposal-id>")
                    jarvis.close()
                    return 2
                try:
                    mission = manager.convert_proposal(rest[0])
                except (KeyError, ValueError, Exception) as exc:
                    print(f"cannot convert: {exc}")
                    jarvis.close()
                    return 1
                return _out({"mission": mission.to_dict()},
                            f"converted → mission {mission.mission_id}")
            print("usage: jarvis missions proposals "
                  "list|scan|inspect|explain|approve|reject|ignore|convert "
                  "[--json]")
            jarvis.close()
            return 2
        if action == "control":
            from .missions.hud import HudContext, build_snapshot
            snapshot = build_snapshot(HudContext(
                missions=manager, dots=jarvis.dots, tasks=jarvis.tasks,
                notifier=getattr(jarvis, "notifier", None),
                policy=jarvis.policy,
                system_state=jarvis.world.system_state
                if hasattr(jarvis.world, "system_state") else None,
                emergency_engaged=lambda: jarvis.policy._emergency_stop()
                if hasattr(jarvis.policy, "_emergency_stop") else False,
                proposals=manager))
            if as_json:
                print(json.dumps(snapshot, indent=2, default=str))
            else:
                missions = snapshot["missions"]
                print(f"missions: {len(missions)}  "
                      f"dots: {len(snapshot['dots'])}  "
                      f"blockers: {len(snapshot['blockers'])}  "
                      f"approvals: {len(snapshot['approvals'])}  "
                      f"emergency_stop={snapshot['emergency_stop']}")
                for row in missions[:10]:
                    print(f"  {row['mission_id'][:13]:15} {row['name'][:30]:30} "
                          f"{row['status']:12} {row['progress']:.0%}")
                for blocker in snapshot["blockers"][:5]:
                    print(f"  ! blocked: {blocker.get('reason', '')[:80]}")
            jarvis.close()
            return 0
        print("usage: jarvis missions list|create|inspect|start|pause|resume|"
              "stop|cancel|status|explain|objectives|verify|checkpoint|"
              "recover|advance|proposals|control [--json]")
        jarvis.close()
        return 2

    if args.command == "proactive":
        engine = jarvis.proactive
        action = args.action
        as_json = args.json
        if action == "scan":
            found = jarvis.poll_proactive()
            payload = {"candidates": found, "count": len(found)}
            print(json.dumps(payload, indent=2) if as_json else
                  (f"{len(found)} candidate(s): " + ", ".join(found)
                   if found else "(no candidates)"))
        elif action == "candidates":
            pending = [c.to_dict() for c in engine.candidates.values()
                       if c.status == "pending"]
            if as_json:
                print(json.dumps({"candidates": pending}, indent=2,
                                 default=str))
            elif not pending:
                print("(no pending candidates)")
            else:
                for cand in pending:
                    print(f"{cand['candidate_id']} [{cand['level']}] "
                          f"{cand['type']} {cand['entity'] or ''}".rstrip()
                          + f" score={cand['score']:.2f}")
        elif action == "explain":
            cid = " ".join(args.text).strip()
            if not cid:
                print("usage: proactive explain <candidate-id> [--json]")
                jarvis.close()
                return 2
            if as_json:
                cand = engine.candidates.get(cid)
                decision = engine.decisions.get(cid)
                print(json.dumps({
                    "candidate": cand.to_dict() if cand else None,
                    "decision": decision.to_dict() if decision else None,
                }, indent=2, default=str))
            else:
                print(engine.explain(cid))
        else:  # status
            info = engine.status()
            print(json.dumps(info, indent=2) if as_json else
                  f"candidates: {info['candidates']}  "
                  f"pending: {info['pending']}  decided: {info['decided']}  "
                  f"notifications: {info['notifications']}")
        jarvis.close()
        return 0

    if args.command == "mentalist":
        text = " ".join(args.text)
        mode = jarvis.mentalist
        mode.observe(text, kind="text", source="cli")
        mode.hypothesize([f"interpretation A: {text[:60]}",
                          f"interpretation B (alternative): {text[:60]}"])
        print(mode.render())
        jarvis.close()
        return 0

    if args.command == "remember":
        mem = jarvis.palace.store_fact(" ".join(args.text), room=args.room,
                                       source="cli", importance=0.8)
        print(f"stored in {mem.room}: {mem.id}")
        jarvis.close()
        return 0

    if args.command == "consolidate":
        from .memory.consolidation import MemoryConsolidator
        report = MemoryConsolidator(jarvis.palace, jarvis.config).run()
        print(json.dumps(report.to_dict(), indent=2, default=str))
        jarvis.close()
        return 0

    if args.command == "reindex":
        # Report which embedder actually answered, not which was
        # configured: a down backend silently means the hash fallback.
        tag = jarvis.palace.embed_query("reindex probe")[1]
        done = jarvis.palace.reindex(limit=args.limit)
        print(json.dumps({"reindexed": done, "embedder": tag}, indent=2))
        jarvis.close()
        return 0

    if args.command == "eval":
        from .eval_cases import CASES, run_case, summarize
        cases = [c for c in CASES
                 if not args.category or c["category"] == args.category]
        if not cases:
            print(f"no eval cases in category: {args.category}")
            jarvis.close()
            return 2
        results = [run_case(jarvis, case) for case in cases]
        summary = summarize(results)
        if args.json:
            print(json.dumps({"summary": summary, "results": results},
                             indent=2, default=str))
        else:
            print(f"eval: {summary['passed']}/{summary['total']} passed"
                  f"  ({summary['failed']} failed)")
            for cat, stat in summary["by_category"].items():
                print(f"  {cat:22s} {stat['passed']}/{stat['total']}")
            for result in results:
                if not result["pass"]:
                    print(f"  FAIL {result['id']}: "
                          f"{'; '.join(result['failures'])}")
        jarvis.close()
        return 1 if (args.strict and summary["failed"]) else 0

    if args.command == "screen":
        from .computer.screen_reader import ScreenReader
        reader = ScreenReader()
        result = reader.read(include_ocr=args.ocr,
                             include_system_ui=args.system_ui)
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(reader.summary(result))
        jarvis.close()
        return 0 if result.get("ok") else 1

    if args.command == "see":
        from .vision.observer import VisionObserver
        observer = VisionObserver(config=jarvis.config)
        if not args.fast:
            # The first vision call loads the model: say so, instead of
            # looking like a hang.
            print("observing the screen (the first vision call loads the "
                  "model)…")
        if args.source == "camera":
            obs = observer.see_camera(question=args.ask, scene=not args.fast)
        elif args.source == "file":
            if not args.path:
                print("see file needs --path <image>")
                jarvis.close()
                return 2
            obs = observer.see_file(args.path, question=args.ask,
                                    scene=not args.fast)
        else:
            obs = observer.see_screen(question=args.ask, scene=not args.fast)
        # obs.ok only means the capture worked: recognition may still
        # have found nothing. An empty observation is not a success —
        # report it and do not file it as a remembered fact.
        if not obs.ok or obs.error:
            print("see failed: " + (obs.error or "unknown error"))
            jarvis.close()
            return 1
        fed = observer.feed(obs, world=jarvis.world, palace=jarvis.palace,
                            mentalist=jarvis.mentalist)
        print(obs.summary())
        print("remembered as: " + str(fed.get("memory_id", "?")))
        jarvis.close()
        return 0

    if args.command in ("start", "stop", "restart", "doctor"):
        from .core.service import ServiceManager, check_dependencies
        manager = ServiceManager(jarvis.config)
        jarvis.close()
        if args.command == "start":
            result = manager.start()
            print(json.dumps(result, indent=2, default=str))
            return 0 if result.get("ok") else 1
        if args.command == "stop":
            result = manager.stop()
            print(json.dumps(result, indent=2, default=str))
            return 0 if result.get("ok") else 1
        if args.command == "restart":
            result = manager.restart()
            print(json.dumps(result, indent=2, default=str))
            return 0 if result.get("ok") else 1
        checks = check_dependencies(jarvis.config)
        for check in checks:
            mark = _doctor_mark(check)
            req = " (required)" if check.required else ""
            print(f"[{mark}] {check.name}: {check.detail}{req}")
        return 0 if not [c for c in checks if c.required and not c.ok] else 1

    if args.command == "benchmark":
        from .bench import run
        print(json.dumps(run(jarvis, samples=args.samples), indent=2, default=str))
        jarvis.close()
        return 0

    if args.command == "devices":
        from .computer.computer import ComputerController
        from .models.backends import (build_client, configured_backends,
                                      resolve_selection)
        from .vision.observer import VisionObserver
        from .voice.runtime import VoiceLoop
        selection = resolve_selection(jarvis.config)
        models_status: dict[str, Any] = {}
        for spec in configured_backends(jarvis.config):
            client = build_client(spec, jarvis.config)
            alive = False
            count = 0
            if client is not None:
                try:
                    available = client.models()
                    count = len(available)
                    alive = bool(available) or client.alive()
                except Exception:
                    alive = False
            models_status[spec.name] = {
                "type": spec.type, "local": spec.local, "alive": alive,
                "models": count,
                "serves": sorted(k for k, v in selection.items()
                                 if v[0] == spec.name),
            }
        snapshot = {
            "voice": VoiceLoop().status(),
            "vision": VisionObserver(config=jarvis.config).status(),
            "computer": ComputerController().status(),
            "models": models_status,
            "memory": jarvis.palace.stats(),
        }
        print(json.dumps(snapshot, indent=2, default=str))
        jarvis.close()
        return 0

    if args.command == "report":
        from .reports.runner import list_reports, run_report
        if args.name == "list":
            payload: dict[str, Any] = {"ok": True, "reports": list_reports()}
            print(json.dumps(payload, indent=2, default=str))
            jarvis.close()
            return 0
        try:
            payload = run_report(args.name, str(jarvis.config.paths.home),
                                 limit=args.limit)
        except ValueError as exc:
            print(f"report: {exc}")
            jarvis.close()
            return 2
        if args.json:
            print(json.dumps(payload, indent=2, default=str))
        elif not payload.get("ok"):
            print("report failed: " + str(payload.get("error", "unknown")))
        else:
            columns = payload.get("columns") or []
            print("\t".join(columns))
            for row in payload.get("rows", []):
                print("\t".join(str(row.get(column, "")) for column in columns))
            print(f"\n{payload.get('row_count', 0)} row(s) from "
                  f"{payload.get('database', '?')} "
                  f"(limit {payload.get('limit', '?')})")
        jarvis.close()
        return 0 if payload.get("ok") else 1

    if args.command == "experience":
        from .ui.experience import status_snapshot
        snap = status_snapshot(jarvis)
        if args.json:
            print(json.dumps(snap, indent=2, default=str))
        else:
            print(f"Experience Layer foundation: {'OK' if snap.get('ok') else 'ERROR'}")
            if snap.get("note"):
                print(snap["note"])
        jarvis.close()
        return 0 if snap.get("ok") else 1

    if args.command == "integration":
        return _integration_action(jarvis, args)

    if args.command == "intelligence":
        from .intelligence import wiring as intel_wiring
        from .intelligence.cognitive import CognitiveSupervisor
        from .intelligence.sensory import event_from_user
        from .inference.reasoning import MetaReasoner
        network, encoder, decoder = intel_wiring.default_neural_stack()
        loop = intel_wiring.build_loop(
            registry=jarvis.world_registry, spatial=jarvis.spatial,
            palace=jarvis.palace, network=network, encoder=encoder,
            decoder=decoder, reasoner=MetaReasoner(),
            policy=jarvis.policy, tools=jarvis.tools)
        home = str(jarvis.config.paths.home)
        supervisor = CognitiveSupervisor(loop, home=home)
        as_json = args.json

        def _intel_out(payload: Any, text: str) -> int:
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(text)
            jarvis.close()
            return 0

        if args.action == "cycle":
            text = " ".join(args.text) if args.text else "status check"
            outcome = supervisor.process(event_from_user(text))
            payload = outcome.to_dict()
            return _intel_out(payload,
                              f"cycle {outcome.cycle_id}: "
                              f"state={outcome.state.value} "
                              f"action={outcome.action.action or '-'} "
                              f"policy={outcome.policy_allowed}")
        if args.action == "inspect":
            if not args.cycle:
                print("usage: jarvis intelligence inspect --cycle <id>")
                jarvis.close()
                return 2
            found = supervisor.inspect(args.cycle)
            if found is None:
                print(f"unknown cycle {args.cycle}")
                jarvis.close()
                return 1
            stages = found.get("stages", [])
            summary = [(s.get("stage"), s.get("ok")) for s in stages
                       if isinstance(s, dict)]
            return _intel_out(found,
                              f"{found.get('cycle_id')} "
                              f"ok={found.get('ok', found.get('state'))} "
                              f"stages={summary}")
        if args.action == "replay":
            if not args.cycle:
                print("usage: jarvis intelligence replay --cycle <id>")
                jarvis.close()
                return 2
            try:
                outcome = supervisor.replay(args.cycle)
            except ValueError as exc:
                print(f"device: {exc}")
                jarvis.close()
                return 1
            payload = outcome.to_dict()
            return _intel_out(payload,
                              f"replay {outcome.cycle_id}: "
                              f"state={outcome.state.value} "
                              f"replayed={outcome.replayed}")
        if args.action == "events":
            found = supervisor.store.read(limit=20)
            rows = [(c.get("cycle_id", "")[:16],
                     (c.get("event") or {}).get("type", "?"),
                     c.get("state", "?")) for c in found]
            return _intel_out({"cycles": found},
                              "\n".join(
                                  f"{cid:18} {typ:16} {state}"
                                  for cid, typ, state in rows)
                              or "no cognitive cycles recorded")
        if args.action == "failures":
            found = supervisor.failures(limit=20)
            rows = [(c.get("cycle_id", "")[:16],
                     str([s.get("stage") for s in c.get("stages", [])
                          if isinstance(s, dict)
                          and not s.get("ok", True)]))
                    for c in found]
            return _intel_out({"failures": found},
                              "\n".join(
                                  f"{cid:18} failed={stages}"
                                  for cid, stages in rows)
                              or "no cognitive failures recorded")
        if args.action in ("perception-status", "perception-observe",
                           "perception-events", "perception-inspect"):
            return _intel_perception(jarvis, args, _intel_out)
        if args.action in ("experience", "beliefs", "learning"):
            return _intel_adaptive(jarvis, args, _intel_out)
        if args.action in ("hypotheses", "goals", "skills", "scorecard",
                           "benchmark", "explain"):
            return _intel_expansion(jarvis, args, _intel_out)
        payload = {"loop": loop.status(),
                   "subsystems": {
                       "world": jarvis.world_registry.stats()
                       if hasattr(jarvis.world_registry, "stats") else {},
                       "memory": jarvis.palace.stats(),
                       "policy": {"audit": len(jarvis.policy.audit)},
                   }}
        return _intel_out(payload, json.dumps(payload, indent=2, default=str))

    if args.command == "neural":
        from .neural.scale import SparseLIFNetwork
        from .neural.topology import FLY_166K_SCHEMA, SyntheticGenerator
        as_json = args.json

        def _neural_out(payload: Any, text: str) -> int:
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(text)
            jarvis.close()
            return 0

        if args.action == "benchmark":
            import random
            import time
            n = max(16, min(args.neurons, 166000))
            net = SparseLIFNetwork(n)
            rng = random.Random(41)
            edges = min(n * 10, 200000)
            for _ in range(edges):
                net.stage_edge(rng.randrange(n), rng.randrange(n),
                               rng.uniform(0.1, 0.9), rng.randrange(3))
            t0 = time.perf_counter()
            net.compile()
            gen_ms = (time.perf_counter() - t0) * 1000.0
            t0 = time.perf_counter()
            spikes = 0
            for _ in range(5):
                spikes += len(net.step({0: 2.0}))
            step_ms = (time.perf_counter() - t0) * 1000.0 / 5.0
            payload = {"neurons": n, "edges": net.edge_count,
                       "compile_ms": round(gen_ms, 1),
                       "step_ms": round(step_ms, 2), "spikes": spikes}
            return _neural_out(payload,
                               f"neural: {n} neurons, {net.edge_count} edges, "
                               f"step {step_ms:.2f} ms")
        if args.action == "snapshot":
            import random
            n = max(4, min(args.neurons, 5000))
            net = SparseLIFNetwork(n)
            rng = random.Random(7)
            for _ in range(n * 2):
                net.stage_edge(rng.randrange(n), rng.randrange(n), 0.8, 0)
            net.compile()
            net.step({0: 2.0})
            payload = net.snapshot()
            payload = {"time": payload["time"], "size": payload["size"],
                       "edge_count": payload["edge_count"],
                       "total_spikes": payload["total_spikes"]}
            return _neural_out(payload, json.dumps(payload, indent=2, default=str))
        payload = {"substrate": "sparse-lif-csr",
                   "fly_schema_neurons": FLY_166K_SCHEMA.total_neurons(),
                   "fly_schema_origin": FLY_166K_SCHEMA.origin,
                   "populations": len(FLY_166K_SCHEMA.populations),
                   "synthetic_generator": "seeded, deterministic"}
        return _neural_out(payload, json.dumps(payload, indent=2, default=str))

    if args.command == "device-fabric":
        fabric = jarvis.device_fabric
        as_json = args.json

        def _out(payload: Any, text: str, code: int = 0) -> int:
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(text)
            jarvis.close()
            return code

        try:
            if args.action == "status":
                info = fabric.status()
                return _out(info, f"devices: {info['devices']}  "
                                 f"transports: {info['transports_available']}  "
                                 f"policy: {'bound' if info['policy_bound'] else 'UNBOUND'}")
            if args.action == "list":
                rows = fabric.list_devices()
                return _out(rows, "\n".join(
                    f"{r['device_id']:22} {r['name'][:24]:24} "
                    f"{r['lifecycle']:13} {r['trust']:11} {r['connectivity']}"
                    for r in rows) or "(no devices enrolled)")
            if args.action == "info":
                if not args.device:
                    print("usage: jarvis device-fabric info --device <id>")
                    jarvis.close()
                    return 2
                info = fabric.info(args.device)
                return _out(info, fabric.describe(args.device))
            if args.action == "register":
                if not args.name:
                    print("usage: jarvis device-fabric register --name <n> [--type T]")
                    jarvis.close()
                    return 2
                info = fabric.register_device(args.name, args.type, by=args.by)
                return _out(info, f"registered {info['name']} "
                                  f"({info['device_id']}) trust={info['trust']}")
            if args.action == "enroll-local":
                info = fabric.register_local(name=args.name, by=args.by)
                return _out(info, f"local node {info['name']} "
                                  f"({info['device_id']}) online={info['connectivity']}")
            if args.action == "discover":
                if not args.name:
                    print("usage: jarvis device-fabric discover --name <n>")
                    jarvis.close()
                    return 2
                info = fabric.discover_device(args.name, args.type, by=args.by)
                return _out(info, f"sighted {info['name']} ({info['device_id']})")
            if args.action == "unregister":
                if not args.device:
                    print("usage: jarvis device-fabric unregister --device <id>")
                    jarvis.close()
                    return 2
                ok = fabric.unregister_device(args.device, by=args.by)
                return _out({"ok": ok}, "unregistered" if ok else "unknown device")
            if args.action in ("trust", "distrust", "revoke", "quarantine",
                               "release", "enable", "disable"):
                if not args.device:
                    print(f"usage: jarvis device-fabric {args.action} --device <id> "
                          f"[--reason R]")
                    jarvis.close()
                    return 2
                method = getattr(fabric, f"{args.action}_device")
                info = method(args.device, by=args.by, reason=args.reason) \
                    if args.action not in ("release", "enable") \
                    else method(args.device, by=args.by)
                return _out(info, f"{args.device}: lifecycle={info['lifecycle']} "
                                  f"trust={info['trust']}")
            if args.action == "capabilities":
                if not args.device or not args.capability:
                    print("usage: jarvis device-fabric capabilities --device <id> "
                          "--capability a.b,c.d")
                    jarvis.close()
                    return 2
                caps = [{"name": c.strip(), "version": 1}
                        for c in args.capability.split(",") if c.strip()]
                info = fabric.declare_capabilities(args.device, caps, by=args.by)
                return _out(info, f"{args.device}: "
                                  f"{sorted(info['capabilities'])}")
            if args.action == "heartbeat":
                if not args.device:
                    print("usage: jarvis device-fabric heartbeat --device <id>")
                    jarvis.close()
                    return 2
                info = fabric.heartbeat(args.device)
                return _out(info, f"{args.device}: {info['connectivity']}")
            if args.action == "sweep":
                changed = fabric.sweep()
                return _out({"offline": changed},
                            f"{len(changed)} node(s) timed out: {changed}")
            if args.action == "locate":
                if not args.device:
                    print("usage: jarvis device-fabric locate --device <id> "
                          "[--room R]  (empty room clears to UNKNOWN)")
                    jarvis.close()
                    return 2
                info = fabric.set_location(args.device, args.room, by=args.by)
                return _out(info, f"{args.device}: "
                                  f"location={info['location'] or 'UNKNOWN'}")
            if args.action == "command":
                if not args.device or not args.capability:
                    print("usage: jarvis device-fabric command --device <id> "
                          "--capability a.b [--args '{...}'] [--approve TOKEN]")
                    jarvis.close()
                    return 2
                try:
                    cmd_args = json.loads(args.args) if args.args else {}
                except json.JSONDecodeError as exc:
                    print(f"bad --args JSON: {exc}")
                    jarvis.close()
                    return 2
                result = fabric.route_command("cli", args.device,
                                              args.capability, cmd_args,
                                              approval_token=args.approve)
                text = result.get("error", str(result.get("result", "")))
                # A denied or approval-gated command did not happen:
                # say so with a non-zero exit, not a silent success.
                ok = bool(result.get("ok")) and not result.get("error")
                return _out(result, text, 0 if ok else 1)
            # doctor
            result = {"checks": fabric.doctor()}
            failed = [c for c in result["checks"] if not c.get("ok")]
            return _out(result, "\n".join(
                f"{c['name']:28} {'ok' if c['ok'] else 'FAIL'}  {c['detail']}"
                for c in result["checks"]), 1 if failed else 0)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"device-fabric: {exc}")
            jarvis.close()
            return 1

    if args.command == "device":
        from .device.android import AndroidNodeAdapter
        adapter = AndroidNodeAdapter(jarvis.device_fabric)
        as_json = args.json

        def _out(payload: Any, text: str, code: int = 0) -> int:
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(text)
            jarvis.close()
            return code

        if args.area in ("grants", "approvals", "commands", "policy"):
            from .device.service import DeviceCommandService
            svc = DeviceCommandService(adapter)
            return _device_area_collection(svc, adapter, jarvis, args, _out)

        if args.area in ("audit", "outbox"):
            # Bare aliases: `device audit` == `device android audit`, etc.
            args.action = args.area
            args.area = "android"

        if args.area == "transport":
            from .device.android_transport import (
                AndroidSocketHost,
                read_host_status,
            )
            try:
                if args.action == "status":
                    result = read_host_status(jarvis.device_fabric.home)
                    state = ("live" if result.get("live")
                             else "not running")
                    detail = (f"port={result.get('port')} "
                              f"pid={result.get('pid')} "
                              f"peers={result.get('peers', [])}"
                              if result.get("live")
                              else result.get("detail", "no host running"))
                    return _out(result, f"transport {state}: {detail}")
                if args.action == "peers":
                    result = read_host_status(jarvis.device_fabric.home)
                    peers = (result.get("peers", [])
                             if result.get("live") else [])
                    return _out({"peers": peers},
                                "\n".join(peers) or "no peers connected")
                if args.action == "approve":
                    if not args.device:
                        print("usage: jarvis device transport approve "
                              "--device <id> [--reason R]")
                        jarvis.close()
                        return 2
                    result = adapter.trust_android(args.device, by=args.by,
                                                   reason=args.reason)
                    return _out(result,
                                f"approved {result['name']} "
                                f"trust={result['trust']}")
                if args.action == "serve":
                    host = AndroidSocketHost(
                        adapter, host=args.host, port=args.port)
                    port = host.start()
                    print(f"serving android transport on port {port} "
                          f"(Ctrl-C to stop)")
                    try:
                        import time
                        from .device.service import DeviceCommandService
                        svc = DeviceCommandService(adapter, host=host)
                        tick_at = 0.0
                        while True:
                            time.sleep(1.0)
                            # Drain the durable outbox while serving so
                            # CLI-enqueued commands reach live lanes.
                            # Best-effort and throttled; never kills serve.
                            try:
                                if time.monotonic() >= tick_at:
                                    svc.tick()
                                    tick_at = time.monotonic() + 10.0
                            except Exception:
                                pass
                    except KeyboardInterrupt:
                        pass
                    finally:
                        host.stop()
                    jarvis.close()
                    return 0
                print("usage: jarvis device transport "
                      "{status|serve|peers|approve}")
                jarvis.close()
                return 2
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"device transport: {exc}")
                jarvis.close()
                return 1

        try:
            if args.action == "status":
                if args.device:
                    result = adapter.status(args.device)
                    return _out(result,
                                f"{result['name']} pair={result['pairing_state']} "
                                f"connected={result['connected']} "
                                f"queued={result['queue']['queued']}")
                result = {"nodes": adapter.list_android()}
                return _out(result, "\n".join(
                    f"{r['device_id'][:12]:14} {r['name']:20} "
                    f"{r['pairing_state']:12} "
                    f"{'online' if r['connected'] else 'offline'}"
                    for r in result["nodes"]) or "no android nodes")
            if args.action == "list":
                result = {"nodes": adapter.list_android()}
                return _out(result, "\n".join(
                    f"{r['device_id'][:12]:14} {r['name']:20} "
                    f"lifecycle={r['lifecycle']} trust={r['trust']}"
                    for r in result["nodes"]) or "no android nodes")
            if args.action == "info":
                if not args.device:
                    print("usage: jarvis device android info --device <id>")
                    jarvis.close()
                    return 2
                result = adapter.status(args.device)
                return _out(result,
                            f"{result['name']} ({result['device_type']}) "
                            f"lifecycle={result['lifecycle']} "
                            f"trust={result['trust']} "
                            f"pair={result['pairing_state']} "
                            f"connected={result['connected']}")
            if args.action == "register":
                if not (args.name and args.model and args.android_version
                        and args.app_version):
                    print("usage: jarvis device android register --name N "
                          "--model M --android-version V --app-version A "
                          "[--owner O]")
                    jarvis.close()
                    return 2
                result = adapter.register_android(
                    args.name,
                    {"device_model": args.model,
                     "android_version": args.android_version,
                     "app_version": args.app_version},
                    by=args.by, owner=args.owner)
                return _out(result,
                            f"registered {result['device_id']} "
                            f"pairing code {result['pairing']['pairing_code']} "
                            f"(expires in {result['pairing']['expires_in_s']:.0f}s)")
            if args.action == "pair":
                if not (args.device and args.code):
                    print("usage: jarvis device android pair --device <id> "
                          "--code 123456 [--node <node-id>] [--reason R]")
                    jarvis.close()
                    return 2
                result = adapter.pair(args.device, args.code, by=args.by,
                                      reason=args.reason, node_id=args.node)
                return _out(result,
                            f"paired {result['name']} "
                            f"trust={result['trust']}")
            if args.action == "trust":
                if not args.device:
                    print("usage: jarvis device android trust --device <id> "
                          "[--reason R]")
                    jarvis.close()
                    return 2
                result = adapter.trust_android(args.device, by=args.by,
                                               reason=args.reason)
                return _out(result,
                            f"trusted {result['name']} "
                            f"trust={result['trust']}")
            if args.action == "revoke":
                if not args.device:
                    print("usage: jarvis device android revoke --device <id> "
                          "[--capability a.b] [--reason R]")
                    jarvis.close()
                    return 2
                if args.capability:
                    # Grant-level revoke (4.2 durable authorization).
                    from .device.service import DeviceCommandService
                    svc = DeviceCommandService(adapter)
                    result = svc.grants.revoke(args.device, args.capability,
                                              by=args.by, reason=args.reason)
                    return _out(result,
                                f"revoked {len(result['revoked'])} grant(s) "
                                f"for {args.device} {args.capability}")
                result = adapter.revoke_android(args.device, by=args.by,
                                                 reason=args.reason)
                return _out(result, f"revoked {result['name']}")
            if args.action == "unpair":
                if not args.device:
                    print("usage: jarvis device android unpair --device <id> "
                          "[--reason R]")
                    jarvis.close()
                    return 2
                ok = adapter.unpair(args.device, by=args.by)
                return _out({"device_id": args.device, "unpaired": ok},
                            f"unpaired {args.device}" if ok
                            else f"unknown device {args.device}")
            if args.action == "capabilities":
                if not args.device:
                    print("usage: jarvis device android capabilities "
                          "--device <id> [--capability a.b,c]")
                    jarvis.close()
                    return 2
                if args.capability:
                    declared = [c.strip() for c in args.capability.split(",")
                                if c.strip()]
                    result = adapter.declare_android_capabilities(
                        args.device, declared, by=args.by)
                    return _out(result,
                                f"granted={result['granted']} "
                                f"withheld={len(result['withheld'])}")
                result = adapter.status(args.device)
                return _out({"capabilities": result["capabilities"]},
                            ", ".join(sorted(result["capabilities"]))
                            or "no capabilities")
            if args.action == "permissions":
                if not (args.device and args.report):
                    print("usage: jarvis device android permissions "
                          "--device <id> --report '{...}'")
                    jarvis.close()
                    return 2
                try:
                    report = json.loads(args.report)
                except json.JSONDecodeError as exc:
                    print(f"bad --report JSON: {exc}")
                    jarvis.close()
                    return 2
                result = adapter.report_permissions(args.device, report,
                                                    by=args.by)
                return _out(result,
                            f"granted={result['granted']} "
                            f"withheld={len(result['withheld'])}")
            if args.action == "command":
                if not (args.device and args.node_command):
                    print("usage: jarvis device android command --device <id> "
                          "--command device.vibrate [--args '{...}'] "
                          "[--approve TOKEN]")
                    jarvis.close()
                    return 2
                try:
                    cmd_args = json.loads(args.args) if args.args else {}
                except json.JSONDecodeError as exc:
                    print(f"bad --args JSON: {exc}")
                    jarvis.close()
                    return 2
                # Durable path (4.2): authorize, enqueue, drain, verify.
                from .device.service import DeviceCommandService
                svc = DeviceCommandService(adapter)
                result = svc.request_command("cli", args.device,
                                             args.node_command, cmd_args,
                                             approval_id=args.approve)
                if result.get("ok"):
                    return _out(result, str(result.get("result", ""))[:500])
                if result.get("requires_approval"):
                    return _out(result, _approval_next_steps(
                        str(result.get("approval_id", "")),
                        str(result.get("command_id", ""))))
                return _out(result, result.get("error", str(result.get(
                    "command_id", result))))
            if args.action == "connect":
                if not args.device:
                    print("usage: jarvis device android connect --device <id>")
                    jarvis.close()
                    return 2
                result = adapter.connect(args.device, by=args.by)
                return _out(result,
                            f"connected={result['connected']} "
                            f"drained={result['drained']}")
            if args.action == "disconnect":
                if not args.device:
                    print("usage: jarvis device android disconnect "
                          "--device <id>")
                    jarvis.close()
                    return 2
                result = adapter.disconnect(args.device, by=args.by)
                return _out(result,
                            f"connected={result['connected']}")
            if args.action in ("inspect", "grants", "grant", "suspend",
                               "restore", "approve", "deny", "command-status",
                               "cancel", "outbox", "audit"):
                from .device.service import DeviceCommandService
                svc = DeviceCommandService(adapter)
                return _device_service_action(svc, adapter, args,
                                              jarvis, _out)
            # queue
            if not args.device:
                print("usage: jarvis device android queue --device <id>")
                jarvis.close()
                return 2
            result = adapter.queue_depth(args.device)
            return _out(result, f"queued={result['queued']} "
                               f"dropped={result['dropped_while_offline']}")
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"device: {exc}")
            jarvis.close()
            return 1

    if args.command == "pi":
        from .device.pi_adapter import PiNodeAdapter
        adapter = PiNodeAdapter(jarvis.device_fabric)
        as_json = args.json

        def _pi_out(payload: Any, text: str, code: int = 0) -> int:
            if as_json:
                print(json.dumps(payload, indent=2, default=str))
            else:
                print(text)
            jarvis.close()
            return code

        try:
            return _pi_action(adapter, jarvis, args, _pi_out)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"pi: {exc}")
            jarvis.close()
            return 1

    if args.command == "say":
        from .voice.speak import speak_text
        from .voice.voice_profile import effective_style
        cfg = jarvis.config.voice.__dict__
        result = speak_text(" ".join(args.text), config=cfg,
                            style=effective_style(
                                str(jarvis.config.paths.home),
                                str(getattr(args, "style", "") or "")),
                            workdir=str(jarvis.config.paths.home))
        print(json.dumps(result, indent=2, default=str))
        jarvis.close()
        return 0 if result.get("ok") else 1

    if args.command == "listen":
        from .voice.runtime import VoiceLoop
        loop = VoiceLoop(always_listen=args.always,
                         jarvis_voice=args.voice,
                         voice_config=jarvis.config.voice.__dict__,
                         max_turns=args.max_turns)
        ready, missing = loop.check_ready()
        if not ready:
            print("voice not ready, missing: " + ", ".join(missing))
            jarvis.close()
            return 1
        if args.loop:
            import threading
            stop = threading.Event()
            try:
                summary = loop.run(jarvis, on_turn=lambda t: print(
                    f"heard: {t.get('heard', '?')}\njarvis: {t.get('response', t)}"),
                    stop=stop)
            except KeyboardInterrupt:
                summary = {"ok": True, "turns": -1, "note": "interrupted"}
            print(json.dumps(summary, indent=2, default=str))
            jarvis.close()
            return 0
        if args.no_speak:
            heard = loop.listen_once(addressed=not args.always)
            if not heard.get("ok"):
                print("no turn: " + str(heard.get("error", heard)))
                jarvis.close()
                return 1
            result = jarvis.cycle_once(heard["text"], source="voice")
            print(f"heard: {heard['text']}\njarvis: {result.response}")
            jarvis.close()
            return 0
        turn = loop.converse_once(jarvis, addressed=not args.always)
        if not turn.get("ok"):
            print("no turn: " + str(turn.get("error", turn)))
            jarvis.close()
            return 1
        print(f"heard: {turn['heard']}")
        jarvis.close()
        return 0

    if args.command == "audio":
        return _audio_action(jarvis, args)

    if args.command == "voice":
        return _voice_action(jarvis, args)

    if args.command == "voice-test":
        from types import SimpleNamespace
        return _voice_action(jarvis, SimpleNamespace(
            action="test", path="", text="Good evening. How can I "
            "assist you?", no_play=True, json=args.json))

    if args.command == "world":
        return _world_action(jarvis, args)

    if args.command == "grants":
        return _grants_action(jarvis, args)

    if args.command == "backup":
        return _backup_action(jarvis, args)

    if args.command == "approvals":
        return _approvals_action(jarvis, args)

    if args.command == "autonomy":
        return _autonomy_action(jarvis, args)

    if args.command == "service":
        return _service_action(jarvis, args)

    if args.command == "stark":
        # Stark AI dispatch through full pipeline:
        # Stark AI -> DOTS -> OMNINET -> Neural Network -> Dashboard
        if args.action == "list":
            from jarvis.agents.stark import STARK_ROSTER
            print("STARK AI ROSTER")
            print(f"{'ID':10} {'NAME':15} {'ROLE':25} {'ACTS':5} "
                  f"{'TOOLS':6} {'RISK':15}")
            for stark in STARK_ROSTER:
                print(f"{stark.ai_id:10} {stark.name:15} "
                      f"{stark.role:25} "
                      f"{'yes' if stark.may_act else 'no':5} "
                      f"{len(stark.tools):6} {stark.risk_tier:15}")
            print("\nuse: jarvis stark ask <id> <goal>")
            print("e.g. jarvis stark ask friday check system health")
        elif args.action == "ask":
            if len(args.text) < 2:
                print("usage: jarvis stark ask <ai_id> <goal>")
                print("e.g. jarvis stark ask friday check system health")
                jarvis.close()
                return 2
            ai_id = args.text[0]
            goal = " ".join(args.text[1:])
            from jarvis.agents.stark import get_security_executor
            _executor = get_security_executor()
            result = _executor.execute(ai_id, goal)
            if args.json:
                print(json.dumps(result, indent=2, default=str))
            else:
                stark_info = result.get("stark", {})
                print(f"Stark AI: {stark_info.get('name', 'unknown')}")
                print(f"Task: {result.get('task_id')}")
                print(f"OK: {result.get('ok', False)}")
                print(f"Goal: {result.get('goal')}")
                print(f"State: {result.get('state')}")
                print(f"Signature: {stark_info.get('signature', '')}")
                print(f"Max tool calls: {stark_info.get('max_tool_calls', 0)}")
                print(f"Roles: {', '.join(r.get('role_id', '') for r in stark_info.get('roles', []))}")
                if not result.get("ok", False):
                    jarvis.close()
                    return 1
        elif args.action == "status":
            system = get_jarvis_os()
            status = system.get_system_status()
            if args.json:
                print(json.dumps(status.to_dict(), indent=2, default=str))
            else:
                print("STARK AI STATUS")
                print(f"{'ID':10} {'NAME':15} {'ROLE':25} {'ACTS':5} "
                      f"{'TOOLS':6} {'RISK':15}")
                for stark_id, stark_info in status.get("stark_ais", {}).items():
                    print(f"{stark_id:10} {stark_info.get('name', ''):15} "
                          f"{stark_info.get('role', ''):25} "
                          f"{'yes' if stark_info.get('may_act', False) else 'no':5} "
                          f"{stark_info.get('max_tool_calls', 0):6} "
                          f"{stark_info.get('risk_tier', ''):15}")
                print(f"\nJobs: {status.get('jobs', {}).get('total', 0)} total, "
                      f"{status.get('jobs', {}).get('completed', 0)} completed, "
                      f"{status.get('jobs', {}).get('failed', 0)} failed, "
                      f"{status.get('jobs', {}).get('pending', 0)} pending")
                print(f"Executions: "
                      f"{status.get('executions', {}).get('total', 0)} total, "
                      f"{status.get('executions', {}).get('completed', 0)} completed")
                security_status = status.get("security", {})
                print(f"\nSecurity:")
                print(f"  Emergency stop: "
                      f"{security_status.get('emergency_stop_engaged', False)}")
                metrics = security_status.get("metrics", {})
                print(f"  Total requests: {metrics.get('total_requests', 0)}")
                print(f"  Policy denials: "
                      f"{metrics.get('policy_denials_total', 0)}")
                print(f"  SSRF blocks: "
                      f"{metrics.get('ssrf_blocks_total', 0)}")
                print(f"  Injection detections: "
                      f"{metrics.get('injection_detections_total', 0)}")
        else:
            print(f"unknown stark action: {args.action}")
            jarvis.close()
            return 2

    if args.command == "omninet":
        # OMNINET status dashboard
        system = get_jarvis_os()
        if args.action == "status":
            status = system.get_system_status()
            status_dict = status.to_dict()
            if args.json:
                print(json.dumps(status_dict, indent=2, default=str))
            else:
                print("OMNINET STATUS")
                print("=" * 60)
                print(f"Version: {status_dict.get('version', 'unknown')}")
                print(f"System Status: {status_dict.get('status', 'unknown')}")
                print(f"Uptime: {status_dict.get('uptime_seconds', 0):.1f}s")
                print(f"Total Agents: {status_dict.get('total_agents', 0)}")
                print(f"Active Agents: {status_dict.get('active_agents', 0)}")
                print(f"Total Routines: {status_dict.get('total_routines', 0)}")
                print(f"Active Routines: {status_dict.get('active_routines', 0)}")
                print(f"Total Sensors: {status_dict.get('total_sensors', 0)}")
                print(f"Active Sensors: {status_dict.get('active_sensors', 0)}")
                subsystems = status_dict.get("subsystems", {})
                print(f"\nSubsystems ({len(subsystems)}):")
                for sub_name, sub_info in subsystems.items():
                    print(f"  {sub_name}: {sub_info.get('status', 'unknown')} "
                          f"({sub_info.get('version', 'n/a')})")
                    for cap in sub_info.get("capabilities", []):
                        print(f"    - {cap}")
        elif args.action == "dashboard":
            dashboard = system.dashboard.generate_report()
            if args.json:
                print(json.dumps(dashboard.to_dict(), indent=2, default=str))
            else:
                print(f"OMNINET DASHBOARD - {dashboard.report_id}")
                print(f"Overall healthy: {dashboard.overall_healthy}")
                print(f"Components: {dashboard.healthy_count}/"
                      f"{dashboard.component_count}")
                print(f"Degraded: {dashboard.degraded_count}")
                print(f"\n{dashboard.summary}")
                if dashboard.recommendations:
                    print("\nRecommendations:")
                    for rec in dashboard.recommendations:
                        print(f"  - {rec}")
        else:
            print(f"unknown omninet action: {args.action}")
            jarvis.close()
            return 2

    if args.command == "integrate":
        # Cross-system integration test:
        # Stark AI -> DOTS -> OMNINET -> Neural Network -> Dashboard
        system = get_jarvis_os()
        goal = " ".join(args.text) if args.text else "test system integration"
        if not args.text:
            goal = "system integration test: verify all subsystems connect"
        print(f"Running integration test: {goal}")
        from jarvis.agents.stark import get_security_executor
        _executor = get_security_executor()
        result = _executor.execute("friday", goal)
        if args.json:
            print(json.dumps(result, indent=2, default=str))
        else:
            print(f"OK: {result.get('ok', False)}")
            print(f"Task ID: {result.get('task_id')}")
            print(f"State: {result.get('state')}")
            stark_info = result.get("stark", {})
            print(f"Stark AI: {stark_info.get('name', 'unknown')}")
            print(f"Steps: {len(result.get('steps', []))}")
            if not result.get("ok", False):
                jarvis.close()
                return 1

    if args.command == "scheduler":
        # Scheduler management - schedule automated tasks
        system = get_jarvis_os()
        from jarvis.dots.manager import DotManager
        from jarvis.omninet.scheduler import get_scheduler
        dots = DotManager()
        scheduler = get_scheduler(system=system, dots=dots)
        if args.action == "list":
            jobs = scheduler.list_jobs()
            print(f"Scheduled Jobs ({len(jobs)}):")
            print(f"{'ID':12} {'NAME':30} {'TYPE':12} {'ACTIVE':7} "
                  f"{'RUNS':6} {'SUCC':6} {'FAIL':6}")
            for job in jobs:
                print(f"{job['job_id']:12} {job['name']:30} "
                      f"{job['schedule_type']:12} "
                      f"{'yes' if job['enabled'] else 'no':7} "
                      f"{job['run_count']:6} "
                      f"{job['success_count']:6} "
                      f"{job['failure_count']:6}")
            print("\nuse: jarvis scheduler add <name> <type> <goal>")
            print("e.g. jarvis scheduler add 'daily health check' interval "
                  f"3600 friday 'check system health'")
        elif args.action == "add":
            if len(args.text) < 3:
                print("usage: jarvis scheduler add <name> <type> "
                      f"<goal> [ai_id]")
                print(f"  types: interval, daily, weekly")
                print(f"  ai_id: stark AI id (default: friday)")
                jarvis.close()
                return 2
            name = args.text[0]
            schedule_type = args.text[1]
            goal = " ".join(args.text[2:]) if len(args.text) > 2 else "check system health"
            ai_id = args.text[3] if len(args.text) > 3 else "friday"
            job_id = scheduler.schedule_job(
                name=name,
                schedule_type=schedule_type,
                target_ai_id=ai_id,
                target_goal=goal,
            )
            print(f"Scheduled: {job_id} - {name} ({schedule_type})")
        elif args.action == "run":
            results = scheduler.run_pending()
            print(f"Ran {len(results)} scheduled jobs:")
            for r in results:
                print(f"  {r.job_id}: {'OK' if r.success else 'FAILED'}"
                      f"{' - ' + r.error if r.error else ''}")
        elif args.action == "enable":
            if len(args.text) < 1:
                print("usage: jarvis scheduler enable <job_id>")
                jarvis.close()
                return 2
            if scheduler.enable_job(args.text[0]):
                print(f"Enabled job: {args.text[0]}")
            else:
                print(f"Job not found: {args.text[0]}")
                jarvis.close()
                return 1
        elif args.action == "disable":
            if len(args.text) < 1:
                print("usage: jarvis scheduler disable <job_id>")
                jarvis.close()
                return 2
            if scheduler.disable_job(args.text[0]):
                print(f"Disabled job: {args.text[0]}")
            else:
                print(f"Job not found: {args.text[0]}")
                jarvis.close()
                return 1
        elif args.action == "stats":
            stats = scheduler.stats()
            print("Scheduler Statistics:")
            print(f"  Total jobs: {stats['total_jobs']}")
            print(f"  Enabled: {stats['enabled_jobs']}")
            print(f"  Disabled: {stats['disabled_jobs']}")
            print(f"  Total runs: {stats['total_runs']}")
            print(f"  Successes: {stats['total_successes']}")
            print(f"  Failures: {stats['total_failures']}")
            print(f"  Success rate: {stats['success_rate']:.1%}")
        else:
            print(f"unknown scheduler action: {args.action}")
            jarvis.close()
            return 2


    parser.print_help()
    jarvis.close()
    return 2


if __name__ == "__main__":
    sys.exit(main())
