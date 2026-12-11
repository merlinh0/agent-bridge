"""`agent-bridge telegram install | remove | status`: the Telegram bot as a macOS launchd user agent, so that it runs at login and
again after a crash, with nobody to start it in a Tern tab.

The job runs `caffeinate -s agent-bridge telegram`. `caffeinate` execs the bot, so the job's process is the bot's own (launchd's
SIGTERM goes straight to it and its `finally` blocks run, and the exit code the bot ends with is the job's), and holds an assertion
that keeps the Mac from sleeping, on AC power only (on battery the Mac sleeps as usual, and the bot with it).

KeepAlive restarts the bot when it exits with a failure (a crash, a signal, an error at start) after `ThrottleInterval` seconds, and
leaves it alone when it exits cleanly. The log is `telegram.log` in the state directory, appended to for ever: launchd opens it with
append, so emptying it in place (`: > telegram.log`) is safe while the bot runs.

What every launchd job of agent-bridge shares (the plist's common keys, the environment launchd gives it, `launchctl`) is in `launchd`.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import botlock, launchd, proc, remote, store

LABEL = launchd.label("telegram")
CAFFEINATE = "/usr/bin/caffeinate"
THROTTLE_SECONDS = (
    30  # launchd starts the job again no sooner than this after it exited: a choice, unmeasured (launchd keeping to it was)
)
# What the bot's own shutdown can take: it waits up to inbox.DRAIN_SECONDS + 1 (6 s, unmeasured) for the forge applies it started.
# launchd's default is 5 s (launchd.EXIT_TIMEOUT), after which it kills the process: measured on macOS 27.0.1, a cleanup that took
# 8 s was killed at 5 s, and finished when the job asked for more.
EXIT_TIMEOUT_SECONDS = 15
START_SECONDS = 20  # how long `install` waits for the bot to say it is connected: unmeasured (it takes the lock within a second)
POLL_SECONDS = 0.5
TAIL_LINES = 6  # lines of the log shown when the bot stops right after it started
DESCRIPTION = "started at login and again 30 s after a crash, with the Mac kept awake on AC power"


def log_path() -> Path:
    return store.STATE / "telegram.log"


@dataclass(frozen=True)
class Scheduler:
    command: tuple[str, ...]  # how to run this installation's bot: the launcher, then telegram
    agents_dir: Path  # ~/Library/LaunchAgents
    home: Path
    env: Mapping[str, str]  # the job runs with this PATH
    spawn: proc.Spawn
    machine: launchd.Machine
    out: Callable[[str], None]
    paired: Callable[[], bool]  # telegram.json names the account the bot obeys
    check_token: Callable[[], object]  # raises, with how to store it, when the Keychain has no usable token
    holder: Callable[[], botlock.Holder | None]  # who holds the bot's lock
    pause: Callable[[float], None] = time.sleep
    caffeinate: str = CAFFEINATE

    @property
    def job(self) -> launchd.Job:
        stop = EXIT_TIMEOUT_SECONDS + launchd.STOP_MARGIN_SECONDS
        return launchd.Job(LABEL, self.agents_dir, self.home, self.env, self.spawn, self.machine, self.out, self.pause, stop)

    def plist(self) -> str:
        return self.job.plist(
            (self.caffeinate, "-s", *self.command),
            log_path(),
            {
                "RunAtLoad": True,
                "KeepAlive": {"SuccessfulExit": False},
                "ThrottleInterval": THROTTLE_SECONDS,
                "ExitTimeOut": EXIT_TIMEOUT_SECONDS,
            },
        )

    def _outside(self) -> botlock.Holder | None:
        """The bot that runs outside launchd, if there is one: whoever holds the lock without being the job's process. (The job's
        process is the bot itself: `caffeinate` execs it.)"""
        holder = self.holder()
        if holder is None:
            return None
        service = self.job.service()
        if service is not None and service.pid is not None and holder.pid in (None, service.pid):
            return None
        return holder

    # --- commands ---

    def install(self) -> int:
        job = self.job
        job.require_macos("telegram install")
        if not os.access(self.caffeinate, os.X_OK):
            raise launchd.LaunchdError(f"{self.caffeinate} is not there: the job runs the bot under it, to keep the Mac awake")
        if not self.paired():
            raise launchd.LaunchdError(
                "the bot is not paired yet, and a job has no terminal to show it the pairing code: run `agent-bridge telegram` in a "
                "terminal, send the code it prints to your bot, stop it with Ctrl-C, then install the job"
            )
        self.check_token()
        if (outside := self._outside()) is not None:
            raise launchd.LaunchdError(
                f"a bot already runs outside launchd ({outside}): stop it first (Ctrl-C in the tab that runs it), then install the "
                "job. Telegram allows one poller per bot, so launchd's bot could not start beside it"
            )
        log = log_path()
        seen = log.stat().st_size if log.is_file() else 0
        if job.apply(self.plist(), DESCRIPTION):
            return self._await_start(seen)
        service = job.service()
        if service is not None and service.pid is not None:
            self.out(f"  running  pid {service.pid}; {log}")
            return 0
        self.out(f"  not running  launchd has the job and its bot is not up: `agent-bridge telegram status`, and the log, {log}")
        return 1

    def _await_start(self, seen: int) -> int:
        """After a start: wait until the bot has finished starting, or its process is gone. 0 when it listens.

        Finished is the `Listening.` line that follows the bot's own `Starting the bot (pid N)`, N being the job's pid. The line
        `Telegram bot @…` is logged earlier, right after getMe: the commands, the Tern scan and the topics come after it, and any of
        them can still end the bot. And a line of another start (the job this one replaced, a restart) is not this start's."""
        log = log_path()
        said = ""
        for _ in range(int(START_SECONDS / POLL_SECONDS)):
            said = _since(log, seen)
            service = self.job.service()
            if service is not None and service.pid is not None:
                started = re.search(rf"Starting the bot \(pid {service.pid}\)", said)
                mine = said[started.end() :] if started else ""
                if remote.LISTENING in mine:
                    who = re.search(r"Telegram bot @(\S+)", mine)
                    self.out(f"  running  pid {service.pid}: listening{f' as @{who[1]}' if who else ''}; the log is {log}")
                    return 0
            if service is None or (service.pid is None and (service.signal or service.last_exit not in (None, "(never exited)"))):
                self.out(f"  stopped  the bot ended right after it started. The end of {log}:")
                for line in said.splitlines()[-TAIL_LINES:]:
                    self.out(f"    {launchd.clip(line)}")
                return 1
            self.pause(POLL_SECONDS)
        self.out(
            f"  waiting  the bot has not finished starting after {START_SECONDS} s: `agent-bridge telegram status`, and {log}"
        )
        return 1

    def remove(self) -> int:
        return self.job.remove(
            "No bot job to remove.", f"the pairing and the rest of the state in {store.STATE}, and {log_path().name}, are kept"
        )

    def status(self) -> int:
        job = self.job
        self.out(f"bot      {LABEL}: {DESCRIPTION}")
        text = {
            "missing": "missing: run `agent-bridge telegram install`",
            "up to date": "up to date",
            "differs": "differs from what install would write now: run `agent-bridge telegram install`",
        }[job.plist_state(self.plist())]
        self.out(f"  plist    {job.plist_path}: {text}")
        ok = text == "up to date"
        service = job.service()
        if service is None:
            self.out("  launchd  not loaded")
            ok = False
        else:
            ok &= service.pid is not None
            self.out(
                f"  launchd  loaded; {_process(service)}; runs {'unknown' if service.runs is None else service.runs}; {_ended(service)}"
            )
        holder = self.holder()
        if holder is None:
            self.out("  lock     not held: no bot is running")
        elif service is not None and service.pid is not None and holder.pid in (None, service.pid):
            self.out(f"  lock     held by {holder}: the job's bot")
        else:
            self.out(f"  lock     held by {holder}, which is not the job's process: a bot started by hand")
        paired = self.paired()
        self.out(
            "  paired   yes"
            if paired
            else "  paired   no: run `agent-bridge telegram` in a terminal and send its code to your bot"
        )
        log = log_path()
        size = f", {_size(log.stat().st_size)}" if log.is_file() else ""
        self.out(f"  log      {log} ({launchd.log_when(log)}{size})")
        return 0 if ok else 1


