"""The agent ledger: one JSON line per agent the bridge has run, kept in `<state>/ledger.jsonl`.

An agent is written when it is stopped (or forgotten: the line comes first, before its files go) and again when its pull
request changes state, by the Telegram bot for a live agent and by `settle` for a forgotten one. A line is keyed by
(name, started_at): recording the same agent again replaces its line, so every write is safe to repeat.

{name, repo, branch, engine, models, started_at, ended_at, wall_seconds, cost_usd, tokens, outcome,
 pr_url, pr_number, pr_title, pr_closed_at, fix, shipped_at, github_account, recorded_at}

- cost_usd and tokens: everything the agent's omp session files record (main session, subagents, side calls); None for
  Claude Code, whose transcripts carry no cost. models: `provider/model` of every assistant message.
- ended_at: when the agent was last stopped, None while it has not been (an agent recorded on a pull request change);
  wall_seconds: ended_at - started_at.
- outcome: `merged` or `closed` (its pull request), `shipped` (pull request open), `abandoned` (no pull request), `desk` (a
  desk agent has none), `unknown` (gh could not be read and nothing was known before: `settle` reads it again). Only a pull
  request the bridge shipped is an agent's (`shipped_at`): one never shipped is `abandoned`, whatever its branch name finds.
- fix: the pull request's title starts with `fix` as a conventional commit does (`fix:`, `fix(scope):`, `fix!:`).

Reports count an agent on the day of its pull request's merge or closing, else of its last stop (Europe/Paris, [since, until)).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import agents, store, usage

log = logging.getLogger("agent_bridge")

PARIS = ZoneInfo("Europe/Paris")
DIGEST_HOUR = 9  # Monday, Europe/Paris: the weekly digest goes out from this hour
_FIX = re.compile(r"fix(\([^)]*\))?!?:", re.IGNORECASE)
_DONE = ("merged", "closed")
_FAILED = object()  # reading the pull request failed: unlike None, which is "there is none"


def is_fix(title: str | None) -> bool:
    return bool(title and _FIX.match(title.strip()))


# ---------------------------------------------------------------- the file


def _key(entry: dict) -> tuple[str, float]:
    return entry["name"], entry["started_at"]


def load() -> list[dict]:
    """Every line. A line that does not parse is an error: a report that skipped it would pass for the whole ledger."""
    try:
        text = store.LEDGER.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    entries = []
    for n, line in enumerate(text.splitlines(), 1):
        try:
            entry = json.loads(line)
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("name"), str)
                or not isinstance(entry.get("started_at"), float)
            ):
                raise TypeError("not an agent line")
        except (ValueError, TypeError) as e:
            raise ValueError(f"{store.LEDGER}:{n} is not a ledger line ({e}); fix or delete it") from e
        entries.append(entry)
    return entries


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    """The MCP server and the bot both write the ledger: one read-modify-write at a time."""
    store.ensure_dirs()
    with open(store.LEDGER_LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _upsert(key: tuple[str, float], make: Callable[[dict | None], dict | None]) -> dict | None:
    """Replace (or add) the line of `key` with what `make` returns from the current one; None leaves the file alone."""
    with _locked():
        entries = load()
        index = next((i for i, e in enumerate(entries) if _key(e) == key), None)
        new = make(entries[index] if index is not None else None)
        if new is None:
            return None
        if index is None:
            entries.append(new)
        else:
            entries[index] = new
        store.write_text(store.LEDGER, "".join(json.dumps(e, sort_keys=True) + "\n" for e in entries))
        return new


# ---------------------------------------------------------------- writing


def _shipped_pr(t: dict) -> dict | None:
    """The pull request the bridge shipped for this agent (`t` is its record, or what a ledger line keeps of it).

    None when it never shipped it: `shipped_at` is what ties a pull request to an agent. Without it the newest pull request of
    the branch is anybody's: the release pull request from `dev` that an adopted session's branch finds, or an earlier life of
    the name agent/<name>. Crediting that to the agent would count a merged pull request, its title and its fix share that are
    not its work, and spread its cost over somebody else's.
    """
    if not t.get("shipped_at"):
        return None
    return agents.pr_status(t)


def _read_pr(t: dict) -> object:
    try:
        return _shipped_pr(t)
    except (RuntimeError, OSError) as e:
        log.warning("ledger: could not read %s's pull request (%s)", t["name"], e)
        return _FAILED


def _epoch(when: str | None) -> float | None:
    try:
        return datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp() if when else None
    except ValueError:
        return None


def _pr_part(desk: bool, pr: dict | None) -> dict:
    """The fields that come from the pull request (None: the agent has none)."""
    state = pr["state"] if pr else None
    title = pr.get("title") or "" if pr else None
    return {
        "outcome": "desk" if desk else {"merged": "merged", "closed": "closed", "open": "shipped"}.get(state, "abandoned"),
        "pr_url": pr["url"] if pr else None,
        "pr_number": pr["number"] if pr else None,
        "pr_title": title,
        "pr_closed_at": _epoch(pr.get("closed_at")) if pr and state != "open" else None,
        "fix": is_fix(title),
    }


def record(t: dict, *, ended: bool, pr: object = None, now: float | None = None) -> dict:
    """Write (or rewrite) the line of agent `t`, from its record, its session files and its pull request.

    `pr` is the pull request as `agents.pr_status` gives it, or None to have it read here. `ended`: the agent is being stopped.
    A pull request that cannot be read leaves what the line already says; with nothing known the outcome is `unknown`.
    """
    now = time.time() if now is None else now
    if pr is None:
        pr = _read_pr(t)
    desk = t.get("role") == "desk"
    if t["engine"] == "omp":
        spent = usage.read(usage.files(t.get("session_dir"), t.get("session_file")))
        cost, tokens, models = spent.cost_usd, spent.tokens, spent.models
    else:
        cost, tokens, models = None, None, []

    def make(previous: dict | None) -> dict:
        ended_at = now if ended else (previous or {}).get("ended_at")
        if pr is _FAILED:
            part = (
                {k: previous[k] for k in _pr_part(desk, None) if k in previous}
                if previous and previous.get("outcome") != "unknown"
                else {**_pr_part(desk, None), "outcome": "desk" if desk else "unknown"}
            )
        else:
            part = _pr_part(desk, pr)  # type: ignore[arg-type]
        return {
            "name": t["name"],
            "repo": t.get("repo"),
            "branch": t.get("branch"),
            "engine": t["engine"],
            "models": models or ([t["model"]] if t.get("model") else []),
            "started_at": t["created_at"],
            "ended_at": ended_at,
            "wall_seconds": round(ended_at - t["created_at"]) if ended_at else None,
            "cost_usd": cost,
            "tokens": tokens,
            **part,
            "shipped_at": t.get("shipped_at"),
            "github_account": t.get("github_account"),
            "recorded_at": now,
        }

    entry = _upsert((t["name"], t["created_at"]), make)
    assert entry is not None
    return entry


def pending(entries: list[dict]) -> list[dict]:
    """The stopped agents whose pull request may still change, or was never read: `settle` reads them again."""
    return [e for e in entries if e.get("ended_at") is not None and e.get("outcome") in ("shipped", "unknown")]


def settle(entry: dict, pr: dict | None) -> dict:
    """Update a stopped agent's line from its pull request, read again (cost, time and models stay as they were)."""

    def make(current: dict | None) -> dict | None:
        if current is None:
            return None
        part = _pr_part(current.get("outcome") == "desk", pr)
        if pr is None and current["outcome"] == "shipped":
            return None  # nothing found this time: what the line says was read from the pull request
        return {**current, **part}

    return _upsert(_key(entry), make) or entry


