"""The `tern` wrapper against a fake `tern` command that picks its window the way the real one does.

Read from `tern ls --help` and watched on 2026-12-11 (Tern on macOS): a command acts on the window of the pane it runs in
(`$TERN_PANE`, `$TERN_WINDOW_KEY`), and outside a pane on "the first window", the one with the empty key. When that window is
closed the daemon still keeps its sessions: a tab made there succeeds, is shown by no window, and is listed by no `tern inspect`
of an open window. No test talks to a real Tern.
"""

from __future__ import annotations

import json
import os

import pytest

from agent_bridge import tern


class TernCli:
    """`tern` with windows and their sessions: `windows` maps the key of each window to {session name: [block ids]}.

    A key in `open` is a window on screen; any other key (the first window, `""`, after its window was closed) is only kept.
    """

    def __init__(self, windows: dict[str, dict[str, list[int]]], open: set[str]) -> None:
        self.windows = {key: {name: list(blocks) for name, blocks in sessions.items()} for key, sessions in windows.items()}
        self.open = set(open)
        self.calls: list[list[str]] = []
        self.titles: dict[int, str] = {}
        self._next = 1000

    def install(self, monkeypatch: pytest.MonkeyPatch) -> TernCli:
        monkeypatch.setattr(tern, "EXE", "/fake/tern")
        monkeypatch.setattr(tern.proc, "run", self.run)
        return self

    def where(self, block: int) -> tuple[str, str] | None:
        for key, sessions in self.windows.items():
            for name, blocks in sessions.items():
                if block in blocks:
                    return key, name
        return None

    def verbs(self) -> list[str]:
        return [call[1] for call in self.calls]

    def run(self, args: list[str], *, check: bool = True, **_: object) -> str:
        assert args[0] == "/fake/tern", args
        self.calls.append(list(args))
        rest = args[1:]
        window = None
        if "--window" in rest:
            at = rest.index("--window")
            window = rest[at + 1]
            del rest[at : at + 2]
        if window is None:  # what the real CLI does: the pane's window, else the first window
            window = os.environ.get("TERN_WINDOW_KEY", "")
        sessions = self.windows.setdefault(window, {})
        verb = rest[0]
        if verb == "ls":
            return json.dumps({"sessions": self._sessions(window), "detached": []})
        if verb == "inspect":
            blocks = [b for name in sessions.values() for b in name]
            return json.dumps(
                {
                    "sessions": self._sessions(window),
                    "detached": [],
                    "panes": [{"pane": b, "omp_session_file": None, "working": False} for b in blocks],
                    "clients": [{"conn": 1, "window": key, "kind": "window"} for key in sorted(self.open)]
                    + [{"conn": 2, "window": window, "kind": "cli"}],
                }
            )
        if verb == "new":
            kind, name = rest[1], rest[2]
            if kind == "tab" and name not in sessions:
                return self._failed(check, f"`tern new tab …` failed (1): no session is called `{name}`")
            self._next += 3
            sessions.setdefault(name, []).append(self._next + 2)
            return json.dumps({"session": self._next, "tab": self._next + 1, "block": self._next + 2})
        if verb == "rename":
            block = int(rest[1])
            if not any(block in blocks for blocks in sessions.values()):
                return self._failed(check, f"`tern rename …` failed (1): no block is called `{block}`")
            self.titles[block] = rest[2]
            return json.dumps({"block": block})
        raise AssertionError(f"the fake does not know `tern {verb}`")

    @staticmethod
    def _failed(check: bool, why: str) -> str:
        if check:  # as proc.run: with check=False a failing command is not an error
            raise RuntimeError(why)
        return ""

    def _sessions(self, window: str) -> list[dict]:
        return [
            {
                "id": 1,
                "name": name,
                "shown": False,
                "tabs": [{"id": 2, "blocks": [{"id": block, "title": "", "cwd": "/", "program": "omp"}]} for block in blocks],
            }
            for name, blocks in self.windows[window].items()
        ]


@pytest.fixture
def outside(monkeypatch):
    """This process is in no Tern pane (launchd, Claude Desktop, another terminal app), whatever runs the tests."""
    monkeypatch.delenv("TERN_PANE", raising=False)
    monkeypatch.delenv("TERN_WINDOW_KEY", raising=False)


def test_a_tab_started_outside_a_pane_goes_to_the_open_window_that_holds_the_session(monkeypatch, outside):
    # The user's windows are 2 and 3 (the first one was closed); the agents live in 3.
    cli = TernCli({"2": {"Default": [5]}, "3": {"Default": [6], "agents": [7]}}, open={"2", "3"}).install(monkeypatch)

    block = tern.spawn_tab("agents", "/work", ["omp"], "agent: fix login")

    assert cli.where(block) == ("3", "agents")  # not in the closed first window, where nothing shows it
    assert cli.windows.get("", {}) == {} and cli.titles[block] == "agent: fix login"  # renamed where it was made
    assert block in tern.scan()  # and the bridge can see the agent it started
    assert tern.scan()[block]["window"] == "3"


