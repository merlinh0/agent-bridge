"""`agent-bridge telegram install | remove | status` against a fake launchd and a temporary ~/Library: the real ones are never touched.

The bot is played by the fake launchd's `on_load`: what the real one does when launchd starts it (a pid, a line in the log,
the lock), or what it does when it cannot (an error line, an exit code).
"""

from __future__ import annotations

import dataclasses
import plistlib
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest
from launchd_world import FakeLaunchd, running, waiting

from agent_bridge import bot_schedule, botlock, cli, inbox, launchd, remote, store, telegram

UID = 501
LABEL = "com.merlinh0.agent-bridge.telegram"
COMMAND = ("/opt/ab/agent-bridge", "telegram")
PATH = "/opt/homebrew/bin:/usr/bin:/bin"


class Mac:
    def __init__(self, home: Path, platform: str = "darwin") -> None:
        self.home, self.launchd, self.lines = home, FakeLaunchd(UID), list[str]()
        self.machine = launchd.Machine(platform, UID)
        self.agents = home / "Library/LaunchAgents"
        self.caffeinate = home / "caffeinate"
        self.paired, self.token_error, self.lock = True, None, None  # who holds the bot's lock, if anyone
        self.pauses: list[float] = []
        home.mkdir(parents=True)
        self.caffeinate.write_text("#!/bin/sh\n")
        self.caffeinate.chmod(0o755)

    def scheduler(self, env: Mapping[str, str] | None = None) -> bot_schedule.Scheduler:
        def check_token() -> None:
            if self.token_error:
                raise RuntimeError(self.token_error)

        return bot_schedule.Scheduler(
            COMMAND, self.agents, self.home, {"PATH": PATH, **(env or {})}, self.launchd, self.machine, self.lines.append,
            paired=lambda: self.paired, check_token=check_token, holder=lambda: self.lock,
            pause=self.pauses.append, caffeinate=str(self.caffeinate),
        )  # fmt: skip

    def plist(self) -> dict:
        return plistlib.loads((self.agents / f"{LABEL}.plist").read_bytes())

    def log(self, *lines: str) -> None:
        store.STATE.mkdir(parents=True, exist_ok=True)
        with (store.STATE / "telegram.log").open("a", encoding="utf-8") as f:
            f.write("".join(line + "\n" for line in lines))

    def bot_connects(self, pid: int = 4242, username: str = "test_bot") -> None:
        def start(label: str, plist: Path) -> None:
            self.log(f"2026-12-11T18:50:00+01:00 Starting the bot (pid {pid})")
            self.log(f"2026-12-11T18:50:01+01:00 Telegram bot @{username} (https://t.me/{username})")
            self.log(f"2026-12-11T18:50:02+01:00 {remote.LISTENING}")
            self.launchd.loaded[label] = running(pid)
            self.lock = botlock.Holder(pid)

        self.launchd.on_load = start

    def bot_stops(self, *lines: str, exit_code: str = "1") -> None:
        def start(label: str, plist: Path) -> None:
            self.log("2026-12-11T18:50:00+01:00 Starting the bot (pid 4300)", *lines)
            self.launchd.loaded[label] = waiting(1, exit_code)

        self.launchd.on_load = start


@pytest.fixture
def mac(state, tmp_path) -> Mac:
    return Mac(tmp_path / "home")


def test_install_writes_the_job_loads_it_and_says_when_the_bot_is_connected(mac):
    mac.bot_connects()

    assert mac.scheduler().install() == 0

    job = mac.plist()
    assert job["Label"] == LABEL
    assert job["ProgramArguments"] == [
        str(mac.caffeinate),
        "-s",
        *COMMAND,
    ]  # caffeinate -s: awake on AC power, and it execs the bot
    assert job["RunAtLoad"] is True and job["KeepAlive"] == {
        "SuccessfulExit": False
    }  # a crash restarts it, a clean stop does not
    assert job["ThrottleInterval"] == 30 and job["ProcessType"] == "Background"
    assert job["ExitTimeOut"] == bot_schedule.EXIT_TIMEOUT_SECONDS
    log = str(store.STATE / "telegram.log")
    assert (job["StandardOutPath"], job["StandardErrorPath"]) == (log, log) and job["WorkingDirectory"] == str(mac.home)
    assert job["EnvironmentVariables"] == {"PATH": PATH, "HOME": str(mac.home)}
    assert mac.launchd.verbs() == [f"bootstrap {LABEL}.plist"]
    assert (mac.agents / f"{LABEL}.plist").stat().st_mode & 0o777 == 0o644
    assert f"  wrote    {mac.agents / f'{LABEL}.plist'}" in mac.lines
    assert mac.lines[-1] == f"  running  pid 4242: listening as @test_bot; the log is {log}"


