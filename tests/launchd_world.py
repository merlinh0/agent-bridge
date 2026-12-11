"""A fake launchd for the tests of the jobs agent-bridge installs (the brief's and the bot's): the real one is never touched."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agent_bridge import proc

IDLE = "\truns = 0\n\tlast exit code = (never exited)\n"


def running(pid: int, runs: int = 1, last_exit: str = "(never exited)") -> str:
    """What `launchctl print` says of a job whose process runs (the top-level lines of the real output)."""
    return f"\tstate = running\n\truns = {runs}\n\tpid = {pid}\n\tlast exit code = {last_exit}\n"


def waiting(runs: int, last_exit: str) -> str:
    """... of a keep-alive job between two starts, after its process exited."""
    return f"\tstate = spawn scheduled\n\truns = {runs}\n\tlast exit code = {last_exit}\n"


class FakeLaunchd:
    """launchctl as macOS answers it, for the verbs the jobs use: a service is loaded or it is not.

    `loaded` maps a label to what `launchctl print` says of it. `bootout` returns at once, as the real one does, while the job's
    process is still ending: the service goes on answering `print` for `lingering` more calls, and `bootstrap` of its label fails
    (`Bootstrap failed: 5: Input/output error`) until it is gone. `on_load(label, plist)` is the process starting after a
    `bootstrap`: a test makes the job do what it does.
    """

    def __init__(self, uid: int = 501) -> None:
        self.uid = uid
        self.loaded: dict[str, str] = {}
        self.lingering = 0
        self.stopping: dict[str, list] = {}  # label → [what print says, calls it still answers for]
        self.on_load: Callable[[str, Path], None] | None = None
        self.calls: list[list[str]] = []

    def __call__(
        self, argv: Sequence[str], *, env: Mapping[str, str] | None = None, timeout: float = 60, cwd: object = None
    ) -> proc.Done:
        assert argv[0] == "launchctl", argv
        self.calls.append(list(argv))
        verb, *rest = argv[1:]
        if verb == "print":
            label = rest[0].split("/", 2)[2]
            if label in self.loaded:
                return proc.Done(0, self.loaded[label], "")
            if label in self.stopping:
                text, remaining = self.stopping[label]
                if remaining > 0:
                    self.stopping[label][1] -= 1
                    return proc.Done(0, text, "")
                del self.stopping[label]
            return proc.Done(113, "", "Could not find service")
        if verb == "bootstrap":
            assert rest[0] == f"gui/{self.uid}" and Path(rest[1]).is_file()  # the plist is written before it is loaded
            label = Path(rest[1]).name.removesuffix(".plist")
            if label in self.loaded or self.stopping.get(label, [None, 0])[1] > 0:
                return proc.Done(5, "", "Bootstrap failed: 5: Input/output error")
            self.loaded[label] = IDLE
            if self.on_load is not None:
                self.on_load(label, Path(rest[1]))
            return proc.Done(0, "", "")
        assert verb == "bootout" and rest[0].startswith(f"gui/{self.uid}/"), argv
        label = rest[0].split("/", 2)[2]
        text = self.loaded.pop(label, None)
        if text is None:
            return proc.Done(3, "", "No such process")
        if self.lingering:
            self.stopping[label] = [text, self.lingering]
        return proc.Done(0, "", "")

    def verbs(self) -> list[str]:
        return [f"{c[1]} {c[-1].rsplit('/', 1)[-1]}" for c in self.calls if c[1] != "print"]
