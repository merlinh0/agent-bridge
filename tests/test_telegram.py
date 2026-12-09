"""Telegram transport helpers and the orchestrator session."""

from __future__ import annotations

import http.client
import io
import json
import os
import urllib.error
import urllib.request

import pytest
from conftest import say

from agent_bridge import orchestrator, server, store, telegram

TOKEN = "123456789:AAF-secret_token_0123456789abcdef"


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
    assert telegram.read_token({"AGENT_BRIDGE_TELEGRAM_TOKEN": f" {TOKEN} "}) == TOKEN


def test_a_malformed_token_is_refused_without_being_shown():
    bad = "123456789:AAF secret pasted with a space"
    with pytest.raises(RuntimeError, match="does not look like one from @BotFather") as caught:
        telegram.read_token({"AGENT_BRIDGE_TELEGRAM_TOKEN": bad})
    assert bad not in str(caught.value)


def test_protocol_errors_never_reveal_the_token(monkeypatch):
    def invalid(request, timeout):
        raise http.client.InvalidURL(f"URL can't contain control characters. {request.full_url!r}")

    monkeypatch.setattr(urllib.request, "urlopen", invalid)

    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("getMe", {})

    assert TOKEN not in str(caught.value) and "InvalidURL" in str(caught.value)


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
    assert argv[argv.index("--tools") + 1] == "read,grep,glob"
    assert argv[argv.index("--only-mcp") + 1] == "agent-bridge"
    assert argv[argv.index("--approval-mode") + 1] == "write"
    assert argv[-2:] == ["--", "Plan the CSV export"]
    mcp = json.loads((orchestrator.home() / ".omp/mcp.json").read_text())
    assert mcp == {"mcpServers": {"agent-bridge": {"command": "/opt/bin/agent-bridge", "args": ["serve"]}}}
    config = (orchestrator.home() / ".omp/config.yml").read_text()
    assert "mcp__agent_bridge_press_keys: deny" in config and "mcp__agent_bridge_stop_agent: deny" in config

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


def test_no_agent_can_take_the_orchestrators_name(state, fake_tern, repo):
    started = server.start_agent(repo=str(repo), task="x", name="orchestrator")

    assert started["name"] == "orchestrator-2"


def test_a_foreign_record_named_orchestrator_is_refused(state, fake_tern):
    store.save({"name": "orchestrator", "engine": "omp", "cwd": "/tmp", "created_at": 0})

    with pytest.raises(RuntimeError, match="is not the orchestrator"):
        orchestrator.send("hello", ["agent-bridge", "serve"])
    assert fake_tern.submitted == [] and fake_tern.spawned == []


def test_unpair_is_refused_while_the_bot_runs(state, capsys):
    from agent_bridge import cli

    (store.STATE / "telegram.pid").write_text(str(os.getpid()))
    (store.STATE / "telegram.json").write_text('{"user_id": 1, "chat_id": 1, "offset": 0}')

    with pytest.raises(SystemExit, match="the bot is running"):
        cli.main(["telegram", "--unpair"])
    assert (store.STATE / "telegram.json").exists()

    (store.STATE / "telegram.pid").write_text("999999999")  # stale: that process is gone
    cli.main(["telegram", "--unpair"])
    assert not (store.STATE / "telegram.json").exists()


def test_file_download_never_reveals_the_token_and_caps_the_size(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b'{"description": "Not Found"}'))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_download(TOKEN)("voice/file_1.oga")
    assert TOKEN not in str(caught.value) and "404" in str(caught.value)

    class Huge(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: Huge(b"x" * (telegram.MAX_FILE + 10)))
    with pytest.raises(telegram.TelegramError, match="larger than the 20 MB"):
        telegram.http_download(TOKEN)("voice/file_1.oga")


def test_voice_reports_what_is_missing(state, monkeypatch):
    from agent_bridge import voice

    monkeypatch.setattr(voice.shutil, "which", lambda name: None)

    assert voice.find() is None
    assert [need.split(":")[0] for need in voice.missing()] == ["whisper.cpp", "ffmpeg", "the speech models"]


def test_a_download_cut_short_is_refused(monkeypatch):
    class Short(io.BytesIO):
        length = 600  # the server announced 1000 bytes and closed after 400

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: Short(b"x" * 400))

    with pytest.raises(telegram.TelegramError, match="IncompleteRead"):
        telegram.http_download(TOKEN)("voice/file_1.oga")


def test_model_download_rejects_a_truncated_or_altered_file(state, monkeypatch):
    from agent_bridge import voice

    class Body(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(voice, "MODELS", (voice.Model("m.bin", "https://example.invalid/m.bin", "0" * 64, 10),))
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: Body(b"short"))

    with pytest.raises(RuntimeError, match="incomplete or altered"):
        voice.download_models(lambda *_: None)
    assert list((store.STATE / "models").iterdir()) == []
