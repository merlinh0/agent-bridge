"""`agent-bridge brief install | remove | status` against a fake launchd and a temporary ~/Library: the real ones are never touched."""

from __future__ import annotations

import json
import plistlib
from collections.abc import Mapping
from pathlib import Path

import pytest
from brief_world import write_prefs
from launchd_world import FakeLaunchd

from agent_bridge import brief, brief_schedule, cli, launchd, proc, store

UID = 501
LABEL = "com.merlinh0.agent-bridge.brief"
COMMAND = ("/opt/ab/agent-bridge", "brief", "run")


class Mac:
    def __init__(self, home: Path, zone: str | None = "Europe/Paris", platform: str = "darwin") -> None:
        self.home, self.launchd, self.lines = home, FakeLaunchd(), list[str]()
        self.machine = brief_schedule.Machine(platform, UID, lambda: zone)
        self.agents = home / "Library/LaunchAgents"

    def scheduler(self, env: Mapping[str, str] | None = None) -> brief_schedule.Scheduler:
        env = {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", **(env or {})}
        return brief_schedule.Scheduler(COMMAND, self.agents, self.home, env, self.launchd, self.machine, self.lines.append)

    def plist(self) -> dict:
        return plistlib.loads((self.agents / f"{LABEL}.plist").read_bytes())


@pytest.fixture
def mac(state, tmp_path) -> Mac:
    return Mac(tmp_path / "home")


def test_install_writes_the_template_when_there_is_no_preferences_file_and_schedules_it(mac):
    assert mac.scheduler().install() == 0

    assert json.loads(brief.prefs_path().read_text()) == brief.TEMPLATE  # the user's choices, nothing else
    job = mac.plist()
    assert job["Label"] == LABEL and job["ProgramArguments"] == list(COMMAND)
    assert job["StartCalendarInterval"] == [{"Hour": 8, "Minute": 30, "Weekday": d} for d in (1, 2, 3, 4, 5)]  # Monday to Friday
    log = str(store.STATE / "brief.log")
    assert (job["StandardOutPath"], job["StandardErrorPath"]) == (log, log)
    assert job["RunAtLoad"] is False and job["WorkingDirectory"] == str(mac.home)
    assert job["EnvironmentVariables"] == {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
        "HOME": str(mac.home),
    }  # gh and omp are found
    assert mac.launchd.verbs() == [f"bootstrap {LABEL}.plist"]
    assert f"  loaded   {LABEL}: mon, tue, wed, thu, fri at 08:30 Europe/Paris" in mac.lines
    assert (mac.agents / f"{LABEL}.plist").stat().st_mode & 0o777 == 0o644


def test_install_follows_the_users_file_and_never_overwrites_it(mac):
    data = write_prefs({"github": True}, time="07:05", days=["sun", "sat"])

    mac.scheduler().install()

    assert json.loads(brief.prefs_path().read_text()) == data
    assert mac.plist()["StartCalendarInterval"] == [
        {"Hour": 7, "Minute": 5, "Weekday": 6},
        {"Hour": 7, "Minute": 5, "Weekday": 0},
    ]  # launchd: Sunday is 0


def test_installing_again_changes_nothing(mac):
    mac.scheduler().install()
    before = (mac.agents / f"{LABEL}.plist").read_bytes()
    mac.lines.clear()
    mac.launchd.calls.clear()

    assert mac.scheduler().install() == 0

    assert mac.lines == ["Nothing to change."] and mac.launchd.verbs() == []
    assert (mac.agents / f"{LABEL}.plist").read_bytes() == before


def test_a_new_time_replaces_the_plist_and_reloads_the_job(mac):
    mac.scheduler().install()
    write_prefs(time="09:15")
    mac.launchd.calls.clear()

    assert mac.scheduler().install() == 0

    assert mac.plist()["StartCalendarInterval"][0] == {"Hour": 9, "Minute": 15, "Weekday": 1}
    assert mac.launchd.verbs() == [f"bootout {LABEL}", f"bootstrap {LABEL}.plist"]


def test_a_job_that_launchd_lost_is_loaded_again_without_rewriting_its_plist(mac):
    mac.scheduler().install()
    del mac.launchd.loaded[LABEL]  # a reboot, a `launchctl bootout` by hand
    mac.launchd.calls.clear()

    mac.scheduler().install()

    assert mac.launchd.verbs() == [f"bootstrap {LABEL}.plist"]


def test_the_plist_carries_the_variables_that_move_files_and_never_a_secret(mac):
    shell = {
        "AGENT_BRIDGE_HOME": "/data/ab", "AGENT_BRIDGE_GH": "/opt/gh", "AGENT_BRIDGE_OMP": "/opt/omp", "PI_CODING_AGENT_DIR": "/data/omp",
        "GH_CONFIG_DIR": "/data/gh", "GH_TOKEN": "ghp_secret", "AGENT_BRIDGE_TELEGRAM_TOKEN": "123456:secret", "ANTHROPIC_API_KEY": "sk-x",
        "EDITOR": "vim", "OMP_PROFILE": "",
    }  # fmt: skip

    mac.scheduler(shell).install()

    environment = mac.plist()["EnvironmentVariables"]
    assert environment == {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "HOME": str(mac.home), "AGENT_BRIDGE_HOME": "/data/ab", "AGENT_BRIDGE_GH": "/opt/gh",
        "AGENT_BRIDGE_OMP": "/opt/omp", "PI_CODING_AGENT_DIR": "/data/omp", "GH_CONFIG_DIR": "/data/gh",
    }  # fmt: skip
    text = (mac.agents / f"{LABEL}.plist").read_text()
    assert "secret" not in text and "sk-x" not in text and "EDITOR" not in text  # a plist is readable by every account


def test_a_file_that_cannot_be_run_a_mac_in_another_zone_and_a_machine_without_launchd_are_not_scheduled(state, tmp_path):
    brief.prefs_path().write_text(json.dumps({**brief.TEMPLATE, "max_cost": 0}), encoding="utf-8")
    mac = Mac(tmp_path / "h1")
    with pytest.raises(brief.BriefError, match="max_cost must be more than 0"):
        mac.scheduler().install()

    write_prefs()
    abroad = Mac(tmp_path / "h2", zone="America/New_York")
    with pytest.raises(launchd.LaunchdError, match="this Mac is set to America/New_York.*Europe/Paris"):
        abroad.scheduler().install()
    with pytest.raises(launchd.LaunchdError, match="only macOS has launchd"):
        Mac(tmp_path / "h3", platform="linux").scheduler().install()

    unknown = Mac(tmp_path / "h4", zone=None)
    unknown.scheduler().install()  # said, not refused: the zone could not be told
    assert "warning: cannot tell which time zone this Mac is set to; the time is read as Europe/Paris" in unknown.lines
    assert mac.launchd.calls == [] and abroad.launchd.calls == []


def test_remove_unloads_the_job_and_deletes_its_plist_and_keeps_the_users_file_and_the_state(mac):
    mac.scheduler().install()
    brief.State({"github": "2026-12-11T07:00:00Z"}, {}, {}).save(brief.state_path())

    assert mac.scheduler().remove() == 0

    assert not (mac.agents / f"{LABEL}.plist").exists() and LABEL not in mac.launchd.loaded
    assert brief.prefs_path().is_file() and brief.state_path().is_file()
    mac.lines.clear()
    assert mac.scheduler().remove() == 0 and mac.lines == ["No scheduled brief to remove."]


def test_status_tells_whether_the_brief_will_come_and_what_the_last_run_did(mac):
    scheduler = mac.scheduler()
    assert scheduler.status() == 1 and "  launchd  not loaded" in mac.lines  # nothing installed yet
    scheduler.install()
    mac.lines.clear()
    assert scheduler.status() == 0
    assert mac.lines[0] == f"brief    {LABEL}: mon, tue, wed, thu, fri at 08:30 Europe/Paris"
    assert f"  plist    {mac.agents / f'{LABEL}.plist'}: up to date" in mac.lines
    assert "  launchd  loaded; runs 0; last exit code (never exited)" in mac.lines
    assert f"  log      {store.STATE / 'brief.log'} (never written)" in mac.lines and "  last run none yet" in mac.lines

    brief.State(
        {"github": "2026-12-11T07:00:00Z", "slack": "2026-12-10T09:00:00Z"},
        {},
        {
            "2026-12-10": {"status": "sent", "message_id": 9},
            "2026-12-11": {
                "status": "sent",
                "message_id": 12,
                "lines": 11,
                "cost": 0.0731,
                "unavailable": ["slack"],
                "partial": ["linear"],
            },
        },
    ).save(brief.state_path())
    mac.lines.clear()
    assert scheduler.status() == 0
    assert (
        "  last run 2026-12-11: sent (message 12, 11 lines, $0.0731, slack unavailable, linear partly unavailable)" in mac.lines
    )
    assert "  bookmark github: 2026-12-11T07:00:00Z" in mac.lines and "  bookmark slack: 2026-12-10T09:00:00Z" in mac.lines


@pytest.mark.parametrize(
    ("record", "text"),
    [
        (
            {"status": "sending", "started": "x"},
            "started, and never recorded as sent: it may or may not have been posted (the next run posts a note)",
        ),
        (
            {"status": "noted", "message_id": 3},
            "a note instead of a second brief (message 3): the first run's send was never confirmed",
        ),
        (
            {"status": "failed", "reason": "Telegram sendMessage failed:\nHTTP 400"},
            "failed: Telegram sendMessage failed: HTTP 400",
        ),
        ({"status": "refused", "reason": "brief.json is missing"}, "refused: brief.json is missing"),
        (
            {"status": "sent", "message_id": 12, "lines": 9, "cost": 0.01, "layout": "plain, because omp failed (exit 1)"},
            "sent (message 12, 9 lines, $0.0100, plain, because omp failed (exit 1))",  # a brief without its model says why
        ),
        (
            {"status": "sent", "message_id": 12, "lines": 9, "cost": 0.01, "layout": "by the model"},
            "sent (message 12, 9 lines, $0.0100)",
        ),
        (
            {
                "status": "sent",
                "message_id": 12,
                "lines": 9,
                "cost": 0.01,
                "layout": "by the model",
                "refused": [{"source": "linear", "tool": "whoami"}, {"source": "slack", "tool": "send_message"}],
            },
            "sent (message 12, 9 lines, $0.0100, the gate refused linear whoami, slack send_message)",
        ),
        (
            {"status": "sent", "message_id": 12, "lines": 9, "cost": 0.05, "layout": "by the model", "asked_again": ["slack"]},
            "sent (message 12, 9 lines, $0.0500, slack asked twice)",
        ),
        (
            {"status": "sent", "message_id": 12, "lines": 9, "cost": 0.02, "layout": "by the model", "dropped": {"slack": 2}},
            "sent (message 12, 9 lines, $0.0200, slack 2 dropped: id not verifiable)",
        ),
    ],
)
def test_status_says_how_each_kind_of_run_ended(mac, record, text):
    mac.scheduler().install()
    brief.State({}, {}, {"2026-12-11": record}).save(brief.state_path())
    mac.lines.clear()

    mac.scheduler().status()

    assert f"  last run 2026-12-11: {text}" in mac.lines


def test_status_is_not_ok_when_the_job_drifted_failed_or_the_files_cannot_be_read(mac):
    scheduler = mac.scheduler()
    scheduler.install()
    write_prefs(time="09:15")  # the file moved on, the plist did not
    assert scheduler.status() == 1 and any(
        "differs from brief.json: run `agent-bridge brief install`" in line for line in mac.lines
    )
    write_prefs()
    mac.launchd.loaded[LABEL] = "\truns = 4\n\tlast exit code = 1\n"
    mac.lines.clear()
    assert scheduler.status() == 1 and "  launchd  loaded; runs 4; last exit code 1" in mac.lines
    mac.launchd.loaded[LABEL] = "\truns = 4\n\tlast exit code = 0\n"
    assert scheduler.status() == 0

    brief.state_path().write_text("nonsense", encoding="utf-8")
    assert scheduler.status() == 1 and any("brief-state.json" in line for line in mac.lines)
    brief.prefs_path().write_text("{", encoding="utf-8")
    mac.lines.clear()
    assert scheduler.status() == 1 and mac.lines[0].startswith("prefs    ") and "cannot be read as JSON" in mac.lines[0]
    mac.machine = brief_schedule.Machine("darwin", UID, lambda: "Asia/Tokyo")
    write_prefs()
    brief.state_path().unlink()
    mac.lines.clear()
    assert mac.scheduler().status() == 1 and any(line.startswith("warning: this Mac is set to Asia/Tokyo") for line in mac.lines)


def test_launchctl_failing_is_an_error_that_says_what_launchctl_said(mac):
    scheduler = mac.scheduler()
    scheduler.install()
    mac.launchd.loaded[LABEL] = "x"
    write_prefs(time="09:15")

    def refuse(argv, **kwargs):
        if argv[1] == "print":
            return proc.Done(0, "x", "")
        return proc.Done(5, "", "Boot-out failed: 5: Input/output error")

    broken = brief_schedule.Scheduler(COMMAND, mac.agents, mac.home, {}, refuse, mac.machine, mac.lines.append)
    with pytest.raises(launchd.LaunchdError, match=r"launchctl bootout .* failed \(5\): Boot-out failed: 5: Input/output error"):
        broken.install()


# --- the command line ------------------------------------------------------------------------------------------------------


def test_the_command_line_runs_the_brief_or_the_job_and_passes_the_dry_run_only_to_run(monkeypatch):
    ran = []
    monkeypatch.setattr(brief, "live", lambda: "context")
    monkeypatch.setattr(brief, "run", lambda ctx, dry_run=False: ran.append((ctx, dry_run)))

    cli.main(["brief", "run"])
    cli.main(["brief", "run", "--dry-run"])

    assert ran == [("context", False), ("context", True)]
    with pytest.raises(SystemExit, match="--dry-run belongs to `agent-bridge brief run`"):
        cli.main(["brief", "install", "--dry-run"])


def test_the_job_is_started_with_this_installations_launcher_and_a_failing_status_is_the_exit_code(monkeypatch):
    seen = []
    real = brief_schedule.live

    class Stub:
        def status(self):
            return 1

    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/ab/agent-bridge", "serve"])
    monkeypatch.setattr(brief_schedule, "live", lambda command: seen.append(command) or Stub())

    with pytest.raises(SystemExit) as caught:
        cli.main(["brief", "status"])

    assert seen == [["/opt/ab/agent-bridge"]] and caught.value.code == 1
    assert real(["/opt/ab/agent-bridge"]).command == ("/opt/ab/agent-bridge", "brief", "run")


def test_the_brief_moves_its_log_aside_when_it_has_grown_and_only_when_launchd_wrote_it(state, monkeypatch, capsys):
    log = brief.log_path()
    log.write_text("old\n" * 50)
    ran = []
    monkeypatch.setattr(brief, "live", lambda: "context")
    monkeypatch.setattr(brief, "run", lambda ctx, dry_run=False: ran.append(ctx))
    monkeypatch.setattr(launchd, "LOG_MAX_BYTES", 100)

    cli.main(["brief", "run"])  # by hand: stdout is not the log
    assert log.read_text() == "old\n" * 50 and not log.with_name("brief.log.1").exists()

    out = log.open("a", encoding="utf-8", buffering=1)  # under launchd: stdout is the log
    monkeypatch.setattr("sys.stdout", out)
    cli.main(["brief", "run"])
    out.close()

    assert log.with_name("brief.log.1").read_text() == "old\n" * 50
    assert log.read_text() == "brief.log was over 100 bytes: its earlier lines are in brief.log.1\n" and ran == [
        "context",
        "context",
    ]
