"""What an agent is doing and what it changed, read from Tern, its session transcript and git; its pull request, from gh.

Nothing here writes state or needs the MCP server, so the command line reads it too
(`agent-bridge status`, `agent-bridge diff`), cheaply enough for the Tern plugin to poll.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import accounts, checkouts, proc, store, tern, transcripts

STALL_SECONDS = 90  # a turn with no transcript activity for this long may be waiting on a dialog
STARTUP_SECONDS = 20  # no transcript this long after launch: probably a startup dialog
MAX_UNTRACKED_DIFFS = 200
BUSY = ("starting", "working")

GH = proc.find_executable("gh", os.environ.get("AGENT_BRIDGE_GH"), "/opt/homebrew/bin/gh", "/usr/local/bin/gh")
GH_TIMEOUT = 20  # seconds per gh call: the Telegram bot polls between calls, so a stuck network must not freeze it
# Bots whose inline review comments the bot follows, by author → the name shown on the phone. A repository
# uses one or the other (Cursor Bugbot, or Naboo's AI Review where it replaces Bugbot); config.json
# `review_bots` (login → name) replaces this list.
REVIEW_BOTS = {"cursor[bot]": "Bugbot", "naboo-ai-reviews[bot]": "AI Review"}
# Naboo's AI Review opens each comment with <!-- ai-review: {"title", "severity", "category"} -->.
_AI_REVIEW_META = re.compile(r"<!--\s*ai-review:\s*(\{.*?\})\s*-->", re.DOTALL)
PREVIEW_AUTHOR = "github-actions[bot]"
PREVIEW_MARKER = "<!-- vercel-preview-url -->"  # starts the comment where the preview deployment's URL is kept up to date
STEWARD_SKILL = ".claude/skills/steward/SKILL.md"  # a repository's own instructions for CI, conflicts and review findings
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")  # "owner/repo"


def git_root(path: Path | str) -> Path | None:
    out = proc.git(path, "rev-parse", "--show-toplevel", check=False).strip()
    return Path(out) if out else None


@dataclass
class Observation:
    status: dict
    messages: list[transcripts.Message]
    transcript: Path | None


def process_state(t: dict, blocks: dict[int, dict]) -> str:
    """`live` only when the agent's own program is what runs in its block right now.

    A block that outlived its agent (the shell an adopted session was started from, say) is
    `exited`: typing a message there would run it as a shell command.
    """
    block = blocks.get(t.get("block"))
    if block is None:
        return "closed"
    if block.get("exited") is not None:
        return f"exited ({block['exited']})"
    if t["engine"] == "omp" and block.get("omp_session_file"):
        return "live"
    return "live" if tern.foreground(block["id"], block["window"])[:1] == [t["engine"]] else "exited"


def window(t: dict, blocks: dict[int, dict]) -> str | None:
    return (blocks.get(t.get("block")) or {}).get("window")


def transcript(t: dict, blocks: dict[int, dict]) -> Path | None:
    if t["engine"] == "omp":
        live = (blocks.get(t.get("block")) or {}).get("omp_session_file")
        if live and live.endswith(".jsonl"):
            return Path(live)  # follows /new and /resume typed in the pane
    if t.get("session_file"):
        return Path(t["session_file"])
    if t.get("session_dir"):
        return max(Path(t["session_dir"]).glob("*.jsonl"), key=transcripts.mtime, default=None)
    return transcripts.claude_transcript(t["session_id"]) if t.get("session_id") else None


def observe(t: dict, blocks: dict[int, dict]) -> Observation:
    """What an agent is doing right now. Reads only: polling must never write state."""
    process = process_state(t, blocks)
    path = transcript(t, blocks)
    messages: list[transcripts.Message] = []
    written_at = 0.0
    if path:
        try:
            messages = transcripts.read_messages(t["engine"], path)
            written_at = path.stat().st_mtime
        except OSError:
            path = None
    age = time.time() - written_at if path else None
    turn = transcripts.turn_state(t["engine"], messages, age or 0)
    if process != "live":
        state = process
    elif blocks[t["block"]].get("working"):
        state = "working"  # omp tells Tern when it is busy, retries after an error included
    elif turn == "idle" and written_at < t.get("sent_at", 0):
        state = "working"  # a message was sent and is not in the transcript yet
    else:
        state = turn
    status = {
        "name": t["name"],
        "engine": t["engine"],
        "model": transcripts.last_model(messages) or t.get("model") or "default",
        "thinking": t.get("thinking") or "default",
        "state": state,
        "seconds_since_activity": round(age) if age is not None else None,
        "branch": t.get("branch"),
        "cwd": t["cwd"],
    }
    if t.get("role") == "desk":
        status["desk"] = True  # no repository: no branch, diff or ship
    if t.get("adopted"):
        status["adopted"] = True
    if t.get("shipped_at"):
        status["shipped_at"] = t["shipped_at"]
    # `warning` is for the orchestrator (it names the tools to use); `alert` says the same on a phone, in plain words.
    if state == "working" and age is not None and age > STALL_SECONDS:
        status["warning"] = "no transcript activity for a while: may be waiting on an approval or dialog (see capture_screen)"
        status["alert"] = "No activity for a while: it may be waiting for you"
    elif state == "starting" and time.time() - t.get("sent_at", t["created_at"]) > STARTUP_SECONDS:
        status["warning"] = "no transcript yet: check capture_screen (startup dialog, login, trust prompt?)"
        status["alert"] = "It has not started yet: its tab may be waiting for you"
    elif state not in BUSY and transcripts.last_turn_failed(messages):
        status["warning"] = "the last turn ended on an error or was aborted; the last message predates it (see capture_screen)"
        status["alert"] = "Its last turn ended on an error"
    return Observation(status, messages, path)


def statuses(names: list[str] | None) -> list[dict]:
    blocks = tern.scan()
    tasks = store.all_tasks() if names is None else [store.load(n) for n in names]
    return [observe(t, blocks).status for t in tasks]


def report(t: dict, blocks: dict[int, dict], history: int = 0) -> dict:
    """Status, latest assistant message (normally the report) and git summary of one agent."""
    seen = observe(t, blocks)
    status = seen.status
    status["last_message"] = transcripts.last_assistant_text(seen.messages)
    if history > 0:
        texts = [m.text for m in seen.messages if m.role == "assistant" and m.text]
        status["history"] = texts[-min(history, 50) :]
    if t.get("base_sha"):
        cwd = t["cwd"]
        status["branch"] = proc.git(cwd, "rev-parse", "--abbrev-ref", "HEAD", check=False).strip() or t.get("branch")
        status["commits"] = proc.git(cwd, "log", "--oneline", f"{t['base_sha']}..HEAD", check=False).strip().splitlines()
        status["uncommitted"] = proc.git(cwd, "status", "--short", check=False).strip().splitlines()
        status["diffstat_vs_base"] = proc.git(cwd, "diff", "--shortstat", t["base_sha"], check=False).strip()
    if t.get("isolation"):
        status["merge"] = checkouts.bring_back_hint(t["isolation"], t["name"], t["branch"])
    return status


def diff(t: dict, path: str | None = None, stat_only: bool = False, max_chars: int = 80_000) -> str:
    """Everything the agent changed since its base commit: commits, uncommitted edits and new files."""
    if not t.get("base_sha"):
        raise ValueError(f"{t['name']} does not run in a git repository: no diff available")
    cwd = git_root(t["cwd"]) or t["cwd"]  # the whole repository, even for a session living in a subdirectory
    max_chars = max(1_000, min(max_chars, 400_000))
    spec = ["--", path] if path else []
    # No external diff drivers or textconv filters: the repository's config is not trusted to run commands here.
    plain = ("--no-ext-diff", "--no-textconv")
    parts = [proc.git(cwd, "diff", *plain, "--stat" if stat_only else "--patch", t["base_sha"], *spec, check=False)]
    untracked = [f for f in proc.git(cwd, "ls-files", "-z", "--others", "--exclude-standard", *spec).split("\0") if f]
    if stat_only:
        if untracked:
            parts.append("untracked: " + ", ".join(untracked))
    else:
        size = len(parts[0])
        for i, file in enumerate(untracked):
            if size > max_chars or i == MAX_UNTRACKED_DIFFS:
                parts.append(f"… {len(untracked) - i} more untracked file(s) not shown: " + ", ".join(untracked[i : i + 50]))
                break
            patch = proc.git(cwd, "diff", *plain, "--no-index", "--", "/dev/null", file, check=False)
            parts.append(patch or f"(new file {file}: could not be diffed, e.g. a nested repository)")
            size += len(parts[-1])
    out = "\n".join(p for p in parts if p.strip()) or "(no changes)"
    if len(out) > max_chars:
        out = out[:max_chars] + f"\n… truncated ({len(out)} chars total; narrow with path= or raise max_chars)"
    return out


def _gh(cwd: str, *args: str, account: str | None = None) -> str:
    """gh in `cwd`, as `account` when given (its token in GH_TOKEN), else as gh's active account."""
    if not GH:
        raise RuntimeError("gh not found; install the GitHub CLI (https://cli.github.com) and run `gh auth login`")
    env = accounts.env(GH, account) if account else None
    return proc.run([GH, *args], cwd=cwd, timeout=GH_TIMEOUT, env=env)


