"""forge's inbox on the phone: what forge leaves for the user to read or decide, and how a tap answers it.

forge writes each item as `<id>.json` (id: 16 lowercase hex digits) in the `inbox/` directory of its state directory: a
proposal (a checklist item, an eval case, a model role) with actions to approve or reject, or a report or an alert with none.
The Telegram bot (remote.py) posts each item once, in the forge topic. A tap writes `<id>.answer` (`approve` or `reject`) and
runs `forge inbox apply <id>`, which does what was approved, or records the rejection, and writes `<id>.result`
({"ok", "message", "at"}); it exits 0 when it worked, 1 when the effect failed and 2 for a bad call.

All of it is read from files that another program wrote: names must match exactly, links are refused, sizes are bounded and
every field is checked before it is shown.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from . import store

ID = re.compile(r"[0-9a-f]{16}")
_ITEM = re.compile(r"([0-9a-f]{16})\.json")
VERSION = 1
KINDS = ("checklist-item", "eval-case", "model-role", "report", "alert")
ACTIONS = ("approve", "reject")
TITLE_MAX = 120  # characters: forge's contract
BODY_MAX = 3500  # characters: forge's contract
MAX_FILE = (
    64 * 1024
)  # bytes read of any file: an item at its limits, every character escaped as JSON may (12 bytes), is under 44 000
APPLY_SECONDS = 600  # forge's contract: what `forge inbox apply` may take
DRAIN_SECONDS = 5  # how long the output of a stopped `forge inbox apply` is still collected: unmeasured
CANCEL_POLL_SECONDS = 0.25  # how often a running forge is checked for a request to stop it (unmeasured)
PGREP_SECONDS = 5  # how long pgrep may take to read the process table: it takes milliseconds, so this is a hang (unmeasured)


class ItemError(ValueError):
    """A file in the inbox that cannot be shown or trusted. The message is a phrase that follows "this item"."""


@dataclass(frozen=True)
class Item:
    id: str
    kind: str
    title: str
    body: str
    actions: tuple[str, ...]  # in the order approve, reject; empty for a report or an alert
    digest: str  # of what the user is shown (kind, title, body, actions): an answer applies to that, so it must not change


@dataclass(frozen=True)
class Result:
    ok: bool
    message: str


def directory(env: Mapping[str, str], home: Path) -> Path:
    """forge's inbox, in its state directory as forge resolves it: `$XDG_STATE_HOME/forge`, else `~/.local/state/forge`."""
    return Path(env.get("XDG_STATE_HOME") or home / ".local/state") / "forge" / "inbox"


def list_items(path: Path) -> list[str]:
    """The ids of the items in the inbox, oldest first. FileNotFoundError when there is no inbox (yet).

    Only regular files named `<16 hex digits>.json` count: a link, a directory or anything else is not an item.
    """
    found = []
    with os.scandir(path) as entries:
        for entry in entries:
            if (match := _ITEM.fullmatch(entry.name)) is None:
                continue
            try:
                if entry.is_file(follow_symlinks=False):
                    found.append((entry.stat(follow_symlinks=False).st_mtime_ns, match[1]))
            except OSError:  # forge pruned it in the meantime
                continue
    return [rid for _, rid in sorted(found)]


def read_item(path: Path, rid: str) -> Item:
    """The item `rid`, every field checked. FileNotFoundError when it is gone, ItemError when it is not what forge writes."""
    raw = _read(path / f"{rid}.json")
    if raw is None:
        raise FileNotFoundError(rid)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):  # RecursionError (a RuntimeError): nested deeper than the parser follows
        raise ItemError("is not JSON") from None
    if not isinstance(data, dict):
        raise ItemError("is not a JSON object")
    version = data.get("version")
    if isinstance(version, bool) or version != VERSION:
        raise ItemError(f"has a version this agent-bridge does not read (it reads {VERSION}): update it")
    if data.get("id") != rid:
        raise ItemError("holds another id than its file name")
    kind, title, body, actions = data.get("kind"), data.get("title"), data.get("body"), data.get("actions")
    if kind not in KINDS:
        raise ItemError("has a kind this agent-bridge does not know")
    if not isinstance(title, str) or not title.strip() or len(title) > TITLE_MAX or "\n" in title or "\r" in title:
        raise ItemError(f"has no usable title (one line of 1 to {TITLE_MAX} characters)")
    if not isinstance(body, str) or len(body) > BODY_MAX:
        raise ItemError(f"has no usable body (text of at most {BODY_MAX} characters)")
    if not isinstance(actions, list) or not all(a in ACTIONS for a in actions) or len(set(actions)) != len(actions):
        raise ItemError("has actions it cannot offer (approve and reject only)")
    if not isinstance(data.get("source"), str):
        raise ItemError("does not say what wrote it")
    offered = tuple(a for a in ACTIONS if a in actions)
    shown = json.dumps([kind, title, body, offered], ensure_ascii=False, separators=(",", ":"))
    return Item(rid, kind, title, body, offered, hashlib.sha256(shown.encode()).hexdigest()[:16])