def read_pr_of(entry: dict) -> dict | None:
    """The pull request of a stopped agent's line, read in the repository it ran on; None for an agent that was never shipped
    (see `_shipped_pr`), without asking gh. RuntimeError when gh fails."""
    return _shipped_pr(
        {
            "cwd": entry["repo"],
            "branch": entry["branch"],
            "shipped_at": entry.get("shipped_at"),
            "github_account": entry.get("github_account"),
        }
    )


# ---------------------------------------------------------------- reading


def day_start(day: date) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=PARIS).timestamp()


def parse_day(text: str) -> float:
    try:
        return day_start(date.fromisoformat(text))
    except ValueError:
        raise ValueError(f"{text!r} is not a day: use YYYY-MM-DD") from None


def when(entry: dict) -> float:
    """The moment a report counts the agent at: its pull request's merge or closing, else its last stop, else its start."""
    if entry.get("outcome") in _DONE and entry.get("pr_closed_at"):
        return entry["pr_closed_at"]
    return entry.get("ended_at") or entry["started_at"]


def select(entries: list[dict], since: float | None = None, until: float | None = None) -> list[dict]:
    """The agents counted in [since, until), oldest first."""
    chosen = [e for e in entries if (since is None or when(e) >= since) and (until is None or when(e) < until)]
    return sorted(chosen, key=when)