def _gh_list(cwd: str, endpoint: str, account: str | None) -> list[dict]:
    """Every item of a paginated REST list. gh fills {owner} and {repo} from the checkout's remote."""
    return [item for page in json.loads(_gh(cwd, "api", "--paginate", "--slurp", endpoint, account=account)) for item in page]


def pr_status(t: dict) -> dict | None:
    """The pull request of an agent's branch, read with gh in its checkout; None until there is one.

    {"number", "url", "title", "state": open | merged | closed, "draft",
     "closed_at": when it merged or closed, as GitHub writes it (ISO 8601), None while open,
     "checks": [{"name", "state": pending | success | failure, "url"}],
     "preview": the preview deployment's https URL, or None,
     "comments": [{"id", "path", "line", "body", "url", "reviewer", "severity"}],  AI reviewers' inline comments
     "head": the pull request's head commit, "base": its base branch,
     "base_sha": the commit that branch is at now, read only while the pull request conflicts (else None: GitHub's own
       baseRefOid is the base as of the pull request's last update, which does not follow the branch),
     "conflicts": True when it conflicts with its base, False when it does not, None while GitHub has not worked it out}
    The newest pull request of the branch in this repository: a fork's pull request from a branch of the same name
    is not the agent's, and one that closed before the agent was last asked to ship belongs to an earlier life of the
    branch name (None: the agent has not opened its pull request yet).
    The preview and the comments are read only while the pull request is open. Raises RuntimeError when gh fails.
    gh reads as the agent's GitHub account (`github_account`), which can see its repository.
    """
    if not t.get("branch"):
        return None  # no branch, no pull request: a desk agent, or a session outside git
    cwd, account = t["cwd"], t.get("github_account")
    fields = (
        "number,url,title,state,isDraft,statusCheckRollup,isCrossRepository,closedAt,createdAt,"
        "headRefOid,baseRefName,mergeable,mergeStateStatus"
    )
    try:
        listed = _gh(
            cwd, "pr", "list", "--head", t["branch"], "--state", "all", "--limit", "10", "--json", fields, account=account
        )
        found = json.loads(listed)
        own = [row for row in found if not row.get("isCrossRepository")]
        if not own:
            return None
        raw = max(own, key=lambda row: row.get("createdAt") or "")  # ISO 8601 UTC: it sorts as time does
        state = raw["state"].lower()
        if state != "open" and _before(raw.get("closedAt"), t.get("shipped_at")):
            return None
        pr = {
            "number": raw["number"],
            "url": raw["url"],
            "title": raw.get("title") or "",
            "state": state,
            "closed_at": raw.get("closedAt"),
            "draft": bool(raw.get("isDraft")),
            "checks": _checks(raw.get("statusCheckRollup") or []),
            "preview": None,
            "comments": [],
            "head": raw.get("headRefOid"),
            "base": raw.get("baseRefName"),
            "base_sha": None,
            "conflicts": _conflicts(raw.get("mergeable"), raw.get("mergeStateStatus")),
        }
        if pr["state"] == "open":
            pulls, issues = f"repos/{{owner}}/{{repo}}/pulls/{pr['number']}", f"repos/{{owner}}/{{repo}}/issues/{pr['number']}"
            pr["comments"] = _reviews(_gh_list(cwd, f"{pulls}/comments?per_page=100", account))
            pr["preview"] = _preview(_gh_list(cwd, f"{issues}/comments?per_page=100", account))
            if pr["conflicts"] and pr["base"]:
                pr["base_sha"] = _tip(cwd, pr["base"], account)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise RuntimeError(f"unexpected answer from gh ({type(e).__name__}: {e})") from e
    return pr


