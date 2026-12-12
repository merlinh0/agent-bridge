"""`agent-bridge brief install | remove | status`: the daily brief as a macOS launchd user agent, so that it runs without the bot.

One plist in `~/Library/LaunchAgents`, built from brief.json (time, days, timezone) the way forge schedules its own jobs
(forge's schedule.py): launchd runs a calendar job on the Mac's clock, so `install` refuses when the Mac is not set to the zone
brief.json names. A run missed because the Mac slept happens once when it wakes (launchd coalesces the missed starts); one missed
across a whole day is not made up. Output goes to `brief.log` in the state directory. What every launchd job of agent-bridge
shares (the plist's common keys, the environment launchd gives it, `launchctl`) is in `launchd`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import brief, launchd, proc, store

LABEL = launchd.label("brief")


def local_zone() -> str | None:
    """The IANA name the Mac is set to, read from /etc/localtime; None when it cannot be told."""
    try:
        target = os.readlink("/etc/localtime")
    except OSError:
        return None
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else None


@dataclass(frozen=True)
class Machine(launchd.Machine):
    """What `brief install` asks of the machine: launchd's, and the time zone the Mac is set to."""

    zone: Callable[[], str | None] = local_zone


@dataclass(frozen=True)
class Scheduler:
    command: tuple[str, ...]  # how to run this installation's `brief run`: the launcher, then brief and run
    agents_dir: Path  # ~/Library/LaunchAgents
    home: Path
    env: Mapping[str, str]  # the job runs with this PATH
    spawn: proc.Spawn
    machine: Machine
    out: Callable[[str], None]

    @property
    def job(self) -> launchd.Job:
        return launchd.Job(LABEL, self.agents_dir, self.home, self.env, self.spawn, self.machine, self.out)

    def plist(self, prefs: brief.Prefs) -> str:
        """What launchd is told: one start per chosen day (launchd counts Sunday as 0 and Monday as 1)."""
        at = [{"Hour": prefs.hour, "Minute": prefs.minute, "Weekday": (brief.DAYS.index(day) + 1) % 7} for day in prefs.days]
        return self.job.plist(self.command, brief.log_path(), {"StartCalendarInterval": at, "RunAtLoad": False})

    # --- commands ---

    def install(self) -> int:
        self.job.require_macos("brief install")
        if not brief.prefs_path().exists():
            store.ensure_dirs()
            store.write_json(brief.prefs_path(), brief.TEMPLATE)
            self.out(f"  wrote    {brief.prefs_path()}: the template with your choices; edit it, then install again to follow it")
        prefs = brief.load_prefs()  # a brief.json that cannot be run is not scheduled
        zone = self.machine.zone()
        if zone is not None and zone != prefs.zone.key:
            raise launchd.LaunchdError(
                f"this Mac is set to {zone} and brief.json's timezone is {prefs.zone.key}: launchd runs jobs on the Mac's clock, "
                "so the brief would come at the wrong time. Change one of them"
            )
        if zone is None:
            self.out(f"warning: cannot tell which time zone this Mac is set to; the time is read as {prefs.zone.key}")
        self.job.apply(self.plist(prefs), describe(prefs))
        return 0

    def remove(self) -> int:
        return self.job.remove("No scheduled brief to remove.", f"brief.json and the state in {store.STATE} are kept")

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
            text = {
                "missing": "missing: run `agent-bridge brief install`",
                "up to date": "up to date",
                "differs": "differs from brief.json: run `agent-bridge brief install`",
            }[self.job.plist_state(self.plist(prefs))]
            self.out(f"  plist    {self.job.plist_path}: {text}")
            ok &= text == "up to date"
        service = self.job.service()
        if service is None:
            self.out("  launchd  not loaded")
            ok = False
        else:
            code = service.last_exit or "unknown"
            self.out(f"  launchd  loaded; runs {'unknown' if service.runs is None else service.runs}; last exit code {code}")
            ok &= code in ("0", "(never exited)")
        log = brief.log_path()
        self.out(f"  log      {log} ({launchd.log_when(log)})")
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
        refused = [f"{r['source']} {r['tool']}" for r in record.get("refused", [])]
        gate = f", the gate refused {', '.join(refused)}" if refused else ""  # not a lost read: what it looked for is all there
        twice = "".join(f", {s} asked twice" for s in record.get("asked_again", []))  # its first answer could not be used
        left_out = "".join(f", {s} {n} dropped: id not verifiable" for s, n in record.get("dropped", {}).items())
        cost = f"${record.get('cost', 0):.4f}"
        plain = f", {launchd.clip(record['layout'])}" if str(record.get("layout", "")).startswith("plain") else ""
        return f"sent (message {record['message_id']}, {record.get('lines', '?')} lines, {cost}{unavailable}{partial}{gate}{twice}{left_out}{plain})"
    if status == "noted":
        return f"a note instead of a second brief (message {record['message_id']}): the first run's send was never confirmed"
    if status == "sending":
        return "started, and never recorded as sent: it may or may not have been posted (the next run posts a note)"
    return f"{status}: {launchd.clip(str(record.get('reason', '')))}"


def live(command: list[str]) -> Scheduler:
    """The scheduler for this machine; `command` is the argv that starts agent-bridge from launchd (without `brief run`)."""
    home = Path.home()
    return Scheduler(
        (*command, "brief", "run"), home / "Library/LaunchAgents", home, dict(os.environ), proc.spawn, Machine(), print
    )