def totals(entries: list[dict]) -> dict:
    """Spend and outcomes of `entries`. cost_per_merged_pr: all their spend over their merged pull requests, the abandoned
    agents' included; None when none merged. Agents without cost data (Claude Code) are counted in `uncosted`, not as free."""
    merged = [e for e in entries if e["outcome"] == "merged"]
    fixes = [e for e in merged if e.get("fix")]
    costs = [e["cost_usd"] for e in entries if e.get("cost_usd") is not None]
    spend = sum(costs)
    return {
        "agents": len(entries),
        "cost_usd": spend,
        "uncosted": len(entries) - len(costs),
        "wall_seconds": sum(e["wall_seconds"] or 0 for e in entries),
        "merged": len(merged),
        "cost_per_merged_pr": spend / len(merged) if merged else None,
        "fix": len(fixes),
        "fix_share": len(fixes) / len(merged) if merged else None,
        "abandoned": sum(e["outcome"] == "abandoned" for e in entries),
    }


def _usd(value: float | None) -> str:
    return "n/a" if value is None else f"${value:.2f}"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "running"
    hours, minutes = divmod(round(seconds) // 60, 60)
    return f"{hours}h{minutes:02d}" if hours else f"{minutes}m" if minutes else f"{round(seconds)}s"


def _share(t: dict) -> str:
    return "n/a" if t["fix_share"] is None else f"{t['fix_share']:.0%} ({t['fix']} of {t['merged']})"


def _pr(e: dict) -> str:
    return f"#{e['pr_number']}" if e.get("pr_number") else "-"


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_md(entries: list[dict], since: float | None, until: float | None) -> str:
    def day(ts: float | None, empty: str) -> str:
        return datetime.fromtimestamp(ts, PARIS).strftime("%Y-%m-%d") if ts is not None else empty

    end = f"{day(until, '')} excluded" if until is not None else "now"
    out = [f"# Agent ledger, {day(since, 'the start')} to {end} (Europe/Paris)", ""]
    if not entries:
        return "\n".join([*out, "No agent recorded in this period.", ""])
    out += ["| agent | repo | outcome | PR | cost | wall | models |", "|---|---|---|---|---|---|---|"]
    for e in entries:
        repo = (e.get("repo") or "-").rstrip("/").rsplit("/", 1)[-1]
        out.append(
            f"| {_cell(e['name'])} | {_cell(repo)} | {e['outcome']} | {_pr(e)} | {_usd(e.get('cost_usd'))} "
            f"| {_duration(e.get('wall_seconds'))} | {_cell(', '.join(e.get('models') or []) or '-')} |"
        )
    if merged := [e for e in entries if e["outcome"] == "merged"]:
        out += ["", "## Merged pull requests", "", "| PR | title | agent | cost | wall |", "|---|---|---|---|---|"]
        out += [
            f"| {_pr(e)} | {_cell(e.get('pr_title') or '')} | {_cell(e['name'])} | {_usd(e.get('cost_usd'))} "
            f"| {_duration(e.get('wall_seconds'))} |"
            for e in merged
        ]
    t = totals(entries)
    out += ["", "## Totals", ""]
    out.append(
        f"- agents: {t['agents']}, spend {_usd(t['cost_usd'])}"
        + (f" ({t['uncosted']} without cost data)" if t["uncosted"] else "")
    )
    out.append(f"- merged pull requests: {t['merged']}, cost per merged PR {_usd(t['cost_per_merged_pr'])}")
    out.append(f"- fix share of merged: {_share(t)}")
    out.append(f"- agents abandoned: {t['abandoned']}")
    return "\n".join([*out, ""])


def render_json(entries: list[dict], since: float | None, until: float | None) -> str:
    return json.dumps({"since": since, "until": until, "totals": totals(entries), "agents": entries}, indent=2)


# ---------------------------------------------------------------- the weekly digest


def _monday(now: float) -> date:
    today = datetime.fromtimestamp(now, PARIS).date()
    return today - timedelta(days=today.weekday())


def week_key(now: float) -> str:
    year, week, _ = _monday(now).isocalendar()
    return f"{year}-W{week:02d}"


def _due_at(monday: date) -> float:
    """When the digest is due in the ISO week that starts on `monday`: 09:00 Paris."""
    return datetime.combine(monday, datetime.min.time(), PARIS).replace(hour=DIGEST_HOUR).timestamp()


def digest_due(now: float, posted: str) -> str | None:
    """The week key to post the digest under, or None: already posted this ISO week, or it is Monday before 09:00 Paris."""
    key = week_key(now)
    return key if key != posted and now >= _due_at(_monday(now)) else None


def week_start(key: str) -> float:
    """When the digest posted under the week key `2026-W51` was due: the Monday of that ISO week, 09:00 Paris.
    ValueError for a week that does not exist."""
    year, _, week = key.partition("-W")
    return _due_at(date.fromisocalendar(int(year), int(week), 1))


def _last_weeks(entries: list[dict], now: float) -> tuple[date, list[dict], list[dict]]:
    """(the Monday that ended the last full ISO week, the agents counted in it, those counted in the week before)."""
    monday = _monday(now)
    bounds = [day_start(monday - timedelta(days=d)) for d in (14, 7, 0)]
    return monday, select(entries, bounds[1], bounds[2]), select(entries, bounds[0], bounds[1])


def digest_line(entries: list[dict], now: float, waiting: int) -> str:
    """The last full week in one sentence for a phone: what merged, what the agents cost, and how many of them wait for the user.
    `digest` has the figures."""
    t = totals(_last_weeks(entries, now)[1])
    if not t["agents"]:
        said = "no agent ran"
    else:
        said = f"{t['merged']} PR{'' if t['merged'] == 1 else 's'} merged" if t["merged"] else "no PR merged"
        if t["uncosted"] < t["agents"]:  # none of the agents has cost data: there is nothing to say about spend
            said += f", {_usd(t['cost_usd'])} spent"
    if waiting:
        said += f"; {waiting} agent{' waits' if waiting == 1 else 's wait'} for you"
    return f"Last week: {said}"


def digest(entries: list[dict], now: float, waiting: list[str]) -> str:
    """The last full ISO week against the one before it, in 7 to 10 lines. `waiting`: agents that need the user."""
    monday, last, before = _last_weeks(entries, now)
    this, prior = totals(last), totals(before)
    first = monday - timedelta(days=7)
    iso = first.isocalendar()
    lines = [f"🤖 Week {iso.year}-W{iso.week:02d} ({first:%d %b} to {monday - timedelta(days=1):%d %b})"]
    lines.append(f"Merged PRs: {this['merged']} (week before: {prior['merged']})")
    per, was = this["cost_per_merged_pr"], prior["cost_per_merged_pr"]
    lines.append(f"Cost per merged PR: {_usd(per)} (week before: {_usd(was)})")
    fix_was = "n/a" if prior["fix_share"] is None else f"{prior['fix_share']:.0%}"
    lines.append(f"Fix share of merged: {_share(this)} (week before: {fix_was})")
    note = f", {this['uncosted']} without cost data" if this["uncosted"] else ""
    lines.append(f"Spend: {_usd(this['cost_usd'])} over {this['agents']} agents, {this['abandoned']} abandoned{note}")
    costly = sorted((e for e in last if e.get("cost_usd")), key=lambda e: e["cost_usd"], reverse=True)[:3]
    if costly:
        lines.append("Costliest agents:")
        lines += [f"  {i}. {e['name']} {_usd(e['cost_usd'])} ({e['outcome']})" for i, e in enumerate(costly, 1)]
    else:
        lines.append("Costliest agents: none")
    shown = ", ".join(waiting[:5]) + (f" and {len(waiting) - 5} more" if len(waiting) > 5 else "")
    lines.append(f"Waiting on you: {shown or 'nothing'}")
    return "\n".join(lines)