def test_the_job_a_mac_gets_runs_caffeinate_on_the_launcher_of_this_installation():
    plist = plistlib.loads(bot_schedule.live(["/opt/ab/agent-bridge"]).plist().encode())

    assert plist["ProgramArguments"] == ["/usr/bin/caffeinate", "-s", "/opt/ab/agent-bridge", "telegram"]
    assert plist["KeepAlive"] == {"SuccessfulExit": False} and plist["RunAtLoad"] is True


def test_the_plist_carries_what_the_bot_needs_to_find_tern_forge_and_its_files_and_never_a_secret(mac):
    shell = {
        "AGENT_BRIDGE_HOME": "/data/ab", "AGENT_BRIDGE_TERN": "/opt/tern", "AGENT_BRIDGE_TERN_SESSION": "work", "XDG_STATE_HOME": "/data/state",
        "AGENT_BRIDGE_FORGE": "/opt/forge", "CLAUDE_CONFIG_DIR": "/data/claude", "AGENT_BRIDGE_ISOLATION": "worktree", "TERN_WINDOW_KEY": "3",
        "AGENT_BRIDGE_TELEGRAM_TOKEN": "123456:secret", "GH_TOKEN": "ghp_secret", "ANTHROPIC_API_KEY": "sk-x", "EDITOR": "vim",
    }  # fmt: skip
    mac.bot_connects()

    mac.scheduler(shell).install()

    assert mac.plist()["EnvironmentVariables"] == {
        "PATH": PATH, "HOME": str(mac.home), "AGENT_BRIDGE_HOME": "/data/ab", "AGENT_BRIDGE_TERN": "/opt/tern",
        "AGENT_BRIDGE_TERN_SESSION": "work", "XDG_STATE_HOME": "/data/state", "AGENT_BRIDGE_FORGE": "/opt/forge",
        "CLAUDE_CONFIG_DIR": "/data/claude", "AGENT_BRIDGE_ISOLATION": "worktree",
    }  # fmt: skip  # not TERN_WINDOW_KEY: a window that closes would break every tab the bot makes
    text = (mac.agents / f"{LABEL}.plist").read_text()
    assert "secret" not in text and "sk-x" not in text and "EDITOR" not in text  # a plist is readable by every account


def test_install_tells_a_bot_that_stopped_right_after_it_started_and_what_its_log_ends_with(mac):
    mac.log("2026-12-10T08:00:00+01:00 Telegram bot @old_bot (https://t.me/old_bot)")  # an earlier run's: not this start's
    mac.bot_stops("agent-bridge: the stored Telegram token does not look like one from @BotFather. Store it again with")

    assert mac.scheduler().install() == 1

    assert LABEL in mac.launchd.loaded  # left loaded: launchd tries again in 30 s, and `status` shows it
    assert any("stopped  the bot ended right after it started" in line for line in mac.lines)
    assert "    agent-bridge: the stored Telegram token does not look like one from @BotFather. Store it again with" in mac.lines
    assert not any("connected" in line for line in mac.lines)


def test_install_says_so_when_the_bot_never_finishes_starting(mac):
    mac.launchd.on_load = lambda label, plist: mac.launchd.loaded.__setitem__(label, running(4242))

    assert mac.scheduler().install() == 1

    assert len(mac.pauses) == int(bot_schedule.START_SECONDS / bot_schedule.POLL_SECONDS)
    assert any("has not finished starting after 20 s" in line for line in mac.lines)


def test_only_what_the_bot_wrote_after_this_start_says_it_is_listening(mac):
    mac.log(
        "2026-12-10T08:00:00+01:00 Telegram bot @old_bot (https://t.me/old_bot)", f"2026-12-10T08:00:01+01:00 {remote.LISTENING}"
    )
    mac.launchd.on_load = lambda label, plist: mac.launchd.loaded.__setitem__(label, running(4242))

    assert mac.scheduler().install() == 1

    assert not any("listening as" in line for line in mac.lines)


