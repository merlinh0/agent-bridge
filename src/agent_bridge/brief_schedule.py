"""`agent-bridge brief install | remove | status`: the daily brief as a macOS launchd user agent, so that it runs without the bot.

One plist in `~/Library/LaunchAgents`, built from brief.json (time, days, timezone) the way forge schedules its own jobs
(forge's schedule.py): launchd runs a calendar job on the Mac's clock, so `install` refuses when the Mac is not set to the zone
brief.json names. A run missed because the Mac slept happens once when it wakes (launchd coalesces the missed starts); one missed
across a whole day is not made up. Output goes to `brief.log` in the state directory.

launchd starts a job with almost no environment: the plist carries the PATH it was installed from (gh and omp must be found in
it) and the variables that move where agent-bridge, gh and omp keep their files, never one that can hold a credential: the
Telegram token is read from the Keychain at run time, as the bot reads it.
"""

from __future__ import annotations

import os
import plistlib
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import brief, brief_sources, store

LABEL = "com.merlinh0.agent-bridge.brief"
SPAWN_SECONDS = 60  # one launchctl call; unmeasured, it answers at once
# The variables that move where agent-bridge, omp and gh keep their files. A plist is readable by every account: only names
# that hold a location go in it.
LOCATIONS = (
    "AGENT_BRIDGE_HOME",
    "AGENT_BRIDGE_GH",
    "AGENT_BRIDGE_OMP",
    "PI_CODING_AGENT_DIR",
    "OMP_PROFILE",
    "GH_CONFIG_DIR",
    "XDG_CONFIG_HOME",
)


class ScheduleError(RuntimeError):
    """The job cannot be installed, removed or read. Nothing was changed past what the message says."""


def local_zone() -> str | None:
    """The IANA name the Mac is set to, read from /etc/localtime; None when it cannot be told."""
    try:
        target = os.readlink("/etc/localtime")
    except OSError:
        return None
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else None


@dataclass(frozen=True)
class Machine:
    """What `brief install` asks of the machine, injected so that tests never touch the real launchd."""

    platform: str = sys.platform
    uid: int = field(default_factory=os.getuid)
    zone: Callable[[], str | None] = local_zone


