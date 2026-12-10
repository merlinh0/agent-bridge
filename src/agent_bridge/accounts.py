"""Which GitHub account an agent pushes and opens pull requests as.

gh signs in several accounts but uses one at a time, the active one, for every repository. An agent
started in a repository whose work belongs to another account would push and open its pull request
under the wrong name. So each agent runs with the token of its repository's account in GH_TOKEN, which
gh and git (through gh's credential helper, forced for the agent's process) both use.

The account is, in order:
1. config.json `github_accounts`: "owner/repo" or "owner" → login ("" keeps the active account);
2. the login in the repository's commit email, when it is GitHub's noreply address
   (`<id>+<login>@users.noreply.github.com`), so pushes go out as the commits' author;
3. none: the agent uses gh's active account, as before.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from . import proc, store

NOREPLY = re.compile(r"^\d+\+([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)@users\.noreply\.github\.com$")
_GITHUB_REMOTE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")

# Runs in the agent's tab, so the token never appears in a command line: fetch it, export it, make git
# ask gh for credentials whatever helper the user configured, then become the agent.
_WRAPPER = (
    'GH_TOKEN="$("$1" auth token -u "$2")" || exit 1; '
    "export GH_TOKEN GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=credential.https://github.com.helper GIT_CONFIG_VALUE_0= "
    'GIT_CONFIG_KEY_1=credential.https://github.com.helper GIT_CONFIG_VALUE_1="!$1 auth git-credential"; '
    'shift 2; exec "$@"'
)


def account_for(repo: Path | str) -> str | None:
    """The login the repository's agents push as, or None for gh's active account."""
    configured = store.read_config().get("github_accounts") or {}
    if not isinstance(configured, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in configured.items()):
        raise RuntimeError('config.json github_accounts must map "owner/repo" or "owner" to a GitHub login')
    by_name = {key.lower(): login for key, login in configured.items()}  # GitHub names are case-insensitive
    if slug := _origin(repo):
        for key in (slug, slug.split("/")[0]):
            if key in by_name:
                return _checked(by_name[key]) or None
    email = proc.git(repo, "config", "user.email", check=False).strip()
    match = NOREPLY.match(email)
    return match.group(1) if match else None


def token(gh: str, account: str) -> str:
    """The account's token from gh's keyring; raises with the fix when gh has no login for it."""
    try:
        return proc.run([gh, "auth", "token", "-u", account], timeout=20).strip()
    except RuntimeError as e:
        raise RuntimeError(f"gh has no login for {account} ({e}); run `gh auth login` and pick that account") from e


def run_as(gh: str, account: str, argv: list[str]) -> list[str]:
    """`argv` run with the account's credentials (see _WRAPPER)."""
    return ["/bin/sh", "-c", _WRAPPER, "agent-bridge", gh, _checked(account), *argv]


def env(gh: str, account: str) -> dict[str, str]:
    """The environment of a gh call made for the account."""
    return {**os.environ, "GH_TOKEN": token(gh, account)}


def _origin(repo: Path | str) -> str | None:
    url = proc.git(repo, "remote", "get-url", "origin", check=False).strip()
    match = _GITHUB_REMOTE.search(url)
    return f"{match.group(1)}/{match.group(2)}".lower() if match else None


def _checked(login: str) -> str:
    if login and not _LOGIN.fullmatch(login):
        raise RuntimeError(f"{login!r} is not a GitHub login")
    return login
