"""Fixtures: a throwaway state directory, a git repository, and a fake Tern.

No test talks to a real terminal, omp or Claude Code.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_bridge import accounts, agents, checkouts, server, store, tern
from agent_bridge.models import Models

CATALOG = [
    {
        "provider": "acme",
        "id": "small-1",
        "selector": "acme/small-1",
        "kind": "chat",
        "thinking": ["low", "high"],
        "cost": {"input": 0.1, "output": 0.5},
    },
    {
        "provider": "acme",
        "id": "mid-1",
        "selector": "acme/mid-1",
        "kind": "chat",
        "thinking": ["low", "medium", "high"],
        "cost": {"input": 1, "output": 5},
    },
    {
        "provider": "other",
        "id": "big-1",
        "selector": "other/big-1",
        "kind": "chat",
        "thinking": ["low", "medium", "high"],
        "cost": {"input": 5, "output": 25},
    },
]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def say(agent: dict, role: str, stop: str | None = None, text: str = "") -> None:
    """Append a message to an omp agent's transcript."""
    directory = Path(agent["session_dir"])
    path = next(iter(directory.glob("*.jsonl")), directory / "session.jsonl")
    entry = {"type": "message", "message": {"role": role, "stopReason": stop, "content": [{"type": "text", "text": text}]}}
    with path.open("a") as f:
        f.write(json.dumps(entry) + "\n")


@pytest.fixture
def state(tmp_path, monkeypatch):
    root = tmp_path / "state"
    for name, value in (
        ("STATE", root),
        ("TASKS", root / "tasks"),
        ("WORKTREES", root / "worktrees"),
        ("SESSIONS", root / "sessions"),
        ("SCREENSHOTS", root / "screenshots"),
        ("CONFIRM", root / "confirm"),
        ("CONFIG", root / "config.json"),
        ("LEDGER", root / "ledger.jsonl"),
        ("LEDGER_LOCK", root / "ledger.lock"),
    ):
        monkeypatch.setattr(store, name, value)
    monkeypatch.setattr(server, "models", Models())
    monkeypatch.setattr(Models, "catalog", lambda self, refresh=False: CATALOG)
    monkeypatch.setattr(Models, "omp_roles", lambda self: {})  # never the developer's own omp config
    monkeypatch.setattr(accounts, "account_for", lambda repo: None)  # nor their git identity or gh logins
    monkeypatch.setattr(
        agents, "_gh", lambda *args, **kw: (_ for _ in ()).throw(RuntimeError("no gh in tests"))
    )  # never the real one
    monkeypatch.setattr(server, "RESTART_GRACE_SECONDS", 0)
    monkeypatch.setattr(server, "GATE_READY_SECONDS", 0.3)  # a desk agent's gate says it has loaded at once, or never
    monkeypatch.setattr(server, "GATE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(server, "GATE_SETTLE_SECONDS", 0)
    monkeypatch.setattr(checkouts, "BACKEND", "worktree")  # CI has no ovnfs; its own calls are checked live
    store.ensure_dirs()
    return root


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "app.py").write_text("print('hi')\n")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "init")
    return path


class FakeTern:
    """Stands in for the `tern` module functions the server calls."""

    def __init__(self) -> None:
        self.blocks: dict[int, dict] = {}
        self.programs: dict[int, str] = {}
        self.pids: dict[int, int] = {}
        self.spawned: list[list[str]] = []
        self.submitted: list[tuple[int, str]] = []
        self.pressed: list[tuple[int, list[str]]] = []
        self.closed: list[int] = []
        self.closed_in: list[tuple[int, str | None]] = []  # (block, the window it was closed in)
        self.window = ""  # the window its tabs are made in
        self.gate = True  # a desk agent's confirm_gate.ts loads; False: omp starts without it, as it does when it fails to
        self._next = 100

    def add(self, program: str, **fields) -> int:
        self._next += 1
        block = self._next
        self.blocks[block] = {"id": block, "live": True, "exited": None, "session": "s", "window": "", "cwd": "/", **fields}
        self.programs[block] = program
        self.pids[block] = 40000 + block
        return block

    def scan(self) -> dict[int, dict]:
        return {k: dict(v) for k, v in self.blocks.items()}

    def spawn_tab(self, session, cwd, argv, title) -> int:
        self.spawned.append(argv)
        command, env = list(argv), {}
        if Path(command[0]).name == "env":  # `env NAME=value … program`: the program is what runs, with those variables
            command.pop(0)
            while "=" in command[0]:
                name, _, value = command.pop(0).partition("=")
                env[name] = value
        block = self.add(Path(command[0]).name, cwd=str(cwd), window=self.window)
        if self.gate and "-e" in command and command[command.index("-e") + 1].endswith("confirm_gate.ts"):
            # What the gate does once omp has loaded it: say that the session started, with the pid of the process it is in.
            agent = env["AGENT_BRIDGE_AGENT"]
            ready = {"agent": agent, "pid": self.pids[block], "at": "2026-01-01T00:00:00.000Z"}
            (Path(env["AGENT_BRIDGE_CONFIRM_DIR"]) / f"{agent}.ready").write_text(json.dumps(ready))
        return block

    def foreground(self, block, window) -> list[str]:
        return [self.programs[block]] if block in self.programs else []

    def foreground_pid(self, block, window) -> int | None:
        return self.pids.get(block) if block in self.blocks else None

    def submit(self, block, window, text) -> None:
        self.submitted.append((block, text))

    def press(self, block, window, keys) -> None:
        self.pressed.append((block, keys))

    def close(self, block, window) -> bool:
        self.closed.append(block)
        self.closed_in.append((block, window))
        return self.blocks.pop(block, None) is not None


@pytest.fixture
def fake_tern(monkeypatch):
    fake = FakeTern()
    for name in ("scan", "spawn_tab", "foreground", "foreground_pid", "submit", "press", "close"):
        monkeypatch.setattr(tern, name, getattr(fake, name))
    monkeypatch.setattr(server, "OMP", "/usr/local/bin/omp")
    monkeypatch.setattr(server, "CLAUDE", "/usr/local/bin/claude")
    return fake
