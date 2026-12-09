"""The orchestrator: one long-lived omp session, in its own Tern tab, that drives the other agents.

It is an agent like the others (same record, same state detection, same typing into its tab), with
these differences:
- its instructions are ORCHESTRATOR_RULES;
- it runs in a directory of its own, whose `.omp/mcp.json` gives it the agent-bridge tools;
- it is locked down, because text from a phone reaches it: only read-only built-in tools, no other
  MCP server (`server.ORCHESTRATOR_OMP_FLAGS`), and no `press_keys` or `stop_agent` (`.omp/config.yml`),
  so it cannot run commands, answer an agent's approval prompt, or delete an agent's work.

Remote front ends (Telegram) talk to it with `send`; the user can also watch it, or type into it, in Tern.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import server, store

NAME = "orchestrator"

# The registered names omp gives agent-bridge's tools: mcp__<server>_<tool>, lowercased, `-` → `_`.
DENIED_TOOLS = ("mcp__agent_bridge_press_keys", "mcp__agent_bridge_stop_agent")


def home() -> Path:
    return store.STATE / NAME


def exists() -> bool:
    """True when the orchestrator's record exists. A record of that name that is not the orchestrator is refused."""
    if not store.task_file(NAME).exists():
        return False
    if store.load(NAME).get("role") != NAME:
        raise RuntimeError(f"an agent named {NAME!r} exists but is not the orchestrator; stop or rename it first")
    return True


def send(message: str, server_command: list[str], model: str | None = None) -> str:
    """Deliver a user message to the orchestrator, starting its session on first use."""
    if not message.strip():
        raise ValueError("message is empty")
    _write_config(home(), server_command)  # every time: a reinstalled agent-bridge moves its own path
    if exists():
        return server.send_message(NAME, message)["delivered"]
    _start(message, model)
    return "started the orchestrator with this message"


def _start(message: str, model: str | None) -> None:
    cwd = home()
    resolved_model, thinking = server.models.resolve("omp", model, None)
    session_dir = store.SESSIONS / NAME
    session_dir.mkdir(parents=True, exist_ok=True)
    t = {
        "name": NAME,
        "role": NAME,
        "engine": "omp",
        "repo": None,
        "cwd": str(cwd),
        "branch": None,
        "base_sha": None,
        "isolation": None,
        "adopted": False,
        "model": resolved_model,
        "thinking": thinking,
        "auto_approve": False,
        "task": message,
        "created_at": time.time(),
        "session_dir": str(session_dir),
        "session_file": None,
        "session_id": None,
        "block": None,
    }
    server.launch(t, message, resume=False)


def _write_config(cwd: Path, server_command: list[str]) -> None:
    """The agent-bridge tools for the orchestrator's sessions, and the tools they may not call."""
    store.ensure_dirs()
    (cwd / ".omp").mkdir(parents=True, exist_ok=True)
    mcp = {"mcpServers": {"agent-bridge": {"command": server_command[0], "args": server_command[1:]}}}
    store.write_json(cwd / ".omp/mcp.json", mcp)
    denied = "".join(f"    {tool}: deny\n" for tool in DENIED_TOOLS)
    config = "# Written by agent-bridge: phone messages reach this session.\ntools:\n  approval:\n" + denied
    (cwd / ".omp/config.yml").write_text(config, encoding="utf-8")
