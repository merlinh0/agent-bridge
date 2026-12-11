"""A macOS launchd user agent, as the two jobs agent-bridge installs need it: the daily brief and the Telegram bot.

What differs between the jobs (when each starts, what `install` checks first, what `status` adds) lives in `brief_schedule` and
`bot_schedule`. What launchd does for both is here: the plist, `launchctl`, and the way a job is loaded, replaced and removed.

launchd starts a job with almost no environment: the plist carries the PATH it was installed from (gh and omp must be found in
it) and the variables that move where agent-bridge, omp, gh, forge and Tern keep their files, never one that can hold a
credential: the Telegram token is read from the Keychain at run time, as the bot reads it.
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import proc, store

PREFIX = "com.merlinh0.agent-bridge."
SPAWN_SECONDS = 60  # one launchctl call; unmeasured, it answers at once
EXIT_TIMEOUT = (
    5  # seconds launchd gives a job to end after SIGTERM, then kills it: `exit timeout = 5` in `launchctl print` on macOS 27.0.1
)
STOP_MARGIN_SECONDS = 5  # how long past that `unload` still waits for a job to be gone: unmeasured
STOP_POLL_SECONDS = 0.5
# The variables that decide where agent-bridge, omp, gh, forge and Tern keep their files and which of them it runs. A plist is
# readable by every account: only names that hold a location or a choice go in it, never one that can hold a credential.
PASS_THROUGH = (
    "AGENT_BRIDGE_HOME",
    "AGENT_BRIDGE_GH",
    "AGENT_BRIDGE_OMP",
    "AGENT_BRIDGE_TERN",
    "AGENT_BRIDGE_CLAUDE",
    "AGENT_BRIDGE_OVNFS",
    "AGENT_BRIDGE_FORGE",
    "AGENT_BRIDGE_ISOLATION",
    "AGENT_BRIDGE_TERN_SESSION",
    "AGENT_BRIDGE_OMP_SESSIONS",
    "PI_CODING_AGENT_DIR",
    "OMP_PROFILE",
    "GH_CONFIG_DIR",
    "CLAUDE_CONFIG_DIR",
    "XDG_CONFIG_HOME",
    "XDG_STATE_HOME",  # where forge's inbox is: the bot and forge must agree
)


class LaunchdError(RuntimeError):
    """The job cannot be installed, removed or read. Nothing was changed past what the message says."""


def label(job: str) -> str:
    return PREFIX + job


def clip(text: str) -> str:
    """One line of at most 300 characters: what a failed command said, for a message."""
    return " ".join(text.split())[:300]


@dataclass(frozen=True)
class Machine:
    """What `install` asks of the machine, injected so that tests never touch the real launchd."""

    platform: str = sys.platform
    uid: int = field(default_factory=os.getuid)


@dataclass(frozen=True)
class Service:
    """What `launchctl print` says of a loaded job; None for what it does not say. Read from the top level of the text only:
    a coalition or an event further down has a `state = active` of its own."""

    state: str | None  # running, not running, spawn scheduled
    pid: int | None  # while it runs
    runs: int | None
    last_exit: str | None  # its exit code, or `(never exited)`
    signal: str | None  # `Killed: 9`: the signal that ended it, when one did (then there is no exit code)


def _top(text: str, name: str, shape: str = r".+?") -> str | None:
    found = re.search(rf"^\t{re.escape(name)} = ({shape})[ \t]*$", text, re.MULTILINE)
    return found[1] if found else None


def parse_service(text: str) -> Service:
    pid, runs = _top(text, "pid", r"\d+"), _top(text, "runs", r"\d+")
    return Service(
        _top(text, "state"),
        int(pid) if pid else None,
        int(runs) if runs else None,
        _top(text, "last exit code", r"-?\d+|\(never exited\)"),
        _top(text, "last terminating signal"),
    )


def log_when(log: Path) -> str:
    """When a log file was last written, or that it never was."""
    if not log.is_file():
        return "never written"
    return datetime.fromtimestamp(log.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


LOG_MAX_BYTES = 1024 * 1024  # a log this big when a job starts is moved aside: unmeasured (about 10 000 stamped lines)


def rotate_log(log: Path, max_bytes: int | None = None) -> bool:
    """Keep a launchd log from growing for ever: when this process writes to `log` (its stdout is that file, which launchd opened)
    and the file is over `max_bytes` (LOG_MAX_BYTES), copy it to `<log>.1`, replacing the last copy, and empty it in place. In
    place, because launchd holds the file open for appending: renaming it would send every later line to the renamed copy. True when
    it rotated. A log that cannot be copied is left whole (nothing is emptied that was not saved) and never stops the job.
    Meant for the start of a job: nothing else writes the file at that moment, and nothing caps it between two starts."""
    try:
        out, there = os.fstat(sys.stdout.fileno()), log.stat()
    except (OSError, ValueError):  # no file descriptor (a test, a pipe closed), or no log yet
        return False
    if (out.st_dev, out.st_ino) != (there.st_dev, there.st_ino) or there.st_size <= (
        LOG_MAX_BYTES if max_bytes is None else max_bytes
    ):
        return False
    try:
        shutil.copyfile(log, log.with_name(log.name + ".1"))
        os.truncate(log, 0)
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class Job:
    """One launchd user agent: its label, its plist in `agents_dir`, and `launchctl` through an injectable `spawn`."""

    label: str
    agents_dir: Path  # ~/Library/LaunchAgents
    home: Path
    env: Mapping[str, str]  # the job runs with this PATH
    spawn: proc.Spawn
    machine: Machine
    out: Callable[[str], None]
    pause: Callable[[float], None] = time.sleep
    stop_seconds: float = EXIT_TIMEOUT + STOP_MARGIN_SECONDS  # how long `unload` waits for the job to be gone

    @property
    def plist_path(self) -> Path:
        return self.agents_dir / f"{self.label}.plist"

    def environment(self) -> dict[str, str]:
        environment = {"PATH": self.env.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home)}
        environment |= {name: self.env[name] for name in PASS_THROUGH if self.env.get(name)}
        return environment

    def plist(self, arguments: Sequence[str], log: Path, extra: Mapping[str, object]) -> str:
        """The plist text: what both jobs have, and `extra` (the keys that say when this one runs)."""
        document = {
            "Label": self.label,
            "ProgramArguments": list(arguments),
            "StandardOutPath": str(log),
            "StandardErrorPath": str(log),
            "WorkingDirectory": str(self.home),
            "EnvironmentVariables": self.environment(),
            "ProcessType": "Background",
            **extra,
        }
        return plistlib.dumps(document, sort_keys=True).decode("utf-8")

    def require_macos(self, command: str) -> None:
        if self.machine.platform != "darwin":
            raise LaunchdError(f"{command} writes a launchd agent, and only macOS has launchd")

    # --- launchctl ---

    def launchctl(self, *args: str) -> proc.Done:
        return self.spawn(["launchctl", *args], env=self.env, timeout=SPAWN_SECONDS)

    def _target(self) -> str:
        return f"gui/{self.machine.uid}/{self.label}"

    def loaded(self) -> proc.Done | None:
        done = self.launchctl("print", self._target())
        return done if done.code == 0 else None

    def service(self) -> Service | None:
        done = self.loaded()
        return parse_service(done.out) if done is not None else None

    def unload(self) -> None:
        """Boot the job out and wait until it is gone. `launchctl bootout` returns at once, while the job's process still ends
        (launchd sends SIGTERM and kills it after its exit timeout); a `bootstrap` before it is gone fails."""
        if self.loaded() is None:
            return
        if (done := self.launchctl("bootout", self._target())).code != 0:
            raise LaunchdError(f"launchctl bootout {self.label} failed ({done.code}): {clip(done.err or done.out)}")
        for _ in range(int(self.stop_seconds / STOP_POLL_SECONDS)):
            if self.loaded() is None:
                return
            self.pause(STOP_POLL_SECONDS)
        raise LaunchdError(f"{self.label} is still stopping {self.stop_seconds:.0f} s after launchctl bootout")

    def load(self) -> None:
        done = self.launchctl("bootstrap", f"gui/{self.machine.uid}", str(self.plist_path))
        if done.code != 0:
            raise LaunchdError(f"launchctl bootstrap {self.label} failed ({done.code}): {clip(done.err or done.out)}")

    # --- commands ---

    def plist_state(self, wanted: str) -> str:
        """`missing`, `up to date` or `differs`: the plist on disk against the one `install` would write now."""
        path = self.plist_path
        if not path.is_file():
            return "missing"
        return "up to date" if path.read_text(encoding="utf-8") == wanted else "differs"

    def apply(self, wanted: str, description: str) -> bool:
        """Make launchd run `wanted`: write the plist when it differs (unloading the job it replaces), load the job if it is not.
        True when the job was started by this call, False when it was already loaded and the plist is as it should be."""
        path = self.plist_path
        changed = self.plist_state(wanted) != "up to date"
        if changed:
            self.unload()
            store.ensure_dirs()  # launchd does not create the directory of a log
            path.parent.mkdir(parents=True, exist_ok=True)
            store.write_text(path, wanted)
            path.chmod(0o644)  # what launchd agents are
            self.out(f"  wrote    {path}")
        if self.loaded() is None:
            self.load()
            self.out(f"  loaded   {self.label}: {description}")
            return True
        if not changed:
            self.out("Nothing to change.")
        return False

    def remove(self, absent: str, kept: str) -> int:
        """Unload the job and delete its own plist (and no other file). `absent` is said when there was nothing to remove."""
        path = self.plist_path
        if self.loaded() is None and not path.exists():
            self.out(absent)
            return 0
        self.unload()
        path.unlink(missing_ok=True)
        self.out(f"  removed  {path}; {kept}")
        return 0
