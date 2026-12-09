"""Telegram transport helpers and the orchestrator session."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest
from conftest import say

from agent_bridge import orchestrator, server, store, telegram

TOKEN = "123456:SECRET-token"


def test_http_errors_never_reveal_the_token(monkeypatch):
    def refuse(request, timeout):
        body = io.BytesIO(json.dumps({"ok": False, "description": "Unauthorized"}).encode())
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, body)

    monkeypatch.setattr(urllib.request, "urlopen", refuse)

    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("getMe", {})

    assert caught.value.status == 401
    assert "Unauthorized" in str(caught.value)
    assert TOKEN not in str(caught.value) and caught.value.__cause__ is None and caught.value.__suppress_context__


def test_network_errors_never_reveal_the_token(monkeypatch):
    def offline(request, timeout):
        raise urllib.error.URLError(OSError("nodename nor servname provided"))

    monkeypatch.setattr(urllib.request, "urlopen", offline)

    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("getUpdates", {"timeout": 10})

    assert TOKEN not in str(caught.value) and "nodename" in str(caught.value)


def test_token_from_environment_first(monkeypatch):
    assert telegram.read_token({"AGENT_BRIDGE_TELEGRAM_TOKEN": " abc "}) == "abc"


def test_chunks_split_at_line_breaks_within_the_limit():
    text = "\n".join(f"line {i}" for i in range(2000))

    parts = telegram.chunks(text, size=1000)

    assert all(len(p) <= 1000 for p in parts)
    assert "\n".join(parts) == text
    assert telegram.chunks("x" * 2500, size=1000) == ["x" * 1000, "x" * 1000, "x" * 500]


def test_orchestrator_starts_once_with_its_own_rules_and_tools(state, fake_tern):
    command = ["/opt/bin/agent-bridge", "serve"]

    first = orchestrator.send("Plan the CSV export", command)

    t = store.load("orchestrator")
    argv = fake_tern.spawned[-1]
    assert first == "started the orchestrator with this message"
    assert t["role"] == "orchestrator" and t["cwd"] == str(orchestrator.home())
    assert server.ORCHESTRATOR_RULES in argv and server.AGENT_RULES not in argv
    assert argv[-2:] == ["--", "Plan the CSV export"]
    mcp = json.loads((orchestrator.home() / ".omp/mcp.json").read_text())
    assert mcp == {"mcpServers": {"agent-bridge": {"command": "/opt/bin/agent-bridge", "args": ["serve"]}}}

    with pytest.raises(RuntimeError, match="starting"):  # no transcript yet: it may show a startup dialog
        orchestrator.send("Go", command)
    say(t, "user", text="Plan the CSV export")
    say(t, "assistant", "stop", "Plan: one agent on reports. Go?")

    second = orchestrator.send("Go", command)

    assert second == "typed into live session"
    assert fake_tern.submitted == [(t["block"], "Go")]
    assert len(fake_tern.spawned) == 1


def test_orchestrator_refuses_an_empty_message(state, fake_tern):
    with pytest.raises(ValueError, match="empty"):
        orchestrator.send("  ", ["agent-bridge", "serve"])
    assert fake_tern.spawned == []