def read_answer(path: Path, rid: str) -> str | None:
    """`approve` or `reject` when `<rid>.answer` is there, None when it is not."""
    raw = _read(path / f"{rid}.answer")
    if raw is None:
        return None
    answer = raw.decode("utf-8", "replace").strip()
    if answer not in ACTIONS:
        raise ItemError("has an answer file that says neither approve nor reject")
    return answer


def read_result(path: Path, rid: str) -> Result | None:
    """What `forge inbox apply` recorded in `<rid>.result`, None when it has not."""
    raw = _read(path / f"{rid}.result")
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool) or not isinstance(data.get("message"), str):
        raise ItemError("has a result file that is not what forge writes")
    return Result(data["ok"], data["message"])


def write_answer(path: Path, rid: str, decision: str) -> None:
    """Record the user's decision, atomically, for `forge inbox apply` to read."""
    if decision not in ACTIONS:
        raise ValueError(f"{decision!r} is not an answer")
    store.write_text(path / f"{rid}.answer", decision)


def find_forge() -> str | None:
    """The forge command: `AGENT_BRIDGE_FORGE`, else the one on PATH, else forge's usual install (`uv tool`: ~/.local/bin),
    for a bot started with a short PATH."""
    candidates = [os.environ.get("AGENT_BRIDGE_FORGE"), shutil.which("forge"), Path.home() / ".local/bin/forge"]
    return next((str(c) for c in candidates if c and os.access(c, os.X_OK)), None)


def running(rid: str) -> bool | None:
    """Whether a `forge inbox apply <rid>` is running on this machine, whoever started it. None: that cannot be told.

    A bot that is killed outright leaves the forge it started running (its own session), and nothing else knows it is there:
    it is found by its command line, which a pid kept in the state could not do after the pid went to another process.
    """
    if not ID.fullmatch(rid):  # the id becomes part of a pattern: only an item id goes in
        raise ValueError(f"{rid!r} is not an item id")
    try:
        found = subprocess.run(["pgrep", "-f", f"inbox apply {rid}"], capture_output=True, check=False, timeout=PGREP_SECONDS)
    except (OSError, subprocess.TimeoutExpired):  # no pgrep, or it hangs
        return None
    return {0: True, 1: False}.get(found.returncode)  # 2 and 3 (a bad call, an internal error) say nothing


def apply(
    rid: str,
    *,
    forge: str | None = None,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = APPLY_SECONDS,
    cancel: threading.Event | None = None,
) -> tuple[int, str]:
    """Run `forge inbox apply <rid>` in `cwd` (default: the home directory); (its exit code, the last line it wrote to stderr).

    RuntimeError when it cannot run, takes longer than `timeout`, or `cancel` is set (the bot is stopping). It is stopped with
    everything it started then, and when the bot is interrupted meanwhile: an answer that was not applied is applied by the
    next tap (forge's apply is idempotent).
    """
    forge = forge or find_forge()
    if forge is None:
        raise RuntimeError("forge was not found on PATH: install it (github.com/merlinh0/forge) or set AGENT_BRIDGE_FORGE")
    try:
        p = subprocess.Popen(
            [forge, "inbox", "apply", rid],
            cwd=cwd or Path.home(),
            env=None if env is None else dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,  # its own process group, so that a timeout can stop whatever it started too
        )
    except OSError as e:
        raise RuntimeError(f"could not run forge: {e.strerror or e}") from e
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                _, err = p.communicate(timeout=max(min(CANCEL_POLL_SECONDS, deadline - time.monotonic()), 0.001))
                break
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    raise RuntimeError("forge inbox apply was stopped because the bot is stopping") from None
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"forge inbox apply took more than {timeout:g} s and was stopped") from None
    except BaseException:  # too long, asked to stop, or the bot itself was interrupted: forge is not left running
        _stop(p)
        raise
    return p.returncode, _last_line(err.decode("utf-8", "replace"))


def _stop(p: subprocess.Popen) -> None:
    """Kill forge's whole process group, and collect what it had written."""
    with contextlib.suppress(OSError):
        os.killpg(p.pid, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        p.communicate(timeout=DRAIN_SECONDS)  # a child that left the group could hold the pipes open for ever


def _last_line(text: str) -> str:
    return next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "")


def _read(path: Path) -> bytes | None:
    """The file's content, None when it is not there. A link, anything but a regular file and a file over MAX_FILE are refused."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ItemError("is a link, which is refused" if e.errno == errno.ELOOP else f"cannot be opened ({e.strerror})") from e
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ItemError("is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(MAX_FILE + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_FILE:
        raise ItemError(f"is larger than {MAX_FILE // 1024} KiB")
    return data