@dataclass(frozen=True)
class Scheduler:
    command: tuple[str, ...]  # how to run this installation's `brief run`: the launcher, then brief and run
    agents_dir: Path  # ~/Library/LaunchAgents
    home: Path
    env: Mapping[str, str]  # the job runs with this PATH
    spawn: brief_sources.Spawn
    machine: Machine
    out: Callable[[str], None]

    @property
    def plist_path(self) -> Path:
        return self.agents_dir / f"{LABEL}.plist"

    def plist(self, prefs: brief.Prefs) -> str:
        """What launchd is told: one start per chosen day (launchd counts Sunday as 0 and Monday as 1)."""
        at = [{"Hour": prefs.hour, "Minute": prefs.minute, "Weekday": (brief.DAYS.index(day) + 1) % 7} for day in prefs.days]
        environment = {"PATH": self.env.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home)}
        environment |= {name: self.env[name] for name in LOCATIONS if self.env.get(name)}
        log = str(brief.log_path())
        document = {
            "Label": LABEL,
            "ProgramArguments": list(self.command),
            "StartCalendarInterval": at,
            "StandardOutPath": log,
            "StandardErrorPath": log,
            "WorkingDirectory": str(self.home),
            "EnvironmentVariables": environment,
            "ProcessType": "Background",
            "RunAtLoad": False,
        }
        return plistlib.dumps(document, sort_keys=True).decode("utf-8")

    # --- launchctl ---

    def launchctl(self, *args: str) -> brief_sources.Done:
        return self.spawn(["launchctl", *args], env=self.env, timeout=SPAWN_SECONDS)

    def _target(self) -> str:
        return f"gui/{self.machine.uid}/{LABEL}"

    def loaded(self) -> brief_sources.Done | None:
        done = self.launchctl("print", self._target())
        return done if done.code == 0 else None

    def _unload(self) -> None:
        if self.loaded() is not None and (done := self.launchctl("bootout", self._target())).code != 0:
            raise ScheduleError(f"launchctl bootout {LABEL} failed ({done.code}): {_clip(done.err or done.out)}")

    def _load(self) -> None:
        done = self.launchctl("bootstrap", f"gui/{self.machine.uid}", str(self.plist_path))
        if done.code != 0:
            raise ScheduleError(f"launchctl bootstrap {LABEL} failed ({done.code}): {_clip(done.err or done.out)}")

    # --- commands ---

    def install(self) -> int:
        if self.machine.platform != "darwin":
            raise ScheduleError("brief install writes a launchd agent, and only macOS has launchd")
        if not brief.prefs_path().exists():
            store.ensure_dirs()
            store.write_json(brief.prefs_path(), brief.TEMPLATE)
            self.out(f"  wrote    {brief.prefs_path()}: the template with your choices; edit it, then install again to follow it")
        prefs = brief.load_prefs()  # a brief.json that cannot be run is not scheduled
        zone = self.machine.zone()
        if zone is not None and zone != prefs.zone.key:
            raise ScheduleError(
                f"this Mac is set to {zone} and brief.json's timezone is {prefs.zone.key}: launchd runs jobs on the Mac's clock, "
                "so the brief would come at the wrong time. Change one of them"
            )
        if zone is None:
            self.out(f"warning: cannot tell which time zone this Mac is set to; the time is read as {prefs.zone.key}")
        wanted, path = self.plist(prefs), self.plist_path
        changed = not path.is_file() or path.read_text(encoding="utf-8") != wanted
        if changed:
            self._unload()
            store.ensure_dirs()  # launchd does not create the directory of a log
            path.parent.mkdir(parents=True, exist_ok=True)
            store.write_text(path, wanted)
            path.chmod(0o644)  # what launchd agents are
            self.out(f"  wrote    {path}")
        if self.loaded() is None:
            self._load()
            self.out(f"  loaded   {LABEL}: {describe(prefs)}")
        elif not changed:
            self.out("Nothing to change.")
        return 0

    def remove(self) -> int:
        path = self.plist_path
        if self.loaded() is None and not path.exists():
            self.out("No scheduled brief to remove.")
            return 0
        self._unload()
        path.unlink(missing_ok=True)
        self.out(f"  removed  {path}; brief.json and the state in {store.STATE} are kept")
        return 0

    def status(self) -> int:
        ok = True
        try:
            prefs: brief.Prefs | None = brief.load_prefs()
        except brief.BriefError as e:
            prefs, ok = None, False
            self.out(f"prefs    {e}")
        if prefs is not None:
            self.out(f"brief    {LABEL}: {describe(prefs)}")
            zone = self.machine.zone()
            if zone is not None and zone != prefs.zone.key:
                self.out(f"warning: this Mac is set to {zone}, brief.json's timezone is {prefs.zone.key}: the time is off")
                ok = False
            plist = self.plist_path
            if not plist.is_file():
                text = "missing: run `agent-bridge brief install`"
            else:
                text = (
                    "up to date"
                    if plist.read_text(encoding="utf-8") == self.plist(prefs)
                    else "differs from brief.json: run `agent-bridge brief install`"
                )
            self.out(f"  plist    {plist}: {text}")
            ok &= text == "up to date"
        service = self.loaded()
        if service is None:
            self.out("  launchd  not loaded")
            ok = False
        else:
            exited = re.search(r"last exit code = (-?\d+|\(never exited\))", service.out)
            runs = re.search(r"\bruns = (\d+)", service.out)
            code = exited[1] if exited else "unknown"
            self.out(f"  launchd  loaded; runs {runs[1] if runs else 'unknown'}; last exit code {code}")
            ok &= code in ("0", "(never exited)")
        log = brief.log_path()
        when = (
            datetime.fromtimestamp(log.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            if log.is_file()
            else "never written"
        )
        self.out(f"  log      {log} ({when})")
        try:
            state = brief.State.load(brief.state_path())
        except brief.BriefError as e:
            self.out(f"  state    {e}")
            return 1
        if state.runs:
            day = max(state.runs)
            self.out(f"  last run {day}: {_run_text(state.runs[day])}")
        else:
            self.out("  last run none yet")
        for source, at in sorted(state.bookmarks.items()):
            self.out(f"  bookmark {source}: {at}")
        return 0 if ok else 1


def describe(prefs: brief.Prefs) -> str:
    return f"{', '.join(prefs.days)} at {prefs.hour:02d}:{prefs.minute:02d} {prefs.zone.key}"


def _run_text(record: dict) -> str:
    """A run record as one line: what happened, and what it cost or why it did not."""
    status = record["status"]
    if status == "sent":
        unavailable = f", {', '.join(record['unavailable'])} unavailable" if record.get("unavailable") else ""
        partial = f", {', '.join(record['partial'])} partly unavailable" if record.get("partial") else ""
        cost = f"${record.get('cost', 0):.4f}"
        return f"sent (message {record['message_id']}, {record.get('lines', '?')} lines, {cost}{unavailable}{partial})"
    if status == "noted":
        return f"a note instead of a second brief (message {record['message_id']}): the first run's send was never confirmed"
    if status == "sending":
        return "started, and never recorded as sent: it may or may not have been posted (the next run posts a note)"
    return f"{status}: {_clip(str(record.get('reason', '')))}"


def _clip(text: str) -> str:
    return " ".join(text.split())[:300]


def live(command: list[str]) -> Scheduler:
    """The scheduler for this machine; `command` is the argv that starts agent-bridge from launchd (without `brief run`)."""
    home = Path.home()
    return Scheduler(
        (*command, "brief", "run"), home / "Library/LaunchAgents", home, dict(os.environ), brief_sources.spawn, Machine(), print
    )
