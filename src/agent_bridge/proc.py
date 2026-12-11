"""Subprocess helpers shared by the git, Tern, omp, gh and launchctl wrappers."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

TIMED_OUT = 124  # the exit code `timeout(1)` uses; what `spawn` reports for a command that ran too long


def find_executable(name: str, *candidates: str | Path | None) -> str | None:
    """First executable among `candidates`, else `name` on PATH.

    GUI apps such as Claude Desktop start MCP servers with a minimal PATH, so well-known install
    locations are checked before giving up.
    """
    for candidate in candidates:
        if candidate and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which(name)


def run(
    args: list[str], *, cwd: Path | str | None = None, check: bool = True, timeout: float = 60, env: dict[str, str] | None = None
) -> str:
    """Run a command without a shell and return its stdout.

    Raises RuntimeError (never a raw subprocess exception) so tool callers get one readable line.
    """
    label = " ".join(args[:3])
    try:
        p = subprocess.run(
            args, check=False, cwd=cwd, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"`{label} …` timed out after {timeout:.0f}s") from e
    except OSError as e:
        raise RuntimeError(f"could not run `{label} …`: {e}") from e
    if check and p.returncode != 0:
        raise RuntimeError(f"`{label} …` failed ({p.returncode}): {(p.stderr or p.stdout).strip()}")
    return p.stdout


@dataclass(frozen=True)
class Done:
    code: int
    out: str
    err: str


Spawn = Callable[..., Done]  # (argv, *, env, timeout, cwd) -> Done: gh, omp and launchctl, faked by the tests


def spawn(
    argv: Sequence[str], *, env: Mapping[str, str] | None = None, timeout: float = 60, cwd: Path | str | None = None
) -> Done:
    """Run a command to its end without a shell, with nothing on stdin. A command that cannot start or runs too long is a Done."""
    try:
        p = subprocess.run(
            list(argv), env=None if env is None else dict(env), cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return Done(TIMED_OUT, "", f"timed out after {timeout:.0f} s")
    except OSError as e:
        return Done(127, "", f"could not run {argv[0]}: {e.strerror or e}")
    return Done(p.returncode, p.stdout, p.stderr)


def git(cwd: Path | str, *args: str, check: bool = True, timeout: float = 60) -> str:
    # fsmonitor is a configurable command: never let a checkout an agent can write to run one here.
    return run(["git", "-C", str(cwd), "-c", "core.fsmonitor=false", *args], check=check, timeout=timeout)


def commit(cwd: Path | str, rev: str) -> str:
    """Full id of the commit `rev` names, or RuntimeError."""
    return git(cwd, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}").strip()
