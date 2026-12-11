"""The bot started with nobody at a terminal, which is how launchd starts it.

Pairing is a code the bot prints and the user sends back from Telegram: with nobody to read it, an unpaired bot would run for
ten minutes (the code's life) and then ignore every message for ever, saying so in a log nobody reads. And a log file is read
later: its lines need the time.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import signal
import time
from datetime import datetime, timedelta, timezone

import pytest

from agent_bridge import botlock, cli, launchd, remote, store, telegram


class Stream(io.StringIO):
    """stdin or stdout, as a terminal or as a file or pipe (what launchd gives the bot)."""

    def __init__(self, tty: bool) -> None:
        super().__init__()
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty


@pytest.fixture
def bot(state, monkeypatch):
    """The bot with a fake Telegram and a `run_forever` that records that it was reached."""
    reached: list[str] = []
    monkeypatch.setattr(telegram, "read_token", lambda env: reached.append("token") or "token")
    monkeypatch.setattr(telegram, "http_transport", lambda token: lambda method, params: {"username": "test_bot"})
    monkeypatch.setattr(telegram, "http_download", lambda token: None)
    monkeypatch.setattr(telegram, "http_upload", lambda token: None)
    monkeypatch.setattr(remote, "live_backend", lambda command, download, upload: None)
    monkeypatch.setattr(remote.Bridge, "run_forever", lambda self: reached.append("polling"))
    return reached


def run_bot() -> None:
    cli.cmd_telegram(argparse.Namespace(action=None, unpair=False))


def pair() -> None:
    (store.STATE / "telegram.json").write_text(json.dumps({"user_id": 1, "chat_id": 1, "offset": 0}))


def test_an_unpaired_bot_with_no_terminal_refuses_to_start_before_it_touches_the_network(bot, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stream(tty=False))

    with pytest.raises(RuntimeError, match=r"not paired yet.*no terminal.*run `agent-bridge telegram` in a terminal"):
        run_bot()

    assert bot == [] and botlock.holder() is None  # no token read, nothing polled, no lock kept


def test_an_unpaired_bot_at_a_terminal_still_prints_its_code_and_a_paired_one_needs_no_terminal(bot, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stream(tty=True))
    run_bot()
    assert bot == ["token", "polling"]

    bot.clear()
    pair()
    monkeypatch.setattr("sys.stdin", Stream(tty=False))
    run_bot()
    assert bot == ["token", "polling"]


def test_the_refusal_comes_after_the_lock_so_that_a_second_bot_is_told_one_runs(bot, monkeypatch):
    monkeypatch.setattr("sys.stdin", Stream(tty=False))

    with botlock.hold(), pytest.raises(botlock.Busy):
        run_bot()


def test_a_log_file_gets_the_time_on_every_line_and_a_terminal_does_not(monkeypatch):
    paris = timezone(timedelta(hours=1))
    monkeypatch.setattr(cli, "_now", lambda: datetime(2026, 12, 11, 17, 40, 2, tzinfo=paris))

    file = Stream(tty=False)
    monkeypatch.setattr("sys.stdout", file)
    cli._log("Listening. Stop with Ctrl-C.")
    cli._log("\nStopped.")
    assert file.getvalue() == "2026-12-11T17:40:02+01:00 Listening. Stop with Ctrl-C.\n2026-12-11T17:40:02+01:00 Stopped.\n"

    terminal = Stream(tty=True)
    monkeypatch.setattr("sys.stdout", terminal)
    cli._log("Listening. Stop with Ctrl-C.")
    cli._log("\nStopped.")
    assert terminal.getvalue() == "Listening. Stop with Ctrl-C.\n\nStopped.\n"  # as before: the blank line follows ^C


def test_the_bot_says_when_it_starts_and_what_stopped_it(bot, monkeypatch, capsys):
    pair()
    monkeypatch.setattr("sys.stdin", Stream(tty=False))
    monkeypatch.setattr(remote.Bridge, "run_forever", lambda self: os.kill(os.getpid(), signal.SIGTERM) or time.sleep(1))
    sentinel: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda number, frame: sentinel.append(number))  # what would end the test process
    try:
        with pytest.raises(SystemExit) as stopped:
            run_bot()
    finally:
        signal.signal(signal.SIGTERM, before)

    assert stopped.value.code == 128 + signal.SIGTERM and sentinel == []
    lines = capsys.readouterr().out.splitlines()
    stamp = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d "
    assert any(re.fullmatch(stamp + rf"Starting the bot \(pid {os.getpid()}\)", line) for line in lines), lines
    assert any(re.fullmatch(stamp + r"Stopped by SIGTERM\.", line) for line in lines), lines


def test_a_log_that_has_grown_is_moved_aside_when_the_bot_starts_under_launchd(bot, monkeypatch):
    pair()
    log = store.STATE / "telegram.log"
    log.write_text("old line\n" * 50)
    out = log.open("a", encoding="utf-8", buffering=1)  # what launchd gives the bot: its stdout is the log
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setattr("sys.stdin", Stream(tty=False))
    monkeypatch.setattr(launchd, "LOG_MAX_BYTES", 100)

    run_bot()
    out.close()

    assert (store.STATE / "telegram.log.1").read_text() == "old line\n" * 50
    first, second, *_ = log.read_text().splitlines()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\S+ telegram\.log was over 100 bytes: its earlier lines are in telegram\.log\.1", first)
    assert "Starting the bot" in second  # the new log begins with what happened here, at the start of the file


def test_a_bot_started_by_hand_leaves_its_log_alone(bot, monkeypatch):
    pair()
    log = store.STATE / "telegram.log"
    log.write_text("old line\n" * 50)
    monkeypatch.setattr("sys.stdin", Stream(tty=True))
    monkeypatch.setattr(launchd, "LOG_MAX_BYTES", 100)

    run_bot()  # its stdout is pytest's capture, not the log

    assert log.read_text() == "old line\n" * 50 and not (store.STATE / "telegram.log.1").exists()