def test_installing_again_changes_nothing_and_says_whether_the_bot_runs(mac):
    mac.bot_connects()
    mac.scheduler().install()
    before = (mac.agents / f"{LABEL}.plist").read_bytes()
    mac.lines.clear()
    mac.launchd.calls.clear()

    assert mac.scheduler().install() == 0  # the bot holds the lock, and its process is the launchd job's: not "outside launchd"

    assert mac.lines[0] == "Nothing to change." and mac.lines[1].startswith("  running  pid 4242;")
    assert mac.launchd.verbs() == [] and (mac.agents / f"{LABEL}.plist").read_bytes() == before

    mac.launchd.loaded[LABEL] = waiting(7, "1")  # loaded, and its bot keeps failing: it holds no lock
    mac.lock = None
    mac.lines.clear()
    assert mac.scheduler().install() == 1 and any("launchd has the job and its bot is not up" in line for line in mac.lines)


def test_a_changed_plist_stops_the_running_bot_waits_until_it_is_gone_and_starts_it_again(mac):
    mac.bot_connects()
    mac.scheduler().install()
    mac.launchd.calls.clear()
    mac.launchd.lingering = 3  # bootout returns at once; the bot is still ending, and a bootstrap now fails with 5
    mac.pauses.clear()

    assert mac.scheduler({"PATH": "/usr/bin:/bin"}).install() == 0

    assert mac.launchd.verbs() == [f"bootout {LABEL}", f"bootstrap {LABEL}.plist"]
    assert mac.pauses[:3] == [launchd.STOP_POLL_SECONDS] * 3
    assert mac.plist()["EnvironmentVariables"]["PATH"] == "/usr/bin:/bin"


@pytest.mark.parametrize(
    ("what", "message"),
    [
        ("platform", "telegram install writes a launchd agent, and only macOS has launchd"),
        ("caffeinate", "is not there: the job runs the bot under it"),
        ("unpaired", "the bot is not paired yet, and a job has no terminal.*run `agent-bridge telegram` in a terminal"),
        ("token", "no Telegram bot token. Create a bot with @BotFather"),
        ("by hand", r"a bot already runs outside launchd \(pid 777\): stop it first \(Ctrl-C in the tab that runs it\)"),
    ],
)
def test_nothing_is_installed_that_could_not_work(mac, tmp_path, what, message):
    if what == "platform":
        mac = Mac(tmp_path / "linux", platform="linux")
    elif what == "caffeinate":
        mac.caffeinate.unlink()
    elif what == "unpaired":
        mac.paired = False
    elif what == "token":
        mac.token_error = (
            "no Telegram bot token. Create a bot with @BotFather, then store its token with\n  security add-generic-password"
        )
    else:
        mac.lock = botlock.Holder(777)  # started in a Tern tab: not the job's process

    with pytest.raises(RuntimeError, match=message):
        mac.scheduler().install()

    assert mac.launchd.verbs() == [] and not mac.agents.exists()  # nothing written, nothing loaded


def test_a_bot_by_hand_is_not_the_job_even_when_the_job_is_loaded_and_waiting_to_restart(mac):
    mac.bot_connects()
    mac.scheduler().install()
    mac.launchd.loaded[LABEL] = waiting(2, "1")  # launchd's own bot failed: the one by hand holds the lock
    mac.lock = botlock.Holder(777)

    with pytest.raises(RuntimeError, match=r"already runs outside launchd \(pid 777\)"):
        mac.scheduler().install()


def test_remove_stops_the_bot_waits_for_it_and_deletes_only_its_own_plist_and_keeps_the_state(mac):
    mac.bot_connects()
    mac.scheduler().install()
    other = mac.agents / "com.merlinh0.agent-bridge.brief.plist"  # the brief's job, and something that is not a job
    other.write_text("brief")
    (mac.agents / "notes.txt").write_text("mine")
    (store.STATE / "telegram.json").write_text('{"user_id": 1, "chat_id": 1, "offset": 0}')
    mac.launchd.lingering = 2
    mac.launchd.calls.clear()
    mac.lines.clear()

    assert mac.scheduler().remove() == 0

    assert not (mac.agents / f"{LABEL}.plist").exists() and LABEL not in mac.launchd.loaded
    assert other.read_text() == "brief" and (mac.agents / "notes.txt").read_text() == "mine"
    assert (store.STATE / "telegram.json").is_file() and (store.STATE / "telegram.log").is_file()
    assert mac.launchd.verbs() == [f"bootout {LABEL}"]
    assert mac.lines == [
        f"  removed  {mac.agents / f'{LABEL}.plist'}; the pairing and the rest of the state in {store.STATE}, and telegram.log, are kept"
    ]
    mac.lines.clear()
    assert mac.scheduler().remove() == 0 and mac.lines == ["No bot job to remove."]


