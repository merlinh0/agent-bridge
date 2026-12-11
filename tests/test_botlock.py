"""One bot at a time: `telegram.pid` is a lock the running bot holds, not a pid someone has to believe.

Telegram lets one process poll a bot. The old check read a pid from the file and asked the system whether such a process
existed, so a pid left behind by a crash or a power cut, which another process had taken since, kept the bot from ever
starting again. The kernel drops a lock when its process ends however it ends: these tests use real processes for that.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import agent_bridge
from agent_bridge import botlock, cli, remote, store, telegram


def lock_file() -> Path:
    return store.STATE / "telegram.pid"


def spawn_holder() -> subprocess.Popen:
    """A process that holds the bot's lock until it is killed: what a running bot is to everything else."""
    env = {
        **os.environ,
        "AGENT_BRIDGE_HOME": str(store.STATE),
        "PYTHONPATH": str(Path(agent_bridge.__file__).parent.parent),
    }
    code = (
        "import time\nfrom agent_bridge import botlock\nwith botlock.hold():\n    print('held', flush=True)\n    time.sleep(60)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, text=True)
    assert child.stdout is not None and child.stdout.readline().strip() == "held"
    return child


def test_the_lock_holds_the_pid_of_the_bot_and_is_released_when_it_stops(state):
    assert botlock.holder() is None

    with botlock.hold():
        assert botlock.holder() == botlock.Holder(os.getpid())
        assert lock_file().read_text() == str(os.getpid())
        with pytest.raises(botlock.Busy, match=f"already running \\(pid {os.getpid()}\\)"), botlock.hold():
            pytest.fail("a second bot must not start")

    assert botlock.holder() is None
    with botlock.hold():  # the file stays, the lock does not
        assert botlock.holder() is not None


def test_a_bot_that_was_killed_leaves_no_lock_behind_and_a_pid_nobody_holds_means_nothing(state):
    child = spawn_holder()
    try:
        assert botlock.holder() == botlock.Holder(child.pid)
        with pytest.raises(botlock.Busy, match=f"pid {child.pid}"):
            botlock.hold().__enter__()
    finally:
        child.send_signal(signal.SIGKILL)  # no `finally`, no cleanup: a crash, a power cut
        child.wait()

    assert lock_file().read_text() == str(child.pid)  # what a crash leaves
    assert botlock.holder() is None
    with botlock.hold():
        pass


def test_a_pid_left_in_the_file_that_a_live_process_has_since_taken_is_not_a_running_bot(state):
    # The old check asked the system whether that pid existed: after a power cut at login, some process always does.
    lock_file().write_text(str(os.getppid()))  # a live process, and not the bot

    assert botlock.holder() is None
    with botlock.hold():
        assert lock_file().read_text() == str(os.getpid())


def test_a_lock_taken_but_not_yet_written_is_still_a_running_bot(state):
    child = spawn_holder()
    try:
        lock_file().write_text("")  # the instant between taking the lock and writing the pid
        assert botlock.holder() == botlock.Holder(None)
        assert "pid not yet known" in str(botlock.holder())
    finally:
        child.kill()
        child.wait()


def test_unpair_is_not_refused_for_a_pid_a_crash_left_that_another_process_has_taken(state):
    (store.STATE / "telegram.json").write_text('{"user_id": 1, "chat_id": 1, "offset": 0}')
    lock_file().write_text(str(os.getppid()))  # a live process that is not the bot

    cli.main(["telegram", "--unpair"])

    assert not (store.STATE / "telegram.json").exists()


def test_the_bot_starts_over_a_stale_pid_and_is_refused_while_another_runs(state, monkeypatch):
    (store.STATE / "telegram.json").write_text('{"user_id": 1, "chat_id": 1, "offset": 0}')  # paired: no terminal is needed
    lock_file().write_text(str(os.getppid()))
    started = []

    class Stop(Exception):
        pass

    def fake_run(self):
        started.append(botlock.holder())
        raise Stop

    monkeypatch.setattr(telegram, "read_token", lambda env: "token")
    monkeypatch.setattr(telegram, "http_transport", lambda token: lambda method, params: {"username": "test_bot"})
    monkeypatch.setattr(telegram, "http_download", lambda token: None)
    monkeypatch.setattr(telegram, "http_upload", lambda token: None)
    monkeypatch.setattr(remote, "live_backend", lambda command, download, upload: None)
    monkeypatch.setattr(remote.Bridge, "run_forever", fake_run)

    with pytest.raises(Stop):
        cli.cmd_telegram(argparse.Namespace(action=None, unpair=False))

    assert started == [botlock.Holder(os.getpid())]  # it held the lock while it ran
    assert botlock.holder() is None  # and let go of it

    child = spawn_holder()
    try:
        with pytest.raises(botlock.Busy, match="Telegram allows one poller per bot"):
            cli.cmd_telegram(argparse.Namespace(action=None, unpair=False))
    finally:
        child.kill()
        child.wait()
    deadline = time.monotonic() + 5
    while botlock.holder() is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert botlock.holder() is None


# --- a bot of the version before the lock ---------------------------------------------------------------------------------------


def spawn_called(name: str) -> subprocess.Popen:
    """A live process whose command line is `name` (what `ps` shows), and that holds no lock."""
    child = subprocess.Popen(["bash", "-c", f'exec -a "{name}" cat'], stdin=subprocess.PIPE)  # argv is just the name
    deadline = time.monotonic() + 5
    while (
        name
        not in subprocess.run(["ps", "-o", "command=", "-p", str(child.pid)], capture_output=True, text=True, check=False).stdout
    ):
        assert time.monotonic() < deadline, "the process never took its name"
        time.sleep(0.02)
    return child


def test_a_bot_of_the_version_before_the_lock_is_still_a_running_bot(state):
    # It wrote its pid into the file and holds nothing. Left unseen, `telegram install` would start a second bot beside it.
    old = spawn_called("/opt/ab/agent-bridge telegram")
    try:
        lock_file().write_text(str(old.pid))

        assert botlock.holder() == botlock.Holder(old.pid)
        with pytest.raises(botlock.Busy, match=f"already running \\(pid {old.pid}\\)"):
            botlock.hold().__enter__()
        with pytest.raises(SystemExit, match=f"the bot is running \\(pid {old.pid}\\)"):
            cli.main(["telegram", "--unpair"])
    finally:
        old.kill()
        old.wait()

    assert botlock.holder() is None  # gone: the pid in the file means nothing again


def test_only_a_process_that_runs_the_bot_counts_a_pid_that_something_else_has_does_not(state):
    # `telegram status`, `install` and any other process can have the pid a crash left in the file.
    for name in ("/opt/ab/agent-bridge telegram status", "/opt/ab/agent-bridge telegram install", "/usr/bin/sleep"):
        other = spawn_called(name)
        try:
            lock_file().write_text(str(other.pid))
            assert botlock.holder() is None, name
        finally:
            other.kill()
            other.wait()

    lock_file().write_text(str(os.getpid()))  # this process, whatever it is called
    assert botlock.holder() is None
