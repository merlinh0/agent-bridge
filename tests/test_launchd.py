"""The parts both launchd jobs (the brief and the bot) share, read from what the real `launchctl` printed.

The four samples are trimmed copies of `launchctl print gui/<uid>/<label>` captured on macOS 27.0.1 on 2026-12-11: a keep-alive job
that runs, a calendar job that exited 0, a keep-alive job between two starts after exiting 7, and one that was killed by a signal
(which prints no exit code). Names and paths are changed. The nested `state = active` lines are real: coalitions and event
triggers have a state of their own, and the job's is the one at the top.
"""

from __future__ import annotations

import io

import pytest
from launchd_world import FakeLaunchd, running

from agent_bridge import launchd

RUNNING = """gui/502/dev.example.serve = {
\tactive count = 1
\tpath = /Users/me/Library/LaunchAgents/dev.example.serve.plist
\ttype = LaunchAgent
\tstate = running
\tprogram = /Users/me/.local/bin/serve
\targuments = {
\t\t/Users/me/.local/bin/serve
\t\t-state
\t}
\tdomain = gui/502 [100020]
\tminimum runtime = 10
\texit timeout = 5
\truns = 1
\tpid = 1148
\timmediate reason = speculative
\tlast exit code = (never exited)
\tresource coalition = {
\t\tID = 1132
\t\ttype = resource
\t\tstate = active
\t\tactive count = 1
\t}
}
"""

EXITED = """gui/502/com.example.brief = {
\tactive count = 0
\ttype = LaunchAgent
\tstate = not running
\tprogram = /Users/me/.local/bin/agent-bridge
\tdomain = gui/502 [100020]
\texit timeout = 5
\truns = 1
\tlast exit code = 0
\tevent triggers = {
\t\tcom.example.brief.268435475 => {
\t\t\tkeepalive = 0
\t\t\tstream = com.apple.launchd.calendarinterval
\t\t\tdescriptor = {
\t\t\t\t"Minute" => 30
\t\t\t}
\t\t}
\t}
}
"""

RESPAWNING = """gui/502/com.example.probe = {
\tactive count = 0
\ttype = LaunchAgent
\tstate = spawn scheduled
\tprogram = /usr/bin/caffeinate
\tdomain = gui/502 [100020]
\tminimum runtime = 30
\texit timeout = 5
\truns = 5
\tlast exit code = 7
\tsemaphores = {
\t\tsuccessful exit => 0
\t}
\tresource coalition = {
\t\tstate = active
\t}
}
"""

KILLED = """gui/502/com.example.probe = {
\tactive count = 0
\ttype = LaunchAgent
\tstate = spawn scheduled
\tprogram = /usr/bin/caffeinate
\tdomain = gui/502 [100020]
\tminimum runtime = 30
\texit timeout = 5
\truns = 1
\tlast terminating signal = Killed: 9
\tsemaphores = {
\t\tsuccessful exit => 0
\t}
}
"""


def test_what_launchctl_prints_of_a_job_is_read_from_its_top_level():
    assert launchd.parse_service(RUNNING) == launchd.Service("running", 1148, 1, "(never exited)", None)
    assert launchd.parse_service(EXITED) == launchd.Service("not running", None, 1, "0", None)
    assert launchd.parse_service(RESPAWNING) == launchd.Service("spawn scheduled", None, 5, "7", None)
    assert launchd.parse_service(KILLED) == launchd.Service("spawn scheduled", None, 1, None, "Killed: 9")


def test_text_that_is_not_a_service_says_nothing_and_a_nested_line_is_never_the_jobs():
    nothing = launchd.Service(None, None, None, None, None)
    assert launchd.parse_service("") == nothing
    assert launchd.parse_service("x") == nothing  # the brief's tests load a job with this text
    assert launchd.parse_service("\t\tstate = active\n\t\tpid = 7\n\t\truns = 9\n") == nothing
    assert launchd.parse_service("\truns = many\n\tpid = none\n\tlast exit code = soon\n") == nothing


# --- unloading a job whose process takes time to end -------------------------------------------------------------------------

LABEL = launchd.label("probe")