def _process(service: launchd.Service) -> str:
    if service.pid is not None:
        return f"running (pid {service.pid})"
    return f"not running ({service.state})" if service.state else "not running"


def _ended(service: launchd.Service) -> str:
    if service.signal:
        return f"the last run was killed by {service.signal}"
    return f"last exit code {service.last_exit or 'unknown'}"


def _size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    return f"{n / 1024:.1f} KB" if n < 1024**2 else f"{n / 1024**2:.1f} MB"


def _since(log: Path, seen: int) -> str:
    """What was written to the log after its first `seen` bytes (all of it, if it was emptied since). Only that part is read."""
    try:
        with log.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(seen if seen <= size else 0)
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def live(command: list[str]) -> Scheduler:
    """The scheduler for this machine; `command` is the argv that starts agent-bridge from launchd (without `telegram`)."""
    from . import remote, telegram

    home = Path.home()
    return Scheduler(
        (*command, "telegram"),
        home / "Library/LaunchAgents",
        home,
        dict(os.environ),
        proc.spawn,
        launchd.Machine(),
        print,
        paired=lambda: remote.Settings.load(store.STATE / "telegram.json").user_id is not None,
        # Not the shell's AGENT_BRIDGE_TELEGRAM_TOKEN: the plist carries none, so the job reads the Keychain, and so does this check.
        check_token=lambda: telegram.read_token({}),
        holder=botlock.holder,
    )