def test_remove_keeps_the_plist_when_launchd_does_not_let_go_of_the_job(mac):
    mac.bot_connects()
    mac.scheduler().install()
    mac.launchd.lingering = 10_000

    with pytest.raises(launchd.LaunchdError, match=rf"{LABEL} is still stopping 20 s after launchctl bootout"):
        mac.scheduler().remove()

    assert (mac.agents / f"{LABEL}.plist").is_file()  # not forgotten while it may still run


def test_status_of_a_job_that_is_not_installed(mac):
    assert mac.scheduler().status() == 1

    assert mac.lines == [
        f"bot      {LABEL}: started at login and again 30 s after a crash, with the Mac kept awake on AC power",
        f"  plist    {mac.agents / f'{LABEL}.plist'}: missing: run `agent-bridge telegram install`",
        "  launchd  not loaded",
        "  lock     not held: no bot is running",
        "  paired   yes",
        f"  log      {store.STATE / 'telegram.log'} (never written)",
    ]


def test_status_of_a_bot_that_runs_says_its_pid_its_runs_and_how_big_its_log_is(mac):
    mac.bot_connects()
    mac.scheduler().install()
    (store.STATE / "telegram.log").write_bytes(b"x" * 2048)
    mac.launchd.loaded[LABEL] = running(4242, runs=3, last_exit="1")  # it crashed twice and is up again
    mac.lines.clear()

    assert mac.scheduler().status() == 0

    assert f"  plist    {mac.agents / f'{LABEL}.plist'}: up to date" in mac.lines
    assert "  launchd  loaded; running (pid 4242); runs 3; last exit code 1" in mac.lines
    assert "  lock     held by pid 4242: the job's bot" in mac.lines
    assert mac.lines[-1].startswith(f"  log      {store.STATE / 'telegram.log'} (20") and mac.lines[-1].endswith(", 2.0 KB)")


@pytest.mark.parametrize(
    ("print_text", "line"),
    [
        (waiting(3, "1"), "  launchd  loaded; not running (spawn scheduled); runs 3; last exit code 1"),
        (
            "\tstate = spawn scheduled\n\truns = 1\n\tlast terminating signal = Killed: 9\n",
            "  launchd  loaded; not running (spawn scheduled); runs 1; the last run was killed by Killed: 9",
        ),
        ("x", "  launchd  loaded; not running; runs unknown; last exit code unknown"),
    ],
)
def test_status_is_not_ok_while_launchd_waits_to_start_the_bot_again(mac, print_text, line):
    mac.bot_connects()
    mac.scheduler().install()
    mac.lock = None
    mac.launchd.loaded[LABEL] = print_text
    mac.lines.clear()

    assert mac.scheduler().status() == 1

    assert line in mac.lines and "  lock     not held: no bot is running" in mac.lines


def test_status_says_when_the_plist_is_not_what_install_would_write_not_paired_and_a_bot_by_hand(mac):
    mac.bot_connects()
    mac.scheduler().install()
    mac.paired = False
    mac.launchd.loaded[LABEL] = waiting(1, "1")
    mac.lock = botlock.Holder(777)
    mac.lines.clear()

    assert mac.scheduler({"PATH": "/usr/bin"}).status() == 1

    assert any("differs from what install would write now: run `agent-bridge telegram install`" in line for line in mac.lines)
    assert "  lock     held by pid 777, which is not the job's process: a bot started by hand" in mac.lines
    assert "  paired   no: run `agent-bridge telegram` in a terminal and send its code to your bot" in mac.lines


def test_the_exit_timeout_gives_the_bot_the_time_its_own_shutdown_can_take():
    # The bot waits up to DRAIN_SECONDS + 1 for the forge applies it started (remote._stop_applies); launchd's own limit is shorter.
    assert bot_schedule.EXIT_TIMEOUT_SECONDS > inbox.DRAIN_SECONDS + 1
    assert bot_schedule.EXIT_TIMEOUT_SECONDS > launchd.EXIT_TIMEOUT


# --- the command line ------------------------------------------------------------------------------------------------------


