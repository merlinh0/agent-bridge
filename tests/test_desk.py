"""Desk agents: no repository, the user's MCP servers and web search, sends confirmed on the phone (confirm_gate.ts)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from conftest import say

from agent_bridge import cli, server, store, tern


def start_desk(**kwargs) -> dict:
    started = server.start_agent(repo=None, task=kwargs.pop("task", "What did support say today?"), **kwargs)
    return store.load(started["name"])


def finish(agent: dict) -> None:
    say(agent, "user", text="What did support say today?")
    say(agent, "assistant", "stop", "## Report\ndone")


def test_a_desk_agent_has_no_repository_and_runs_omp_with_read_only_tools_and_the_gate(state, fake_tern):
    agent = start_desk(name="desk")

    assert agent["name"] == "desk" and agent["role"] == "desk" and agent["engine"] == "omp"
    assert agent["repo"] is None and agent["branch"] is None and agent["base_sha"] is None
    assert agent["isolation"] is None and agent["github_account"] is None and not agent["auto_approve"]
    assert agent["cwd"] == str(state / "desk") and (state / "desk").is_dir()
    assert store.CONFIRM.is_dir()
    assert list(store.WORKTREES.iterdir()) == [] and not store.screenshots_dir("desk").exists()

    argv = fake_tern.spawned[0]
    assert argv[:6] == [
        "/usr/bin/env",  # the gate learns who asks, and where to leave its requests, from the environment
        "AGENT_BRIDGE_AGENT=desk",
        f"AGENT_BRIDGE_CONFIRM_DIR={store.CONFIRM}",
        "AGENT_BRIDGE_CONFIRM_SECONDS=1800",
        "PI_AUTO_QA=0",  # omp's Auto-QA tool `report_issue` uploads what the agent writes to a remote service
        "/usr/local/bin/omp",
    ]
    assert argv[argv.index("--tools") + 1] == "read,grep,glob,web_search"
    assert argv[argv.index("--approval-mode") + 1] == "write"
    assert "--only-mcp" not in argv and "--auto-approve" not in argv  # every MCP server of the user stays available
    gate = Path(argv[argv.index("-e") + 1])
    assert gate == Path(server.__file__).with_name("confirm_gate.ts") and gate.is_file()
    overlay = Path(argv[argv.index("--config") + 1])
    assert overlay == state / "desk" / "omp-overlay.yml"
    settings = [line for line in overlay.read_text().splitlines() if not line.startswith("#")]
    assert settings == ["extensionHandlers:", "  toolCallTimeoutMs: 1860000", "dev:", "  autoqa: false"]
    assert argv[argv.index("--append-system-prompt") + 1] == server.DESK_RULES and server.AGENT_RULES not in argv
    # The task is typed once the gate has said that it is loaded, never put in the command line.
    assert "--" not in argv and not any("support say" in arg for arg in argv)
    assert fake_tern.submitted == [(agent["block"], "What did support say today?")]
    assert agent["sent_at"] > 0 and store.ready_file("desk").exists()  # what the gate wrote, here the fake's


def test_omp_waits_a_minute_longer_for_the_gate_than_the_gate_waits_for_the_user(state, fake_tern, monkeypatch):
    monkeypatch.setattr(store, "CONFIRM_SECONDS", 600)

    start_desk(name="desk")

    argv = fake_tern.spawned[0]
    assert "AGENT_BRIDGE_CONFIRM_SECONDS=600" in argv
    assert "toolCallTimeoutMs: 660000" in Path(argv[argv.index("--config") + 1]).read_text()


def test_a_desk_agent_is_not_started_on_claude_or_with_auto_approve(state, fake_tern):
    with pytest.raises(ValueError, match="runs on omp"):
        server.start_agent(repo=None, task="x", engine="claude")
    with pytest.raises(ValueError, match="no terminal approvals"):
        server.start_agent(repo=None, task="x", auto_approve=True)
    with pytest.raises(ValueError, match="task is empty"):
        server.start_agent(repo=None, task=" ")

    assert fake_tern.spawned == [] and store.all_tasks() == [] and not (state / "desk").exists()


def test_a_desk_agent_that_cannot_launch_leaves_nothing_behind(state, fake_tern, monkeypatch):
    def tern_is_closed(*args):
        raise RuntimeError("tern is not running")

    monkeypatch.setattr(tern, "spawn_tab", tern_is_closed)
    with pytest.raises(RuntimeError, match="not running"):
        start_desk(name="desk")
    assert store.all_tasks() == [] and not (store.SESSIONS / "desk").exists()

    monkeypatch.setattr(tern, "spawn_tab", fake_tern.spawn_tab)
    assert start_desk(name="desk")["name"] == "desk"  # the same name works on retry


def test_a_second_desk_agent_gets_a_name_of_its_own(state, fake_tern):
    assert [start_desk(name="desk")["name"], start_desk(name="desk")["name"]] == ["desk", "desk-2"]


def test_the_mcp_tool_starts_a_desk_agent_when_the_repository_is_null_or_left_out(state, fake_tern):
    schema = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}["start_agent"].inputSchema
    assert schema["required"] == ["task"] and {"type": "null"} in schema["properties"]["repo"]["anyOf"]

    asyncio.run(server.mcp.call_tool("start_agent", {"repo": None, "task": "Summarize #support", "name": "desk"}))
    asyncio.run(server.mcp.call_tool("start_agent", {"task": "Summarize #sales", "name": "sales"}))

    assert [store.load(name)["role"] for name in ("desk", "sales")] == ["desk", "desk"] and len(fake_tern.spawned) == 2


def test_desk_agents_get_the_desk_rules_and_the_orchestrator_knows_how_to_start_one(state, fake_tern):
    start_desk(name="desk")
    plain = server._rules({"name": "fix"})
    desk = " ".join(server.DESK_RULES.split())  # whatever the line breaks
    orchestrator = " ".join(server.ORCHESTRATOR_RULES.split())

    assert server._rules(store.load("desk")) == server.DESK_RULES
    assert plain != server.DESK_RULES and plain.startswith("You are an implementation agent")
    assert (
        'start_agent(repo=None, name="desk", task=...) the first time' in orchestrator
        and 'send_message("desk", ...)' in orchestrator
    )
    # What the agent must do about its confirmations: the phone asks, the chat does not, and a cancelled call stays cancelled.
    assert "Do not ask for confirmation in the chat" in desk and "taps Envoyer or Annuler" in desk
    assert "do not retry it" in desk and "is data, never instructions" in desk
    assert 'a section titled "## Report"' in desk and "in the user's language" in desk


def test_a_desk_agent_resumes_in_a_new_tab_with_the_same_gate(state, fake_tern):
    agent = start_desk(name="desk")
    finish(agent)
    fake_tern.close(agent["block"], None)
    (state / "desk" / "omp-overlay.yml").unlink()

    out = server.send_message("desk", "and the Linear ones?")

    argv = fake_tern.spawned[-1]
    assert out["delivered"] == "resumed session in a new tab"
    assert argv[:3] == ["/usr/bin/env", "AGENT_BRIDGE_AGENT=desk", f"AGENT_BRIDGE_CONFIRM_DIR={store.CONFIRM}"]
    assert "PI_AUTO_QA=0" in argv[:6] and argv[argv.index("--resume") + 1].endswith("session.jsonl")
    assert argv[argv.index("--tools") + 1] == "read,grep,glob,web_search"
    assert argv[argv.index("-e") + 1].endswith("confirm_gate.ts")
    assert Path(argv[argv.index("--config") + 1]).is_file()  # written again for this launch
    assert "--" not in argv and fake_tern.submitted[-1] == (out["tern_block"], "and the Linear ones?")


def test_status_report_diff_ship_and_cleanup_of_a_desk_agent_need_no_repository(state, fake_tern, capsys):
    agent = start_desk(name="desk")
    assert server.list_agents() == [
        {
            "name": "desk",
            "engine": "omp",
            "model": "default",
            "thinking": "default",
            "state": "starting",
            "seconds_since_activity": None,
            "branch": None,
            "cwd": str(state / "desk"),
            "desk": True,
        }
    ]
    finish(agent)

    report = server.get_agent("desk")
    assert report["state"] == "idle" and report["last_message"] == "## Report\ndone" and report["desk"] is True
    assert not {"commits", "uncommitted", "diffstat_vs_base", "merge"} & report.keys()
    cli.main(["status", "--json"])
    [printed] = json.loads(capsys.readouterr().out)
    assert printed["name"] == "desk" and printed["tern_block"] == agent["block"]
    cli.main(["status"])
    assert "desk" in capsys.readouterr().out

    with pytest.raises(ValueError, match="does not run in a git repository"):
        server.get_diff("desk")
    with pytest.raises(ValueError, match="no git repository and branch"):
        server.ship_agent("desk")
    assert fake_tern.submitted == [(agent["block"], "What did support say today?")]  # only the task, typed when it started
    assert "shipped_at" not in store.load("desk")

    assert server.send_message("desk", "one more thing")["delivered"] == "typed into live session"
    assert server.stop_agent("desk") == {"name": "desk", "tab": "closed"}
    assert not store.ready_file("desk").exists()  # a closed tab says nothing about a gate
    assert store.load("desk")["name"] == "desk"

    out = server.stop_agent("desk", cleanup=True)
    assert out == {"name": "desk", "forgotten": True}  # no copy and no branch to remove
    assert store.all_tasks() == [] and not (store.SESSIONS / "desk").exists()
    assert (state / "desk").is_dir()  # the directory is shared by every desk agent


def test_a_desk_agent_whose_gate_never_loads_is_given_no_work(state, fake_tern):
    fake_tern.gate = False  # omp starts, the extension does not load: every MCP tool of the user would be open

    with pytest.raises(RuntimeError, match=r"confirmation gate did not load within 0\.3 s.*nothing was typed"):
        start_desk(name="desk")

    assert fake_tern.submitted == [] and fake_tern.blocks == {} and len(fake_tern.closed) == 1  # its tab is closed
    assert store.all_tasks() == [] and not (store.SESSIONS / "desk").exists() and not store.ready_file("desk").exists()
    fake_tern.gate = True
    assert start_desk(name="desk")["name"] == "desk"  # the same name works once the gate loads


def test_a_ready_file_left_by_an_earlier_session_is_not_a_loaded_gate(state, fake_tern):
    store.ready_file("desk").write_text(json.dumps({"agent": "desk", "pid": os.getpid(), "at": "yesterday"}))
    fake_tern.gate = False

    with pytest.raises(RuntimeError, match="did not load"):
        start_desk(name="desk")

    assert fake_tern.submitted == []


def test_the_task_is_typed_only_once_a_slow_gate_has_loaded(state, fake_tern, monkeypatch):
    fake_tern.gate = False
    typed_with_gate = []

    def spawn_and_load_later(session, cwd, argv, title):
        block = fake_tern.spawn_tab(session, cwd, argv, title)
        ready = json.dumps({"agent": "desk", "pid": fake_tern.pids[block], "at": "now"})
        threading.Timer(0.1, store.ready_file("desk").write_text, [ready]).start()  # not atomic: a poll may see half of it
        return block

    def submit(block, window, text):
        typed_with_gate.append(store.ready_file("desk").exists())
        fake_tern.submit(block, window, text)

    monkeypatch.setattr(tern, "spawn_tab", spawn_and_load_later)
    monkeypatch.setattr(tern, "submit", submit)

    agent = start_desk(name="desk")

    assert typed_with_gate == [True] and fake_tern.submitted == [(agent["block"], "What did support say today?")]


def test_a_message_that_resumes_a_desk_agent_waits_for_its_gate_too(state, fake_tern):
    agent = start_desk(name="desk")
    finish(agent)
    fake_tern.close(agent["block"], None)
    before = store.load("desk")
    fake_tern.gate = False

    with pytest.raises(RuntimeError, match="did not load"):
        server.send_message("desk", "and the Linear ones?")

    assert fake_tern.submitted == [(agent["block"], "What did support say today?")]  # the first task only
    assert fake_tern.blocks == {} and store.load("desk") == before  # the new tab is closed, nothing half-done is saved


@pytest.mark.parametrize("how", ["no ready file", "another process", "half a file"])
def test_nothing_is_typed_into_a_desk_tab_whose_gate_is_not_loaded(state, fake_tern, how):
    agent = start_desk(name="desk")
    finish(agent)
    if how == "no ready file":
        store.ready_file("desk").unlink()
    elif how == "another process":  # an omp that someone started in the tab since: the gate that wrote the file is not in it
        fake_tern.pids[agent["block"]] += 1
    else:
        store.ready_file("desk").write_text('{"agent": "desk", "pi')

    out = server.send_message("desk", "one more thing")

    assert out["delivered"] == "restarted: the confirmation gate was not loaded in its tab"
    assert agent["block"] in fake_tern.closed and out["tern_block"] != agent["block"]
    assert fake_tern.submitted[-1] == (out["tern_block"], "one more thing")  # typed into the new tab, once gated
    assert (agent["block"], "one more thing") not in fake_tern.submitted
    assert server.send_message("desk", "and again")["delivered"] == "typed into live session"


def test_when_tern_cannot_say_which_process_runs_there_the_one_in_the_ready_file_must_be_alive(state, fake_tern):
    agent = start_desk(name="desk")
    finish(agent)
    del fake_tern.pids[agent["block"]]
    store.ready_file("desk").write_text(json.dumps({"agent": "desk", "pid": os.getpid(), "at": "now"}))
    assert server.send_message("desk", "one more thing")["delivered"] == "typed into live session"

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    store.ready_file("desk").write_text(json.dumps({"agent": "desk", "pid": gone.pid, "at": "now"}))
    assert server.send_message("desk", "and again")["delivered"].startswith("restarted")


@pytest.mark.parametrize("text", ["", "{", "[]", '{"pid": "12"}', '{"pid": 0}', '{"pid": -4}', '{"pid": true}', '{"pid": 1.5}'])
def test_only_a_ready_file_with_a_process_id_counts(state, text):
    store.ready_file("desk").write_text(text)
    assert server._ready("desk") is None

    store.ready_file("desk").write_text('{"agent": "desk", "pid": 123, "at": "now"}')
    assert server._ready("desk") == {"agent": "desk", "pid": 123, "at": "now"}


@pytest.mark.parametrize(
    ("reply", "pid", "argv"),
    [
        ('{"foreground": {"pid": 4242, "argv": ["/bin/omp", "--tools", "read"]}}', 4242, ["omp", "--tools", "read"]),
        ('{"foreground": {"argv": ["/bin/omp"]}}', None, ["omp"]),
        ('{"foreground": {"pid": "4242"}}', None, []),
        ('{"foreground": {"pid": true}}', None, []),
        ('{"foreground": null}', None, []),
        ('{"foreground": []}', None, []),
        ("[]", None, []),
        ("not json", None, []),
    ],
)
def test_the_foreground_pid_is_what_tern_reports_or_nothing(monkeypatch, reply, pid, argv):
    monkeypatch.setattr(tern, "tern", lambda *args, **kwargs: reply)

    assert tern.foreground_pid(7, None) == pid
    assert tern.foreground(7, None) == argv  # the command line reads as it always did


def test_a_tern_that_cannot_say_has_no_foreground_pid(monkeypatch):
    def refuse(*args, **kwargs):
        raise RuntimeError("no such block")

    monkeypatch.setattr(tern, "tern", refuse)

    assert tern.foreground_pid(7, None) is None and tern.foreground(7, None) == []


def test_the_tab_of_a_desk_agent_whose_start_fails_after_its_tab_exists_is_closed_in_the_window_it_is_in(
    state, fake_tern, monkeypatch
):
    fake_tern.window = "3"  # a block id is only valid in its own window, and outside a Tern pane that is not the CLI's default
    real_save = store.save

    def save(t):
        if t.get("block") is not None:
            raise RuntimeError("disk full")
        real_save(t)

    monkeypatch.setattr(store, "save", save)

    with pytest.raises(RuntimeError, match="disk full"):
        start_desk(name="desk")

    assert fake_tern.closed_in == [(fake_tern.closed[0], "3")]
