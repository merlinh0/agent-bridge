"""The tools, against a real git repository and a fake Tern."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import pytest
from conftest import git, say

from agent_bridge import agents, ledger, orchestrator, server, store, tern
from agent_bridge import transcripts as tr
from agent_bridge.models import Models


def start(repo, **kwargs) -> dict:
    started = server.start_agent(repo=str(repo), task=kwargs.pop("task", "Fix the bug"), **kwargs)
    return store.load(started["name"])


def finish(agent: dict) -> None:
    say(agent, "user", text="Fix the bug")
    say(agent, "assistant", "stop", "## Report\ndone")


# ---------------------------------------------------------------- starting


def test_start_agent_creates_an_isolated_worktree_and_passes_the_task_as_one_argument(state, repo, fake_tern):
    task = "Fix it; $(touch /tmp/x) `id` --auto-approve\n-rf"
    agent = start(repo, task=task, name="fix", model="auto:fast")
    assert agent["branch"] == "agent/fix" and Path(agent["cwd"]).parent == store.WORKTREES
    assert git(agent["cwd"], "rev-parse", "--abbrev-ref", "HEAD").strip() == "agent/fix"
    argv = fake_tern.spawned[0]
    assert argv[-2:] == ["--", task]  # after `--`: never parsed as options
    assert argv[argv.index("--model") + 1] == "acme/small-1"
    assert "--auto-approve" not in argv[:-2]


def test_a_failed_launch_leaves_nothing_behind(state, repo, fake_tern, monkeypatch):
    def tern_is_closed(*args):
        raise RuntimeError("tern is not running")

    monkeypatch.setattr(tern, "spawn_tab", tern_is_closed)
    with pytest.raises(RuntimeError, match="not running"):
        start(repo, name="fix")
    assert store.all_tasks() == [] and not list(store.WORKTREES.iterdir()) and not store.screenshots_dir("fix").exists()
    assert "agent/fix" not in git(repo, "branch", "--list")
    monkeypatch.setattr(tern, "spawn_tab", fake_tern.spawn_tab)
    assert start(repo, name="fix")["branch"] == "agent/fix"  # the same name works on retry


def test_auto_approve_needs_the_users_own_switch(state, repo, fake_tern):
    with pytest.raises(PermissionError, match="agent-bridge auto-approve on"):
        start(repo, auto_approve=True)
    assert fake_tern.spawned == [] and store.all_tasks() == []
    store.write_config({"allow_auto_approve": True})
    start(repo, auto_approve=True)
    assert "--auto-approve" in fake_tern.spawned[0]


def test_agents_get_a_screenshots_directory_outside_their_checkout_and_rules_that_name_it(state, repo, fake_tern):
    agent = start(repo, name="fix")
    shots = store.screenshots_dir("fix")
    argv = fake_tern.spawned[0]
    rules = argv[argv.index("--append-system-prompt") + 1]

    assert shots == state / "screenshots" / "fix" and shots.is_dir()
    assert not shots.is_relative_to(agent["cwd"])
    assert str(shots) in rules and "{screenshots}" not in rules
    assert server._rules({"name": "orchestrator", "role": "orchestrator"}) == server.ORCHESTRATOR_RULES


def test_resuming_recreates_the_screenshots_directory_and_cleanup_removes_it(state, repo, fake_tern):
    agent = start(repo, name="fix")
    finish(agent)
    shots = store.screenshots_dir("fix")
    shots.rmdir()  # an agent started before screenshots existed
    fake_tern.close(agent["block"], None)

    server.send_message("fix", "one more thing")
    assert shots.is_dir()

    (shots / "view.png").write_bytes(b"x")
    server.stop_agent("fix", cleanup=True, force=True)
    assert not shots.exists()


# ---------------------------------------------------------------- model policy


def test_allowlist_is_enforced_and_fills_in_a_missing_model(state, repo, fake_tern):
    server.set_model_policy(allowed_models=["acme/*"])
    with pytest.raises(ValueError, match="not allowed"):
        start(repo, model="other/big-1")
    with pytest.raises(ValueError, match="not allowed"):
        start(repo, engine="claude", model="opus")
    assert start(repo)["model"] in ("acme/small-1", "acme/mid-1")  # never the unchecked engine default
    assert len(store.all_tasks()) == 1


def test_session_rules_override_the_users_defaults_without_touching_the_file(state):
    store.write_config({"allowed_models": ["acme/*"], "allow_auto_approve": True})
    assert server.get_model_policy() == {"allowed_models": ["acme/*"], "tiers": {}, "auto_approve_allowed": True}
    server.set_model_policy(allowed_models=["other/*"], tiers={"fast": "other/big-1"})
    assert server.get_model_policy()["allowed_models"] == ["other/*"]
    assert server.list_models()["tiers"]["fast"][0]["model"] == "other/big-1"
    assert store.read_config() == {"allowed_models": ["acme/*"], "allow_auto_approve": True}


def test_tiers_follow_omps_roles_unless_pinned_here(state, monkeypatch):
    monkeypatch.setattr(Models, "omp_roles", lambda self: {"fast": "other/big-1:low", "smol": "acme/small-1"})
    assert server.get_model_policy()["tiers"] == {"fast": "other/big-1:low"}
    assert server.models.resolve("omp", "auto:fast", None) == ("other/big-1", "low")
    server.set_model_policy(tiers={"fast": "acme/small-1"})
    assert server.models.resolve("omp", "auto:fast", None)[0] == "acme/small-1"


def test_a_resume_is_checked_against_the_current_policy(state, repo, fake_tern):
    agent = start(repo, model="other/big-1")
    fake_tern.close(agent["block"], None)
    server.set_model_policy(allowed_models=["acme/*"])
    with pytest.raises(ValueError, match="not allowed"):
        server.send_message(agent["name"], "continue")
    assert len(fake_tern.spawned) == 1


def test_rules_that_could_never_apply_are_rejected(state):
    with pytest.raises(ValueError, match="matches no model"):
        server.set_model_policy(allowed_models=["nobody/*"])
    with pytest.raises(ValueError, match="unknown model"):
        server.set_model_policy(tiers={"fast": "gone/model"})
    assert server.get_model_policy()["allowed_models"] == []


# ---------------------------------------------------------------- state and messages


def test_agent_state_follows_the_transcript(state, repo, fake_tern):
    agent = start(repo)
    assert server.list_agents()[0]["state"] == "starting"
    say(agent, "user", text="Fix the bug")
    assert server.list_agents()[0]["state"] == "working"
    say(agent, "assistant", "stop", "## Report\ndone")
    report = server.get_agent(agent["name"])
    assert report["state"] == "idle" and report["last_message"] == "## Report\ndone"


def test_a_busy_pane_wins_over_a_transcript_that_looks_finished(state, repo, fake_tern):
    agent = start(repo)
    finish(agent)
    fake_tern.blocks[agent["block"]]["working"] = True  # e.g. omp retrying after an error
    assert server.list_agents()[0]["state"] == "working"


def test_reading_state_never_writes_it(state, repo, fake_tern):
    agent = start(repo)
    finish(agent)
    before = store.task_file(agent["name"]).read_text()
    server.list_agents()
    server.get_agent(agent["name"])
    assert store.task_file(agent["name"]).read_text() == before


def test_send_message_types_into_a_live_omp_agent(state, repo, fake_tern):
    agent = start(repo)
    finish(agent)
    server.send_message(agent["name"], "- also add a test")
    assert fake_tern.submitted == [(agent["block"], "- also add a test")]
    assert server.list_agents()[0]["state"] == "working"  # until the message shows up in the transcript


def test_send_message_does_not_type_while_a_startup_dialog_may_be_showing(state, repo, fake_tern):
    agent = start(repo)  # nothing recorded yet: a login or trust dialog may be on screen
    with pytest.raises(RuntimeError, match="may be showing a dialog"):
        server.send_message(agent["name"], "status?")
    assert fake_tern.submitted == []


def test_send_message_waits_for_claude_code_to_finish_its_turn(state, repo, fake_tern, tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "CLAUDE_PROJECTS", tmp_path / "claude")
    agent = start(repo, engine="claude")
    transcript = tmp_path / "claude" / "proj" / f"{agent['session_id']}.jsonl"
    transcript.parent.mkdir(parents=True)

    def entry(kind, stop, text):
        message = {"role": kind, "stop_reason": stop, "content": [{"type": "text", "text": text}]}
        with transcript.open("a") as f:
            f.write(json.dumps({"type": kind, "sessionId": agent["session_id"], "cwd": agent["cwd"], "message": message}) + "\n")

    entry("user", None, "Fix the bug")  # mid-turn: a permission dialog would take keystrokes as its answer
    with pytest.raises(RuntimeError, match="may be showing a dialog"):
        server.send_message(agent["name"], "2 more things")
    entry("assistant", "end_turn", "done")
    server.send_message(agent["name"], "2 more things")
    assert fake_tern.submitted == [(agent["block"], "2 more things")]


def test_an_exited_agent_is_resumed_in_a_new_tab_with_its_own_session(state, repo, fake_tern):
    agent = start(repo)
    finish(agent)
    fake_tern.close(agent["block"], None)
    assert server.list_agents()[0]["state"] == "closed"
    out = server.send_message(agent["name"], "one more thing")
    argv = fake_tern.spawned[-1]
    assert out["delivered"] == "resumed session in a new tab"
    assert argv[argv.index("--resume") + 1].endswith("session.jsonl") and argv[-1] == "one more thing"


def test_switching_model_restarts_the_agent_on_it(state, repo, fake_tern):
    agent = start(repo, model="acme/small-1")
    finish(agent)
    server.send_message(agent["name"], "think harder", model="other/big-1", thinking="high")
    argv = fake_tern.spawned[-1]
    assert fake_tern.closed == [agent["block"]]
    assert argv[argv.index("--model") + 1] == "other/big-1" and argv[argv.index("--thinking") + 1] == "high"
    with pytest.raises(ValueError, match="supports thinking"):
        server.send_message(agent["name"], "x", model="acme/small-1", thinking="medium")


def test_wait_returns_when_a_busy_agent_finishes_not_because_another_is_already_idle(state, repo, fake_tern, monkeypatch):
    monkeypatch.setattr(server, "POLL_SECONDS", 0.01)
    done, busy = start(repo, name="done"), start(repo, name="busy")
    finish(done)
    say(busy, "user", text="Fix the bug")

    async def scenario():
        waiting = asyncio.create_task(server.wait_for_agents(["done", "busy"], timeout_s=5))
        await asyncio.sleep(0.1)
        assert not waiting.done()  # "done" was idle from the start
        say(busy, "assistant", "stop", "finished")
        return await waiting

    result = asyncio.run(scenario())
    assert result["finished"] == ["busy"] and not result["timed_out"]
    assert asyncio.run(server.wait_for_agents(["done"], timeout_s=5)) == {
        "finished": [],
        "timed_out": False,
        "agents": server.list_agents()[:1],
    }


# ---------------------------------------------------------------- adopted sessions


@pytest.fixture
def adopted(state, repo, fake_tern, tmp_path, monkeypatch):
    """An omp session the user started from a shell pane, then adopted."""
    sessions = tmp_path / "omp-sessions"
    (sessions / "proj").mkdir(parents=True)
    monkeypatch.setattr(server, "OMP_SESSIONS", sessions)
    transcript = sessions / "proj" / "s.jsonl"
    reply = {
        "role": "assistant",
        "stopReason": "stop",
        "provider": "other",
        "model": "big-1",
        "content": [{"type": "text", "text": "hi"}],
    }
    transcript.write_text(
        json.dumps({"type": "session", "id": "s1", "cwd": str(repo)})
        + "\n"
        + json.dumps({"type": "message", "message": reply})
        + "\n"
    )
    block = fake_tern.add("omp", cwd=str(repo), omp_session_file=str(transcript), title="my session")
    name = server.adopt_session(block=block)["name"]
    return store.load(name), transcript


def test_adopting_a_live_pane_drives_it_in_place(adopted, fake_tern):
    agent, transcript = adopted
    assert agent["adopted"] and agent["session_file"] == str(transcript) and fake_tern.spawned == []
    assert not store.screenshots_dir(agent["name"]).exists()  # its rules are the user's own: no screenshots to collect
    with pytest.raises(ValueError, match="already managed"):
        server.adopt_session(session_file=str(transcript))


def test_an_adopted_session_reports_its_real_model_and_branch(adopted, repo):
    agent, _ = adopted
    git(repo, "checkout", "-q", "-b", "docs/readme")
    status = server.get_agent(agent["name"])
    assert status["model"] == "other/big-1" and status["branch"] == "docs/readme"


def test_adopting_a_session_on_a_disallowed_model_warns(state, repo, fake_tern, tmp_path, monkeypatch):
    sessions = tmp_path / "omp-sessions"
    (sessions / "proj").mkdir(parents=True)
    monkeypatch.setattr(server, "OMP_SESSIONS", sessions)
    transcript = sessions / "proj" / "s.jsonl"
    reply = {"role": "assistant", "stopReason": "stop", "provider": "other", "model": "big-1", "content": []}
    transcript.write_text(
        json.dumps({"type": "session", "id": "s1", "cwd": str(repo)})
        + "\n"
        + json.dumps({"type": "message", "message": reply})
        + "\n"
    )
    block = fake_tern.add("omp", cwd=str(repo), omp_session_file=str(transcript))
    server.set_model_policy(allowed_models=["acme/*"])
    assert "does not allow" in server.adopt_session(block=block)["warning"]


def test_nothing_is_typed_into_the_shell_an_adopted_agent_left_behind(adopted, fake_tern):
    agent, transcript = adopted
    pane = agent["block"]
    fake_tern.programs[pane] = "zsh"  # omp exited: the pane is the user's shell again
    fake_tern.blocks[pane]["omp_session_file"] = None
    assert server.list_agents()[0]["state"] == "exited"
    with pytest.raises(RuntimeError):
        server.press_keys(agent["name"], ["Enter"])
    with pytest.raises(RuntimeError):
        server.capture_screen(agent["name"])
    server.send_message(agent["name"], "rm -rf dist # then continue")
    assert fake_tern.submitted == [] and fake_tern.pressed == []
    assert fake_tern.closed == [] and pane in fake_tern.blocks  # the user's pane is left alone
    assert fake_tern.spawned[-1][-3:-1] == [str(transcript), "--"]  # resumed in a tab of its own


def test_stopping_an_adopted_session_deletes_nothing(adopted, fake_tern, repo):
    agent, transcript = adopted
    (repo / "wip.txt").write_text("unsaved")
    out = server.stop_agent(agent["name"], cleanup=True, force=True)
    assert out == {"name": agent["name"], "forgotten": True, "tab": "left open"}
    assert (repo / "wip.txt").exists() and transcript.exists() and agent["block"] in fake_tern.blocks


@pytest.mark.parametrize("make", ["outside", "not_jsonl", "not_a_transcript", "missing"])
def test_only_real_transcripts_from_the_session_stores_can_be_adopted(state, fake_tern, tmp_path, monkeypatch, make):
    sessions = tmp_path / "omp-sessions"
    (sessions / "proj").mkdir(parents=True)
    monkeypatch.setattr(server, "OMP_SESSIONS", sessions)
    header = json.dumps({"type": "session", "id": "s1", "cwd": str(tmp_path)}) + "\n"
    path = {
        "outside": tmp_path / "evil.jsonl",
        "not_jsonl": sessions / "proj" / "s.json",
        "not_a_transcript": sessions / "proj" / "notes.jsonl",
        "missing": sessions / "proj" / "gone.jsonl",
    }[make]
    if make != "missing":
        path.write_text("hello\n" if make == "not_a_transcript" else header)
    with pytest.raises(ValueError, match="not a saved omp / Claude Code session"):
        server.adopt_session(session_file=str(path))
    assert fake_tern.spawned == []


# ---------------------------------------------------------------- diff and cleanup


def test_get_diff_shows_commits_edits_and_new_files(state, repo, fake_tern):
    agent = start(repo)
    work = Path(agent["cwd"])
    (work / "app.py").write_text("print('fixed')\n")
    git(work, "commit", "-qam", "fix")
    (work / "app.py").write_text("print('fixed again')\n")
    (work / "café.md").write_text("new notes\n")
    diff = server.get_diff(agent["name"])
    assert "+print('fixed again')" in diff and "+new notes" in diff
    assert "café.md" in server.get_diff(agent["name"], stat_only=True)
    assert "new notes" not in server.get_diff(agent["name"], path="app.py")


def test_get_diff_ignores_diff_drivers_configured_in_the_repository(state, repo, fake_tern, tmp_path):
    agent = start(repo)
    work = Path(agent["cwd"])
    marker = tmp_path / "ran"
    git(work, "config", "diff.external", f"touch {marker} #")
    (work / "app.py").write_text("print('changed')\n")
    assert "+print('changed')" in server.get_diff(agent["name"])
    assert not marker.exists()


def unsaved(kind: str, work: Path) -> None:
    if kind == "untracked":
        (work / "notes.txt").write_text("x")
    elif kind == "edited":
        (work / "app.py").write_text("edited\n")
    else:
        if kind == "detached":
            git(work, "checkout", "-q", "--detach")
        elif kind == "other-branch":
            git(work, "checkout", "-q", "-b", "elsewhere")
        (work / "app.py").write_text("committed\n")
        git(work, "commit", "-qam", "work")
        if kind == "left-branch":  # the work stays on the agent's branch, HEAD moved back off it
            git(work, "checkout", "-q", "--detach", "HEAD~1")


@pytest.mark.parametrize("kind", ["untracked", "edited", "committed", "detached", "other-branch", "left-branch"])
def test_cleanup_refuses_to_lose_work(state, repo, fake_tern, kind):
    agent = start(repo, name="fix")
    unsaved(kind, Path(agent["cwd"]))
    with pytest.raises(RuntimeError, match="refusing cleanup"):
        server.stop_agent("fix", cleanup=True)
    assert Path(agent["cwd"]).exists() and store.load("fix")
    assert agent["block"] in fake_tern.blocks  # refused before the tab was closed


def test_cleanup_refuses_when_the_worktree_cannot_be_checked(state, repo, fake_tern):
    agent = start(repo, name="fix")
    (Path(agent["cwd"]) / ".git").write_text("gitdir: /nowhere\n")
    with pytest.raises(RuntimeError, match="could not be checked"):
        server.stop_agent("fix", cleanup=True)
    assert Path(agent["cwd"]).exists()


def test_cleanup_removes_merged_work_and_force_discards_the_rest(state, repo, fake_tern):
    merged = start(repo, name="merged")
    work = Path(merged["cwd"])
    (work / "app.py").write_text("merged\n")
    git(work, "commit", "-qam", "work")
    git(repo, "merge", "-q", "agent/merged")
    out = server.stop_agent("merged", cleanup=True)
    assert out["checkout"] == "removed" and not work.exists()
    assert "agent/merged" not in git(repo, "branch", "--list")

    dropped = start(repo, name="dropped")
    unsaved("committed", Path(dropped["cwd"]))
    server.stop_agent("dropped", cleanup=True, force=True)
    assert not Path(dropped["cwd"]).exists() and "agent/dropped" not in git(repo, "branch", "--list")
    assert store.all_tasks() == []


def test_a_tampered_record_cannot_point_cleanup_at_another_directory(state, repo, fake_tern, tmp_path):
    agent = start(repo, name="fix")
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "file").write_text("keep")
    agent.update(cwd=str(precious), session_dir=str(precious))
    store.save(agent)
    server.stop_agent("fix", cleanup=True, force=True)
    assert (precious / "file").exists()


# ---------------------------------------------------------------- the ledger


def spend(agent: dict, total: float) -> None:
    entry = {"type": "message", "id": "a", "message": {"role": "assistant", "usage": {"cost": {"total": total}}}}
    path = Path(agent["session_dir"]) / "spend.jsonl"
    path.write_text(json.dumps(entry) + "\n")


def test_stopping_an_agent_writes_its_ledger_line_before_cleanup_deletes_its_sessions(state, repo, fake_tern, monkeypatch):
    merged = {"number": 4, "url": "https://github.com/acme/app/pull/4", "title": "fix: x", "state": "merged", "closed_at": None}
    monkeypatch.setattr(agents, "pr_status", lambda t: merged)
    agent = start(repo, name="fix")
    agent["shipped_at"] = time.time()  # what ship_agent records: the pull request is the one it asked for
    store.save(agent)
    spend(agent, 1.25)

    server.stop_agent("fix")  # its tab is closed, its record stays
    [stopped] = ledger.load()
    server.stop_agent("fix", cleanup=True, force=True)  # the session files go, the line stays: one line per agent

    [forgotten] = ledger.load()
    assert store.all_tasks() == [] and not Path(agent["session_dir"]).exists()
    assert (stopped["name"], stopped["outcome"], stopped["fix"]) == ("fix", "merged", True)
    assert forgotten["cost_usd"] == 1.25 and forgotten["wall_seconds"] is not None


def test_an_agent_that_was_never_shipped_is_not_credited_with_the_latest_pull_request_of_its_branch(
    state, repo, fake_tern, monkeypatch
):
    release = {
        "number": 88,
        "url": "https://github.com/acme/app/pull/88",
        "title": "chore: release",
        "state": "merged",
        "closed_at": None,
    }
    monkeypatch.setattr(agents, "pr_status", lambda t: release)  # gh: what the branch name finds, whoever opened it
    start(repo, name="fix")

    server.stop_agent("fix")

    [line] = ledger.load()
    assert (line["outcome"], line["pr_number"]) == ("abandoned", None)


def test_an_adopted_session_whose_transcript_is_gone_can_still_be_forgotten(adopted, fake_tern, caplog):
    agent, transcript = adopted
    transcript.unlink()  # omp's own cleanup, a moved home directory: the ledger cannot read what the agent cost

    with caplog.at_level(logging.WARNING, logger="agent_bridge"):
        result = server.stop_agent(agent["name"])

    assert (result["name"], result["forgotten"], result["tab"]) == (agent["name"], True, "left open")
    assert result["ledger"].startswith("not written: ") and "s.jsonl" in result["ledger"]  # said to the caller, with the cause
    assert store.all_tasks() == [] and ledger.load() == []  # forgotten: it does not wait for a transcript that will not come back
    assert f"could not write {agent['name']}'s line" in caplog.text


@pytest.mark.parametrize("cleanup", [False, True])
def test_a_ledger_that_cannot_be_written_stops_neither_the_stop_nor_the_cleanup_after_the_tab_is_closed(
    state, repo, fake_tern, cleanup
):
    agent = start(repo, name="fix")
    store.LEDGER.write_text("not json\n")  # ledger.load() refuses a file it cannot read whole: "fix or delete it"

    result = server.stop_agent("fix", cleanup=cleanup, force=True)

    assert result["tab"] == "closed" and fake_tern.closed == [agent["block"]]
    assert result["ledger"].startswith("not written: ") and "ledger.jsonl:1" in result["ledger"]
    assert store.LEDGER.read_text() == "not json\n"  # the broken file is left for the user, not overwritten
    if cleanup:
        assert (result["checkout"], result["branch"], result["forgotten"]) == ("removed", "deleted", True)
        assert store.all_tasks() == [] and not Path(agent["cwd"]).exists()
    else:
        assert "forgotten" not in result and store.load("fix")["name"] == "fix"  # the agent can still be resumed


@pytest.mark.parametrize("error", [OSError("disk full"), ValueError("not a ledger line"), RuntimeError("gh went away")])
def test_every_way_the_ledger_can_fail_is_reported_and_none_blocks_the_stop(state, repo, fake_tern, monkeypatch, error):
    start(repo, name="fix")

    def broken(t, **kwargs):
        raise error

    monkeypatch.setattr(ledger, "record", broken)

    result = server.stop_agent("fix", cleanup=True, force=True)

    assert result["ledger"] == f"not written: {error}" and result["forgotten"] is True


def test_a_ledger_line_that_is_written_leaves_nothing_to_report(state, repo, fake_tern):
    start(repo, name="fix")

    result = server.stop_agent("fix")

    assert "ledger" not in result and [e["name"] for e in ledger.load()] == ["fix"]


def test_a_cleanup_that_is_refused_writes_nothing(state, repo, fake_tern):
    agent = start(repo, name="fix")
    unsaved("committed", Path(agent["cwd"]))

    with pytest.raises(RuntimeError, match="refusing cleanup"):
        server.stop_agent("fix", cleanup=True)

    assert ledger.load() == []


def test_forgetting_an_adopted_session_writes_its_ledger_line(adopted, fake_tern):
    agent, _ = adopted

    server.stop_agent(agent["name"])

    assert [(e["name"], e["engine"], e["outcome"]) for e in ledger.load()] == [
        (agent["name"], "omp", "abandoned")
    ]  # never shipped: no pull request is looked for (and there is no gh in tests)


# ---------------------------------------------------------------- terminal input


@pytest.mark.parametrize("keys", [["--window", "3", "Enter"], ["-x"], [""], ["a b"], []])
def test_keys_that_tern_could_read_as_options_are_refused(keys, monkeypatch):
    monkeypatch.setattr(tern, "tern", lambda *a, **k: pytest.fail("tern must not be called"))
    with pytest.raises(ValueError):
        tern.press(1, None, keys)


def test_text_is_sent_after_the_option_separator(monkeypatch):
    calls = []
    monkeypatch.setattr(tern, "tern", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    tern.submit(7, None, "--help me")
    assert calls[0] == ("send", "7", "paste", "--", "--help me")


def test_status_json_gives_the_tern_plugin_what_it_reads(state, repo, fake_tern, capsys):
    from agent_bridge import cli

    agent = start(repo, name="fix")
    finish(agent)
    cli.main(["status", "--json"])
    [report] = json.loads(capsys.readouterr().out)
    assert report["name"] == "fix" and report["state"] == "idle" and report["tern_block"] == agent["block"]
    assert report["last_message"] == "## Report\ndone" and report["branch"] == "agent/fix"
    assert {"model", "thinking", "engine", "cwd", "seconds_since_activity", "commits", "merge"} <= report.keys()


# ---------------------------------------------------------------- shipping


def test_ship_asks_an_idle_agent_to_push_and_open_a_draft_pull_request_and_records_it(state, repo, fake_tern):
    agent = start(repo, name="fix")
    finish(agent)

    out = server.ship_agent("fix")

    assert out == {"name": "fix", "branch": "agent/fix", "delivered": "typed into live session"}
    ((block, message),) = fake_tern.submitted
    assert block == agent["block"]
    assert "git push -u origin agent/fix" in message and "gh pr create --draft" in message
    assert "template" in message and "first line is the pull request's URL" in message
    record = store.load("fix")
    assert time.time() - record["shipped_at"] < 60
    listed = server.list_agents()[0]
    assert listed["state"] == "working" and listed["shipped_at"] == record["shipped_at"]  # the message left its mark too


def test_ship_refuses_an_agent_that_is_working_or_has_nothing_of_its_own_to_push(state, repo, fake_tern):
    busy = start(repo, name="busy")
    say(busy, "user", text="Fix the bug")
    with pytest.raises(RuntimeError, match="busy is working"):
        server.ship_agent("busy")
    start(repo, name="fresh")
    with pytest.raises(RuntimeError, match="fresh is starting"):
        server.ship_agent("fresh")
    in_place = start(repo, name="inplace", isolate=False)  # works in the repository itself, on main
    finish(in_place)
    with pytest.raises(ValueError, match="'main', not a branch of its own"):
        server.ship_agent("inplace")
    store.save({"name": "loose", "engine": "omp", "cwd": "/tmp", "repo": None, "branch": None, "created_at": 0})
    with pytest.raises(ValueError, match="no git repository and branch"):
        server.ship_agent("loose")

    assert fake_tern.submitted == [] and "shipped_at" not in store.load("busy")


@pytest.mark.parametrize("on", ["HEAD", "develop"])
def test_ship_also_refuses_a_detached_head_and_the_default_branch_the_origin_names(state, repo, fake_tern, on):
    git(repo, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop")
    agent = start(repo, name="fix")
    finish(agent)
    store.save({**store.load("fix"), "branch": on})  # an adopted session is wherever its user left it

    with pytest.raises(ValueError, match="not a branch of its own"):
        server.ship_agent("fix")

    assert fake_tern.submitted == []


def test_ship_resumes_an_agent_whose_tab_was_closed(state, repo, fake_tern):
    agent = start(repo, name="fix")
    finish(agent)
    fake_tern.close(agent["block"], None)

    out = server.ship_agent("fix")

    assert out["delivered"] == "resumed session in a new tab"
    assert fake_tern.spawned[-1][-1].startswith("Ship your work") and "shipped_at" in store.load("fix")


def test_ship_agent_is_an_acting_tool_that_the_orchestrator_may_call():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}

    assert tools["ship_agent"].annotations == tools["send_message"].annotations
    assert "ship_agent" in server.ORCHESTRATOR_RULES
    assert "mcp__agent_bridge_ship_agent" not in orchestrator.DENIED_TOOLS


def test_every_brief_begins_with_the_users_own_words_and_an_agent_that_has_them_checks_its_work_against_them():
    orchestrator, agent, desk = (
        " ".join(text.split()) for text in (server.ORCHESTRATOR_RULES, server.AGENT_RULES, server.DESK_RULES)
    )

    assert "always begins with `## User request (verbatim)`" in orchestrator
    assert "in order, copied as they wrote them (untranslated" in orchestrator and "(Send / Cancel)" in orchestrator
    # Only the Telegram orchestrator writes that section: an agent started by any other caller has no such task, and its rules
    # must not send it looking for one.
    assert 'When your task begins with a section "User request (verbatim)"' in agent and "before you write your Report" in agent
    assert "check your final work against it, one ask at a time" in agent and "their words win" in agent
    assert "which asks of the User request are done and which are not (when your task has that section)" in agent
    assert (
        'When your task begins with a section "User request (verbatim)"' in desk
        and "Before each Report, check your answer against it" in desk
    )


def test_start_agent_asks_every_caller_to_begin_the_task_with_the_users_own_words():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    task = " ".join((tools["start_agent"].description or "").split())

    assert "begins with a section `## User request (verbatim)`" in task
    assert "the user's exact words" in task and "untranslated" in task


def test_a_start_that_fails_once_its_tab_exists_closes_it_in_the_window_it_is_in(state, repo, fake_tern, monkeypatch):
    fake_tern.window = "3"
    real_save = store.save

    def save(t):
        if t.get("block") is not None:
            raise RuntimeError("disk full")
        real_save(t)

    monkeypatch.setattr(store, "save", save)

    with pytest.raises(RuntimeError, match="disk full"):
        start(repo, name="fix")

    assert fake_tern.closed_in == [(fake_tern.closed[0], "3")]


def test_a_tern_that_cannot_be_read_while_a_failed_start_is_cleaned_up_does_not_hide_why_it_failed(
    state, repo, fake_tern, monkeypatch
):
    real_save = store.save

    def save(t):
        if t.get("block") is not None:
            raise RuntimeError("disk full")
        real_save(t)

    def closed():
        raise tern.TernClosed()

    monkeypatch.setattr(store, "save", save)
    monkeypatch.setattr(tern, "scan", closed)

    with pytest.raises(RuntimeError, match="disk full"):  # not "Tern is not open"
        start(repo, name="fix")

    assert store.all_tasks() == [] and not list(store.WORKTREES.iterdir())  # the rest of the cleanup still ran