def test_the_command_line_runs_the_job_with_this_installations_launcher_and_a_failing_status_is_the_exit_code(monkeypatch):
    seen = []

    class Stub:
        def status(self):
            return 1

    monkeypatch.setattr(cli, "server_command", lambda: ["/opt/ab/agent-bridge", "serve"])
    monkeypatch.setattr(bot_schedule, "live", lambda command: seen.append(command) or Stub())

    with pytest.raises(SystemExit) as caught:
        cli.main(["telegram", "status"])

    assert seen == [["/opt/ab/agent-bridge"]] and caught.value.code == 1
    with pytest.raises(SystemExit, match="--unpair belongs to `agent-bridge telegram`, not to its job"):
        cli.main(["telegram", "install", "--unpair"])
    with pytest.raises(SystemExit):
        cli.main(["telegram", "restart"])  # argparse: not an action


def test_install_does_not_call_a_bot_up_on_its_connection_line_alone(mac):
    # `Telegram bot @…` is logged after getMe; the commands, the Tern scan and the topics come after it, and any of them can end the bot.
    def start(label: str, plist: Path) -> None:
        mac.log(
            "2026-12-11T18:50:00+01:00 Starting the bot (pid 4242)",
            "2026-12-11T18:50:01+01:00 Telegram bot @test_bot (https://t.me/test_bot)",
        )
        mac.launchd.loaded[label] = running(4242)

    def dies_while_waited_for(seconds: float) -> None:
        mac.pauses.append(seconds)
        mac.log("agent-bridge: Telegram setMyCommands failed: HTTP 502: Bad Gateway")
        mac.launchd.loaded[LABEL] = waiting(1, "1")

    mac.launchd.on_load = start
    scheduler = dataclasses.replace(mac.scheduler(), pause=dies_while_waited_for)

    assert scheduler.install() == 1

    assert "    agent-bridge: Telegram setMyCommands failed: HTTP 502: Bad Gateway" in mac.lines
    assert not any("running" in line for line in mac.lines)


def test_a_line_of_another_start_is_not_this_starts(mac):
    # A restart, or the job this one replaced, logged its own `Listening.`: only the one after this pid's own start line counts.
    def start(label: str, plist: Path) -> None:
        mac.log(
            "2026-12-11T18:49:00+01:00 Starting the bot (pid 111)",
            "2026-12-11T18:49:01+01:00 Telegram bot @old_bot (https://t.me/old_bot)",
            f"2026-12-11T18:49:02+01:00 {remote.LISTENING}",
            "2026-12-11T18:50:00+01:00 Starting the bot (pid 4242)",
        )
        mac.launchd.loaded[label] = running(4242)

    mac.launchd.on_load = start

    assert mac.scheduler().install() == 1

    assert any("has not finished starting after 20 s" in line for line in mac.lines)
    assert not any("listening as" in line for line in mac.lines)


def test_the_token_check_sees_what_the_job_will_see_the_keychain_and_not_the_installing_shells_variable(monkeypatch):
    # The plist never carries AGENT_BRIDGE_TELEGRAM_TOKEN (every account can read a plist): a bot whose token is only in the shell
    # that runs `install` would pass this check and then fail to start, every 30 s, for ever.
    shell_token = "123456:" + "A" * 35
    monkeypatch.setenv("AGENT_BRIDGE_TELEGRAM_TOKEN", shell_token)
    monkeypatch.setattr(telegram.sys, "platform", "darwin")
    keychain = {"returncode": 44, "stdout": ""}  # security: the item could not be found
    monkeypatch.setattr(
        telegram.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, keychain["returncode"], keychain["stdout"], ""),
    )
    scheduler = bot_schedule.live(["/opt/ab/agent-bridge"])

    with pytest.raises(RuntimeError, match="no Telegram bot token"):
        scheduler.check_token()

    keychain.update(returncode=0, stdout=shell_token + "\n")  # stored there: the job can read it
    scheduler.check_token()


def test_only_the_part_of_the_log_written_since_the_start_is_read(tmp_path, monkeypatch):
    # Install polls twice a second for up to 20 s: reading the whole log each time grows with the log.
    log = tmp_path / "telegram.log"
    log.write_bytes(b"old lines\n" * 1000 + b"this start\n")
    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(AssertionError("the whole log was read")))

    assert bot_schedule._since(log, 10_000) == "this start\n"
    assert bot_schedule._since(log, log.stat().st_size) == ""
    assert bot_schedule._since(log, 10**9).startswith("old lines")  # emptied since: all of it is new
    assert bot_schedule._since(tmp_path / "missing.log", 0) == ""
