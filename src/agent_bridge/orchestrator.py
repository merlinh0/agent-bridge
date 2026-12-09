"""The orchestrator: one long-lived omp session, in its own Tern tab, that drives the other agents.

It is an agent like the others (same record, same state detection, same typing into its tab), with
two differences: its instructions are ORCHESTRATOR_RULES, and it runs in a directory of its own
whose `.omp/mcp.json` gives it the agent-bridge tools. Remote front ends (Telegram) talk to it with
`send`; the user can also watch it, or type into it, in Tern.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import server, store

NAME = "orchestrator"


def home() -> Path:
    return store.STATE / NAME


def exists() -> bool:
    return store.task_file(NAME).exists()


def send(message: str, server_command: list[str], model: str | None = None) -> str:
    """Deliver a user message to the orchestrator, starting its session on first use."""
    if not message.strip():
        raise ValueError("message is empty")
    if exists():
        return server.send_message(NAME, message)["delivered"]
    _start(message, server_command, model)
    return "started the orchestrator with this message"


def _start(message: str, server_command: list[str], model: str | None) -> None:
    cwd = home()
    _write_mcp_config(cwd, server_command)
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


def _write_mcp_config(cwd: Path, server_command: list[str]) -> None:
    """Give the orchestrator's sessions, and only them, the agent-bridge tools."""
    store.ensure_dirs()
    config = {"mcpServers": {"agent-bridge": {"command": server_command[0], "args": server_command[1:]}}}
    (cwd / ".omp").mkdir(parents=True, exist_ok=True)
    store.write_json(cwd / ".omp/mcp.json", config)