def test_a_session_that_exists_nowhere_is_made_in_the_first_open_window(monkeypatch, outside):
    cli = TernCli({"2": {"Default": [5]}, "3": {"Default": [6]}}, open={"2", "3"}).install(monkeypatch)

    block = tern.spawn_tab("agents", "/work", ["omp"], "t")

    assert cli.where(block) == ("2", "agents") and cli.windows.get("", {}) == {}


def test_with_no_window_open_nothing_is_started_that_no_window_would_show(monkeypatch, outside):
    cli = TernCli({}, open=set()).install(monkeypatch)

    with pytest.raises(RuntimeError, match="no window open"):
        tern.spawn_tab("agents", "/work", ["omp"], "t")

    assert "new" not in cli.verbs() and not any(cli.windows.values())  # no session was made anywhere


def test_a_session_kept_by_the_closed_first_window_is_not_where_a_tab_goes(monkeypatch, outside):
    cli = TernCli({"": {"agents": [4]}, "2": {"Default": [5]}}, open={"2"}).install(monkeypatch)

    block = tern.spawn_tab("agents", "/work", ["omp"], "t")

    assert cli.where(block) == ("2", "agents")


def test_in_a_pane_the_cli_is_left_to_pick_the_window_as_before(monkeypatch):
    monkeypatch.setenv("TERN_PANE", "833223655441")
    monkeypatch.setenv("TERN_WINDOW_KEY", "3")
    cli = TernCli({"2": {"Default": [5]}, "3": {"agents": [7]}}, open={"2", "3"}).install(monkeypatch)

    block = tern.spawn_tab("agents", "/work", ["omp"], "t")

    assert cli.where(block) == ("3", "agents")
    assert not any("--window" in call for call in cli.calls) and cli.verbs() == ["ls", "new", "rename"]


def test_a_single_open_window_is_read_by_its_key_outside_a_pane(monkeypatch, outside):
    # Context-less, the CLI shows the first window: closed here, so it would show no agent at all.
    cli = TernCli({"": {}, "2": {"agents": [7, 8]}}, open={"2"}).install(monkeypatch)

    blocks = tern.scan()

    assert sorted(blocks) == [7, 8] and {b["window"] for b in blocks.values()} == {"2"}
    assert cli.verbs() == ["inspect", "inspect"]


def test_a_single_window_is_read_once_in_a_pane_and_when_it_is_the_first_window(monkeypatch):
    monkeypatch.setenv("TERN_WINDOW_KEY", "2")
    in_pane = TernCli({"2": {"agents": [7]}}, open={"2"}).install(monkeypatch)
    assert sorted(tern.scan()) == [7] and in_pane.verbs() == ["inspect"]

    monkeypatch.delenv("TERN_WINDOW_KEY")
    monkeypatch.delenv("TERN_PANE", raising=False)
    first = TernCli({"": {"agents": [9]}}, open={""}).install(monkeypatch)
    assert sorted(tern.scan()) == [9] and first.verbs() == ["inspect"]  # the CLI's default window is this one


def test_several_windows_are_each_read_by_key_and_none_open_reads_what_the_cli_shows(monkeypatch, outside):
    cli = TernCli({"2": {"agents": [7]}, "3": {"agents": [8]}}, open={"2", "3"}).install(monkeypatch)
    assert sorted(tern.scan()) == [7, 8] and cli.verbs() == ["inspect", "inspect", "inspect"]

    none = TernCli({"": {"agents": [9]}}, open=set()).install(monkeypatch)
    assert sorted(tern.scan()) == [9] and none.verbs() == ["inspect"]


# --- Tern is not open --------------------------------------------------------------------------------------------------------


class ClosedTern(TernCli):
    """Tern is not running: its command line tool fails as any command does when its program cannot be reached."""

    def run(self, args: list[str], *, check: bool = True, **_: object) -> str:
        raise RuntimeError("`/fake/tern inspect --json …` failed (1): Tern is not running")


def test_a_tern_that_cannot_be_reached_is_said_in_one_line_and_what_the_tool_said_is_kept(monkeypatch, outside):
    ClosedTern({}, open=set()).install(monkeypatch)

    with pytest.raises(tern.TernClosed, match=r"^Tern is not open: open it, with a window, and try again$") as scanned:
        tern.scan()
    assert "Tern is not running" in scanned.value.reason  # for a log, not for the person who asked
    with pytest.raises(tern.TernClosed, match="^Tern is not open"):
        tern.spawn_tab("agents", "/work", ["omp"], "t")


def test_no_window_open_is_tern_not_being_usable_too(monkeypatch, outside):
    TernCli({}, open=set()).install(monkeypatch)

    with pytest.raises(tern.TernClosed, match="no window open"):
        tern.spawn_tab("agents", "/work", ["omp"], "t")
