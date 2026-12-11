"""One bot at a time: `telegram.pid` in the state directory is a lock the running bot holds.

Telegram lets one process poll a bot. The bot takes an exclusive `flock` on the file for as long as it runs and writes its pid
there, for people to read. The kernel drops the lock when the process ends however it ends (Ctrl-C, SIGKILL, a crash, a power
cut), so a file nobody holds says nothing about any process: a pid a crash left behind, which some other process has taken since,
can never be taken for a running bot. (Asking the system whether that pid exists, as this once did, kept the bot from ever
starting again after a power cut, which a service that launchd restarts meets as a matter of course.)

The file is never deleted: a process that opened it before a delete would hold a lock on a file nobody else can find.

A bot of the version before the lock held nothing: it wrote its pid in the file and that is all it left. Such a bot is still a bot,
so a pid nobody holds is believed in one case only: the process is alive and its command line ends `agent-bridge telegram`
(not `telegram status`, and not whatever else may have the pid since). It goes away with the last of those bots.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from . import store

BOT_COMMAND = re.compile(r"agent[-_]bridge\S*\s+telegram\s*$")


def path() -> Path:
    return store.STATE / "telegram.pid"


@dataclass(frozen=True)
class Holder:
    """The process that holds the lock. `pid` is None in the instant between its taking the lock and its writing its pid."""

    pid: int | None

    def __str__(self) -> str:
        return f"pid {self.pid}" if self.pid is not None else "pid not yet known"


class Busy(RuntimeError):
    def __init__(self, holder: Holder) -> None:
        super().__init__(f"the bot is already running ({holder}); Telegram allows one poller per bot")
        self.holder = holder


def _pid(fd: int) -> int | None:
    try:
        return int(os.pread(fd, 32, 0).decode("ascii", "replace"))
    except ValueError:
        return None


def _is_an_old_bot(pid: int | None) -> bool:
    """Whether `pid` is a bot of the version before the lock: alive, and run as `agent-bridge telegram`."""
    if pid is None or pid == os.getpid():
        return False
    try:
        done = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return BOT_COMMAND.search(done.stdout.strip()) is not None


@contextlib.contextmanager
def hold() -> Iterator[None]:
    """Hold the lock while the `with` block runs, or raise Busy: another bot holds it."""
    store.ensure_dirs()
    fd = os.open(path(), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy(Holder(_pid(fd))) from None
        if _is_an_old_bot(old := _pid(fd)):
            raise Busy(Holder(old))
        os.ftruncate(fd, 0)
        os.pwrite(fd, str(os.getpid()).encode("ascii"), 0)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                os.ftruncate(fd, 0)  # tidy: a clean stop leaves no pid for anyone to read
    finally:
        os.close(fd)  # drops the lock


def holder() -> Holder | None:
    """Who holds the lock, or None when no bot runs. Asks the kernel: it does not trust the pid in the file."""
    try:
        fd = os.open(path(), os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # a shared lock conflicts with the bot's exclusive one only
        except BlockingIOError:
            return Holder(_pid(fd))
        return Holder(pid) if _is_an_old_bot(pid := _pid(fd)) else None
    finally:
        os.close(fd)