def make_job(tmp_path, fake: FakeLaunchd, pauses: list[float], stop_seconds: float = 10) -> launchd.Job:
    job = launchd.Job(
        LABEL, tmp_path / "LaunchAgents", tmp_path, {}, fake, launchd.Machine("darwin", 501), lambda line: None,
        pauses.append, stop_seconds,
    )  # fmt: skip
    job.plist_path.parent.mkdir(parents=True)
    job.plist_path.write_text("plist")
    return job


def test_boot_out_returns_before_the_job_is_gone_and_unload_waits_for_it_so_that_the_next_load_works(tmp_path):
    # Measured on macOS 27.0.1: `launchctl bootout` returned at once while the job's process ended (a SIGTERM handler that took 8 s),
    # and the service answered `print` until it had. A `bootstrap` at that moment fails with `Bootstrap failed: 5`.
    fake = FakeLaunchd()
    fake.lingering = 3
    fake.loaded[LABEL] = running(100)
    pauses: list[float] = []
    job = make_job(tmp_path, fake, pauses)

    job.unload()
    job.load()  # would fail while the old job is still there

    assert pauses == [launchd.STOP_POLL_SECONDS] * 3
    assert fake.verbs() == [f"bootout {LABEL}", f"bootstrap {LABEL}.plist"]


def test_a_job_that_does_not_go_is_an_error_that_says_how_long_it_was_given(tmp_path):
    fake = FakeLaunchd()
    fake.lingering = 10_000
    fake.loaded[LABEL] = running(100)
    pauses: list[float] = []

    with pytest.raises(launchd.LaunchdError, match=rf"{LABEL} is still stopping 2 s after launchctl bootout"):
        make_job(tmp_path, fake, pauses, stop_seconds=2).unload()

    assert len(pauses) == 4  # 2 s in half-second steps


def test_unloading_a_job_that_is_not_loaded_asks_nothing_more(tmp_path):
    fake = FakeLaunchd()
    pauses: list[float] = []

    make_job(tmp_path, fake, pauses).unload()

    assert fake.verbs() == [] and pauses == []


# --- keeping a launchd log from growing for ever -----------------------------------------------------------------------------


def test_a_log_over_the_cap_is_copied_aside_and_emptied_in_place_so_that_the_writer_goes_on(tmp_path, monkeypatch):
    # launchd holds the log open (append) and the process writes to that very file: renaming it would send every later line to the
    # renamed copy. Emptied in place, the next line starts at the start of the file (measured on macOS 27.0.1: no hole).
    log = tmp_path / "telegram.log"
    out = log.open("a", encoding="utf-8", buffering=1)
    monkeypatch.setattr("sys.stdout", out)
    out.write("x" * 300 + "\n")

    assert launchd.rotate_log(log, max_bytes=100) is True

    assert (tmp_path / "telegram.log.1").read_text() == "x" * 300 + "\n" and log.read_text() == ""
    out.write("after\n")
    assert log.read_bytes() == b"after\n"  # no hole of NULs where the old lines were
    out.write("y" * 300 + "\n")
    assert launchd.rotate_log(log, max_bytes=100) is True
    assert (tmp_path / "telegram.log.1").read_text() == "after\n" + "y" * 300 + "\n"  # one copy is kept: the last
    out.close()


def test_nothing_is_rotated_that_this_process_is_not_writing_or_that_is_small(tmp_path, monkeypatch):
    log = tmp_path / "brief.log"
    log.write_text("z" * 500)

    monkeypatch.setattr("sys.stdout", io.StringIO())  # no file descriptor: pytest, a pipe, a terminal that is not the log
    assert launchd.rotate_log(log, max_bytes=100) is False
    elsewhere = (tmp_path / "elsewhere").open("a")
    monkeypatch.setattr("sys.stdout", elsewhere)  # a terminal or another file: the log is not this process's to empty
    assert launchd.rotate_log(log, max_bytes=100) is False
    elsewhere.close()
    mine = log.open("a")
    monkeypatch.setattr("sys.stdout", mine)
    assert launchd.rotate_log(log, max_bytes=1000) is False  # under the cap
    mine.close()

    assert log.read_text() == "z" * 500 and not (tmp_path / "brief.log.1").exists()
