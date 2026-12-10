"""Which GitHub account an agent pushes as, and that the agent really runs with it."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from conftest import git

from agent_bridge import accounts, agents, server, store

TOKEN = "gho_fake0123456789"
ACCOUNT_FOR = accounts.account_for  # the real one, before the state fixture stubs it


@pytest.fixture
def resolve(monkeypatch, state):
    """The real account_for (the state fixture stubs it), on a repository whose origin and email the test sets."""
    monkeypatch.setattr(accounts, "account_for", ACCOUNT_FOR)

    def make(tmp_path: Path, origin: str, email: str) -> Path:
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "remote", "add", "origin", origin)
        git(repo, "config", "user.email", email)
        return repo

    return make


def test_the_account_is_the_login_in_the_commit_email(resolve, tmp_path):
    repo = resolve(tmp_path, "https://github.com/acme/app.git", "233244497+sasha-png@users.noreply.github.com")
    assert accounts.account_for(repo) == "sasha-png"


def test_an_email_that_names_no_github_login_keeps_the_active_account(resolve, tmp_path):
    repo = resolve(tmp_path, "git@github.com:acme/app.git", "me@company.com")
    assert accounts.account_for(repo) is None


def test_config_wins_by_repository_then_by_owner_and_can_opt_out(resolve, tmp_path):
    repo = resolve(tmp_path, "git@github.com:Acme/App.git", "1+sasha-png@users.noreply.github.com")
    store.write_config({"github_accounts": {"acme": "merlin-naboo"}})
    assert accounts.account_for(repo) == "merlin-naboo"
    store.write_config({"github_accounts": {"acme": "merlin-naboo", "ACME/app": "merlinh0"}})
    assert accounts.account_for(repo) == "merlinh0"
    store.write_config({"github_accounts": {"acme/app": ""}})
    assert accounts.account_for(repo) is None
    store.write_config({"github_accounts": {"acme/app": "not a login; rm -rf ~"}})
    with pytest.raises(RuntimeError, match="not a GitHub login"):
        accounts.account_for(repo)


def test_the_agent_process_gets_the_token_but_its_command_line_does_not(tmp_path):
    gh = tmp_path / "gh"
    gh.write_text(f'#!/bin/sh\n[ "$1 $2 $3 $4" = "auth token -u sasha-png" ] && echo {TOKEN} && exit 0\nexit 1\n')
    gh.chmod(0o755)
    probe = ["/bin/sh", "-c", 'echo "$GH_TOKEN|$GIT_CONFIG_COUNT|$GIT_CONFIG_VALUE_0|$GIT_CONFIG_VALUE_1"']

    argv = accounts.run_as(str(gh), "sasha-png", probe)
    out = subprocess.run(argv, capture_output=True, text=True, check=True, env={"PATH": os.environ["PATH"]}).stdout

    assert TOKEN not in " ".join(argv)
    assert out.strip() == f"{TOKEN}|2||!{gh} auth git-credential"  # git asks gh, whatever helper the user set
    refused = subprocess.run(accounts.run_as(str(gh), "someone-else", probe), capture_output=True, text=True, check=False)
    assert refused.returncode != 0 and TOKEN not in refused.stdout  # no login: the agent does not start


def test_an_agent_is_started_as_its_repositorys_account(state, repo, fake_tern, monkeypatch):
    monkeypatch.setattr(accounts, "account_for", lambda r: "sasha-png")
    monkeypatch.setattr(accounts, "token", lambda gh, account: TOKEN)
    monkeypatch.setattr(agents, "GH", "/opt/homebrew/bin/gh")

    started = server.start_agent(repo=str(repo), task="Fix the bug")

    (argv,) = fake_tern.spawned
    assert argv[:2] == ["/bin/sh", "-c"] and argv[4:6] == ["/opt/homebrew/bin/gh", "sasha-png"]
    assert argv[6] == server.OMP and TOKEN not in json.dumps(argv)
    assert store.load(started["name"])["github_account"] == "sasha-png"


def test_without_a_login_for_the_account_no_agent_starts(state, repo, fake_tern, monkeypatch):
    monkeypatch.setattr(accounts, "account_for", lambda r: "sasha-png")
    monkeypatch.setattr(agents, "GH", "/opt/homebrew/bin/gh")

    def no_login(gh, account):
        raise RuntimeError(f"gh has no login for {account}")

    monkeypatch.setattr(accounts, "token", no_login)

    with pytest.raises(RuntimeError, match="no login for sasha-png"):
        server.start_agent(repo=str(repo), task="Fix the bug")
    assert fake_tern.spawned == [] and store.all_tasks() == []


def test_the_bot_reads_a_pull_request_as_the_agents_account(monkeypatch):
    calls = []

    def fake_gh(cwd, *args, account=None):
        calls.append(account)
        return "[]"

    monkeypatch.setattr(agents, "_gh", fake_gh)
    assert agents.pr_status({"name": "fix", "cwd": "/w", "branch": "agent/fix", "github_account": "sasha-png"}) is None
    assert calls == ["sasha-png"]