def _tip(cwd: str, branch: str, account: str | None) -> str:
    """The commit `branch` of the pull request's repository is at now. gh fills {owner} and {repo} from the checkout's remote."""
    ref = json.loads(_gh(cwd, "api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{quote(branch, safe='/')}", account=account))
    return ref["object"]["sha"]


def _before(when: str | None, epoch: float | None) -> bool:
    """True when `when`, a time as GitHub writes it (ISO 8601), is earlier than `epoch` seconds; False when either is unknown."""
    if not when or not epoch:
        return False
    try:
        return datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() < epoch
    except ValueError:
        return False


def _checks(rollup: list[dict]) -> list[dict]:
    """GitHub's check runs and commit statuses, each as pending, success or failure."""
    checks = []
    for item in rollup:
        if "context" in item:  # a commit status
            name, url = item["context"], item.get("targetUrl")
            state = {"SUCCESS": "success", "FAILURE": "failure", "ERROR": "failure"}.get(item.get("state"), "pending")
        else:  # a check run
            name, url = item.get("name"), item.get("detailsUrl")
            ok = item.get("conclusion") in ("SUCCESS", "NEUTRAL", "SKIPPED")
            state = ("success" if ok else "failure") if item.get("status") == "COMPLETED" else "pending"
        checks.append({"name": name or "(unnamed check)", "state": state, "url": url or None})
    return checks


