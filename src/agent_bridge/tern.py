"""Thin wrapper over the `tern` command line (https://docs.stencil.so/tern).

Everything the bridge does to a terminal goes through here. Text is always passed as one argv
element, after `--` where Tern accepts it, so nothing a caller supplies is parsed as an option
or by a shell.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import proc

EXE = proc.find_executable("tern", os.environ.get("AGENT_BRIDGE_TERN"), "/Applications/Tern.app/Contents/MacOS/tern")

CLOSED = "Tern is not open: open it, with a window, and try again"


class TernClosed(RuntimeError):
    """Tern cannot be used right now: it is not running, or no window is open to show a tab in. The message is for whoever asked;
    `reason` is what Tern's command line tool said, for a log."""

    def __init__(self, message: str = CLOSED, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


def tern(*args: str, window: str | None = None, check: bool = True) -> str:
    if not EXE:
        raise RuntimeError("tern CLI not found; install Tern or set AGENT_BRIDGE_TERN")
    argv = list(args)
    if window is not None:
        argv[1:1] = ["--window", window]  # goes right after the subcommand
    return proc.run([EXE, *argv], check=check)


def _inspect(window: str | None) -> dict:
    return json.loads(tern("inspect", "--json", window=window))


def _first_view() -> dict:
    """What `tern inspect` shows to a process that names no window. Raises TernClosed when Tern cannot be reached at all."""
    try:
        return _inspect(None)
    except RuntimeError as e:
        raise TernClosed(reason=str(e)) from e


def in_pane() -> bool:
    """Whether this process runs in a Tern pane. The CLI takes its window from the pane (`$TERN_PANE`, `$TERN_WINDOW_KEY`); outside
    one (launchd, Claude Desktop, another terminal app) it takes the first window, the one with the empty key, and that window is
    not always open: when the user closed it, Tern's daemon keeps its sessions, a tab made there succeeds and no window shows it."""
    return bool(os.environ.get("TERN_PANE")) or "TERN_WINDOW_KEY" in os.environ


def _open_windows(view: dict) -> list[str]:
    """The keys of the windows on screen, oldest first (the first window's key is empty)."""
    keys = {c.get("window", "") for c in view.get("clients", []) if c.get("kind") == "window"}
    return sorted(keys, key=lambda key: (len(key), key))


def scan() -> dict[int, dict]:
    """Every block of every Tern window, by id.

    Each block is Tern's own record plus `session`, `window`, and for panes running omp what omp
    reports to Tern: `omp_session_file` (None once omp has exited) and `working`.

    Raises if a window cannot be read: a partial view would make a running agent look closed.
    """
    first = _first_view()
    windows = _open_windows(first)
    # What `first` shows is the window of the pane this runs in, or else the first window: it stands for the only open window
    # only when it is that one. Otherwise each window is read by its key (block ids are only valid in their own window).
    if len(windows) == 1 and (in_pane() or windows == [""]):
        views = {windows[0]: first}
    elif windows:
        views = {window: _inspect(window) for window in windows}
    else:
        views = {None: first}
    blocks: dict[int, dict] = {}
    for window, view in views.items():
        panes = {p["pane"]: p for p in view.get("panes", [])}
        for session in view.get("sessions", []):
            for tab in session.get("tabs", []):
                for block in tab.get("blocks", []):
                    pane = panes.get(block["id"], {})
                    blocks[block["id"]] = {
                        **block,
                        "session": session["name"],
                        "window": window,
                        "omp_session_file": pane.get("omp_session_file"),
                        "working": pane.get("working"),
                    }
    return blocks


def _sessions(window: str | None) -> list[str]:
    return [s["name"] for s in json.loads(tern("ls", "--json", window=window)).get("sessions", [])]


def _where(session: str) -> tuple[str | None, bool]:
    """The window a tab of `session` is made in, and whether the session already exists there.

    In a pane the CLI picks the pane's window by itself (None). Outside one the bridge names the window: the open one that holds
    the session, else the first open one. With none open there is nowhere to show the tab, and none is made.
    """
    if in_pane():
        return None, session in _sessions(None)
    windows = _open_windows(_first_view())
    if not windows:
        raise TernClosed("Tern has no window open, so a new tab would be shown nowhere: open a Tern window and try again")
    for window in windows:
        if session in _sessions(window):
            return window, True
    return windows[0], False


def spawn_tab(session: str, cwd: Path | str, argv: list[str], title: str) -> int:
    """Run `argv` in a new tab of `session` (created if needed) and return the block id."""
    window, exists = _where(session)
    launch = ["--json", "--keep-open", "--cwd", str(cwd), "--", *argv]
    out = tern("new", "tab" if exists else "session", session, *launch, window=window)
    block = int(json.loads(out)["block"])
    tern("rename", str(block), title, check=False, window=window)  # a block id is only valid in its own window
    return block


def _foreground(block: int, window: str | None) -> dict:
    """What Tern knows of the program in the foreground of a block; empty if it cannot be read."""
    try:
        info = json.loads(tern("process", str(block), "--json", window=window))
    except (RuntimeError, json.JSONDecodeError):
        return {}
    foreground = info.get("foreground") if isinstance(info, dict) else None
    return foreground if isinstance(foreground, dict) else {}


def foreground(block: int, window: str | None) -> list[str]:
    """Command line of the program in the foreground of a block, its name first (`omp`, `claude`, `zsh`…).

    Empty if it cannot be read.
    """
    argv = [str(arg) for arg in _foreground(block, window).get("argv") or []]
    return [Path(argv[0]).name, *argv[1:]] if argv else []


def foreground_pid(block: int, window: str | None) -> int | None:
    """Process id of the program in the foreground of a block; None if it cannot be read."""
    pid = _foreground(block, window).get("pid")
    return pid if type(pid) is int else None


def submit(block: int, window: str | None, text: str) -> None:
    """Paste `text` into a block and press Enter."""
    tern("send", str(block), "paste", "--", text, window=window)
    time.sleep(0.4)  # let the program take the paste before the Enter
    tern("send", str(block), "keys", "Enter", window=window)


def press(block: int, window: str | None, keys: list[str]) -> None:
    # `tern send … keys` has no `--` separator, so refuse anything it could read as an option.
    bad = [k for k in keys if not k or k.startswith("-") or any(c.isspace() for c in k)]
    if bad or not keys:
        raise ValueError(f"invalid keys {bad or keys}: use names such as Enter, Escape, Down, ctrl+c")
    tern("send", str(block), "keys", *keys, window=window)


def capture(block: int, window: str | None) -> str:
    return tern("capture", str(block), "--surfaces", window=window)


def close(block: int, window: str | None) -> bool:
    """Close a block. False when Tern refused or the block is already gone."""
    try:
        tern("close", str(block), window=window)
    except RuntimeError:
        return False
    return True
