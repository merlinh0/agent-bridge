"""The parts both launchd jobs (the brief and the bot) share, read from what the real `launchctl` printed.

The four samples are trimmed copies of `launchctl print gui/<uid>/<label>` captured on macOS 27.0.1 on 2026-12-11: a keep-alive job
that runs, a calendar job that exited 0, a keep-alive job between two starts after exiting 7, and one that was killed by a signal
(which prints no exit code). Names and paths are changed. The nested `state = active` lines are real: coalitions and event
triggers have a state of their own, and the job's is the one at the top.
"""

from __future__ import annotations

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