def _conflicts(mergeable: object, merge_state: object) -> bool | None:
    """Whether a pull request conflicts with its base; None while GitHub has not worked it out (UNKNOWN) or does not say."""
    if mergeable == "CONFLICTING" or merge_state == "DIRTY":
        return True
    return False if mergeable == "MERGEABLE" else None


def review_bots() -> dict[str, str]:
    """Review bot login → its name: config.json `review_bots` when set, else REVIEW_BOTS."""
    configured = store.read_config().get("review_bots")
    if configured is None:
        return REVIEW_BOTS
    if not isinstance(configured, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in configured.items()):
        raise RuntimeError('config.json review_bots must map a GitHub login to a name, e.g. {"cursor[bot]": "Bugbot"}')
    return configured


def steward_repos() -> frozenset[str]:
    """The repositories (`owner/repo`, lower case) where the Steward may act without a tap: config.json `steward_auto`.

    Empty when it is not set: Auto is then offered nowhere. A malformed entry is an error, never a repository left out.
    """
    configured = store.read_config().get("steward_auto")
    if configured is None:
        return frozenset()
    if not isinstance(configured, list) or not all(isinstance(r, str) and _REPO.fullmatch(r) for r in configured):
        raise RuntimeError('config.json steward_auto must list repositories as "owner/repo", e.g. ["merlinh0/agent-bridge"]')
    return frozenset(r.lower() for r in configured)


def has_steward_skill(t: dict) -> bool:
    """Whether the agent's checkout has the repository's steward skill, which the Steward's requests then name."""
    return (Path(t["cwd"]) / STEWARD_SKILL).is_file()


def _reviews(comments: list[dict]) -> list[dict]:
    bots = review_bots()
    found = []
    for c in comments:
        reviewer = bots.get((c.get("user") or {}).get("login") or "")
        if reviewer is None:
            continue
        body = c.get("body") or ""
        severity = None
        if meta := _AI_REVIEW_META.search(body):
            try:
                value = json.loads(meta.group(1)).get("severity")
            except (ValueError, AttributeError):
                value = None
            severity = value if value in ("critical", "warning", "suggestion") else None
        found.append(
            {
                "id": c["id"],
                "path": c.get("path"),
                "line": c.get("line") or c.get("original_line"),
                "body": body,
                "url": c.get("html_url"),
                "reviewer": reviewer,
                "severity": severity,
            }
        )
    return found


def _preview(comments: list[dict]) -> str | None:
    """The preview's URL, from the newest comment the preview workflow wrote (it is the only author trusted for it)."""
    for comment in reversed(comments):
        body = comment.get("body") or ""
        if (comment.get("user") or {}).get("login") != PREVIEW_AUTHOR or not body.lstrip().startswith(PREVIEW_MARKER):
            continue
        if url := re.search(r"https://[^\s<>\"')\]]+", body):
            return url.group(0).rstrip(".,;:")
    return None
