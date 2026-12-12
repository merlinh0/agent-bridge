"""The daily brief: what waits on the user today, posted to Telegram by a scheduled job that needs neither the bot nor Tern.

`agent-bridge brief run` reads the sources (sources in brief_sources.py), decides what earns a line, lays it out (brief_layout.py)
and posts one message to the paired chat's main thread. What the user chose lives in `brief.json` (the user's own file: the job
never writes it); what the job remembers is in `brief-state.json` (both in the state directory).

Delivery contract:
- Nothing runs on defaults: a missing or invalid `brief.json` (or an unreadable state file) is said in Telegram, once, and the run
  stops. A source that cannot be read keeps its bookmark and its ledger, and the brief ends with a line naming it.
- A run is idempotent per date. Before the call, the run record of the date says "sending"; after Telegram answers with the
  message's id it says "sent", and only then do the ledger and the bookmarks change (one write). A run that finds "sent" does
  nothing; one that finds "sending" without an id cannot know whether the brief went out, so it posts a short note, never a second
  brief. Telegram refusing the message (a 4xx) is known not to have posted it: the record says "failed" and the next run tries again.
- Pull requests are read again, live, just before sending: what has resolved since is dropped, and what cannot be read again is
  left out and named, never asserted.
- Model use is limited to reading Slack and Linear, in a run that cannot write, and to one answer with no tool at all that
  chooses and rewords what was read (brief_layout.py), all under `max_cost` (USD for the whole brief). An answer that cannot be
  used is a plainer brief, never a missing one.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import accounts, agents, models, proc, remote, store, style, telegram
from . import brief_layout as layout
from . import brief_sources as sources
from .brief_layout import Line
from .brief_sources import SOURCES, Item, Read, SourceError, clean, parse_time

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MIN_LINES = 6  # the header, the four "could not be read" lines a brief can end with, and the count line
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
SERVER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
STATE_VERSION = 1
RUN_STATUSES = ("sending", "sent", "noted", "failed", "refused")

# What `install` writes when brief.json is missing: the user's choices, and nothing the user has not chosen except `model` (a dry
# run on 2026-12-11 measured the Slack read at $0.02 on the fast tier, and over $0.50 on the balanced tier at medium thinking)
# and `lookback_days` (how far back Slack is read: a week covers a weekend).
TEMPLATE: dict = {
    "time": "08:30",
    "days": ["mon", "tue", "wed", "thu", "fri"],
    "timezone": "Europe/Paris",
    "max_lines": 15,
    "max_cost": 0.5,
    "model": "auto:fast",
    "sources": {
        "github": {"accounts": ["merlin-naboo", "sashabriffaux-png", "merlinh0"]},
        "slack": {"mcp_server": "slack", "lookback_days": 7},
        "linear": {"mcp_server": "linear"},
        "agents": {},
    },
    "notes": [
        "max_cost: USD for the whole brief (omp --max-cost). 0.50 is unmeasured: set it from `agent-bridge brief run --dry-run`.",
        "lookback_days (Slack) is unmeasured too: how many days back a mention or a direct message still counts as waiting.",
        "Edit this file, then run `agent-bridge brief install` again so that launchd follows the time and the days.",
    ],
}


class BriefError(RuntimeError):
    """The brief cannot run as asked: its preferences or its state are missing or wrong. The message says what to fix."""


# --- preferences -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Prefs:
    hour: int
    minute: int
    days: tuple[str, ...]  # in the order of DAYS
    zone: ZoneInfo
    max_lines: int
    max_cost: float
    model: str | None
    sources: dict[str, dict]


def prefs_path() -> Path:
    return store.STATE / "brief.json"


def state_path() -> Path:
    return store.STATE / "brief-state.json"


def log_path() -> Path:
    """Where launchd writes what `brief run` prints."""
    return store.STATE / "brief.log"


def load_prefs(path: Path | None = None) -> Prefs:
    path = path or prefs_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BriefError(f"{path} is missing: run `agent-bridge brief install` to write the template, then edit it") from None
    except (OSError, ValueError) as e:
        raise BriefError(f"{path} cannot be read as JSON ({e}); fix it") from e
    return parse_prefs(data, str(path))


def parse_prefs(data: object, name: str) -> Prefs:
    def bad(why: str) -> BriefError:
        return BriefError(f"{name}: {why}")

    def number(key: str) -> float:
        value = data[key]  # type: ignore[index]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise bad(f"{key} must be a number, got {value!r}")
        return value

    if not isinstance(data, dict):
        raise bad("must hold a JSON object")
    for key in sorted(set(data) - set(TEMPLATE)):
        raise bad(f"unknown key {key!r} (known: {', '.join(TEMPLATE)})")
    for key in ("time", "days", "timezone", "max_lines", "max_cost", "sources"):
        if key not in data:
            raise bad(f"{key} is required")
    clock = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", data["time"]) if isinstance(data["time"], str) else None
    if clock is None:
        raise bad(f'time must be "HH:MM" on 24 hours, got {data["time"]!r}')
    days = data["days"]
    if not isinstance(days, list) or not days or not all(d in DAYS for d in days) or len(set(days)) != len(days):
        raise bad(f"days must be a list of distinct days among {', '.join(DAYS)}, got {days!r}")
    try:
        zone = ZoneInfo(data["timezone"]) if isinstance(data["timezone"], str) else None
    except (ZoneInfoNotFoundError, ValueError):
        zone = None
    if zone is None:
        raise bad(f'timezone must be an IANA name such as "Europe/Paris", got {data["timezone"]!r}')
    lines = data["max_lines"]
    if isinstance(lines, bool) or not isinstance(lines, int) or lines < MIN_LINES:
        raise bad(f"max_lines must be a whole number of at least {MIN_LINES}, got {lines!r}")
    cost = number("max_cost")
    if cost <= 0:
        raise bad(f"max_cost must be more than 0 (USD for the whole brief), got {cost!r}")
    model = data.get("model")
    if model is not None and not (isinstance(model, str) and model.strip()):
        raise bad(f"model must be a model name, or left out for omp's own default, got {model!r}")
    notes = data.get("notes", [])
    if not isinstance(notes, (str, list)) or (isinstance(notes, list) and not all(isinstance(n, str) for n in notes)):
        raise bad("notes must be text, or a list of text")
    chosen = data["sources"]
    if not isinstance(chosen, dict) or not chosen:
        raise bad(f"sources must say which of {', '.join(SOURCES)} to read")
    for source, settings in chosen.items():
        if source not in SOURCES:
            raise bad(f"unknown source {source!r} (known: {', '.join(SOURCES)})")
        _check_source(source, settings, bad)
    return Prefs(
        int(clock[1]), int(clock[2]), tuple(d for d in DAYS if d in days), zone, lines, float(cost), model,
        {s: chosen[s] for s in SOURCES if s in chosen},
    )  # fmt: skip


def _check_source(source: str, settings: object, bad: Callable[[str], BriefError]) -> None:
    keys = {"github": {"accounts"}, "slack": {"mcp_server", "lookback_days"}, "linear": {"mcp_server"}, "agents": set()}[source]
    if not isinstance(settings, dict) or set(settings) != keys:
        raise bad(f"sources.{source} must be an object with {', '.join(sorted(keys)) or 'no setting'}")
    if source == "github":
        logins = settings["accounts"]
        if not isinstance(logins, list) or not logins or len({str(x).lower() for x in logins}) != len(logins):
            raise bad("sources.github.accounts must be a list of distinct GitHub logins")
        if not all(isinstance(x, str) and LOGIN.fullmatch(x) for x in logins):
            raise bad(f"sources.github.accounts holds something that is not a GitHub login: {logins!r}")
    if "mcp_server" in settings and not (isinstance(settings["mcp_server"], str) and SERVER.fullmatch(settings["mcp_server"])):
        raise bad(f"sources.{source}.mcp_server must be the name of an MCP server in omp, got {settings['mcp_server']!r}")
    days = settings.get("lookback_days", 1)
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise bad(f"sources.{source}.lookback_days must be a whole number of days, at least 1, got {days!r}")


# --- state -----------------------------------------------------------------------------------------------------------


@dataclass
class State:
    """What the job remembers. Written only by the job, and only whole (store.write_json replaces the file).

    bookmarks: source → the UTC time of the newest item read when a brief last went out.
    ledger: source → id → {"status", "first", "date"} of what a brief reported.
    runs: date → {"status": sending | sent | noted | failed | refused, ...}; a sent one keeps the brief's full list ("items").
    """

    bookmarks: dict[str, str] = field(default_factory=dict)
    ledger: dict[str, dict[str, dict]] = field(default_factory=dict)
    runs: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> State:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as e:
            raise BriefError(f"{path} cannot be read ({e}); fix it or delete it, which forgets what was reported") from e
        if (why := _state_problem(data)) is not None:
            raise BriefError(f"{path} {why}; fix it or delete it, which forgets what was reported")
        for day, record in data["runs"].items():
            if "items" in record:  # what /brief lists: a part it cannot show costs that part, never the bookkeeping beside it
                if isinstance(record["items"], list):
                    record["items"], lost = layout.sound_entries(record["items"])
                else:
                    del record["items"]
                    lost = ["its list, which is not a list"]
                for what in lost:
                    print(f"{path}: the brief of {day} skipped {what} in its list", file=sys.stderr)
        return cls(data["bookmarks"], data["ledger"], data["runs"])

    def save(self, path: Path) -> None:
        store.ensure_dirs()
        store.write_json(path, {"version": STATE_VERSION, "bookmarks": self.bookmarks, "ledger": self.ledger, "runs": self.runs})


def _day(value: object) -> bool:
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _state_problem(data: object) -> str | None:
    """What is wrong with a state file, or None."""
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
        return f"is not version {STATE_VERSION} of the brief's state"
    bookmarks, ledger, runs = data.get("bookmarks"), data.get("ledger"), data.get("runs")
    if not isinstance(bookmarks, dict) or not all(k in SOURCES and parse_time(v) is not None for k, v in bookmarks.items()):
        return "has bookmarks that are not a time per source"
    if not isinstance(ledger, dict) or not all(k in SOURCES and isinstance(v, dict) for k, v in ledger.items()):
        return "has a ledger that is not a table per source"
    for entries in ledger.values():
        for ident, entry in entries.items():
            if not isinstance(entry, dict) or not isinstance(entry.get("status"), str) or not isinstance(ident, str):
                return "has a ledger entry without a status"
            if not _day(entry.get("first")) or not _day(entry.get("date")):
                return "has a ledger entry without its dates"
    if not isinstance(runs, dict) or not all(
        _day(k) and isinstance(v, dict) and v.get("status") in RUN_STATUSES for k, v in runs.items()
    ):
        return "has run records that are not a status per date"
    if not all(isinstance(r.get("message_id"), int) for r in runs.values() if r["status"] in ("sent", "noted")):
        return "has a sent run without its message id"
    return None


# --- deciding ---------------------------------------------------------------------------------------------------------


def decide(reads: Mapping[str, Read], state: State, today: date) -> list[Line]:
    """The lines that items earn, grouped by source.

    An item earns one when it is new, when its status is not the one the last brief gave it (or something happened to it since
    its source's bookmark), or when it waits on the user: that last is "still waiting, day N". What is known, unchanged and not
    waiting earns nothing. By source, and within a source first what waits and is new or changed, then what still waits, then the
    rest, each the most recent first.
    """
    lines = []
    for source, read in reads.items():
        known = state.ledger.get(source, {})
        for item in read.items:
            seen = known.get(item.id)
            if seen is None:
                lines.append(Line(item, "new"))
            elif seen["status"] != item.status or item.fresh:
                lines.append(Line(item, "changed", was=seen["status"]))
            elif item.waiting:
                lines.append(Line(item, "still", day=(today - date.fromisoformat(seen["first"])).days + 1))

    def priority(line: Line) -> tuple[int, int, float]:
        rank = 1 if line.kind == "still" else 0 if line.item.waiting else 2
        return SOURCES.index(line.item.source), rank, -line.item.at.timestamp()

    return sorted(lines, key=priority)


# --- the run ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Context:
    """What a run touches, so that tests never reach gh, omp, Telegram or the clock."""

    spawn: proc.Spawn
    now: Callable[[], datetime]
    api: Callable[[], telegram.Transport]  # the Telegram transport, made when something is sent: the token is read only then
    env: Mapping[str, str]
    gh: str | None
    omp: str | None
    catalog: models.Models
    token: Callable[[str, str], str]  # (gh, account) → that account's token
    out: Callable[[str], None]


def live() -> Context:
    def api() -> telegram.Transport:
        return telegram.http_transport(telegram.read_token(os.environ))

    return Context(
        proc.spawn, lambda: datetime.now(timezone.utc), api, dict(os.environ), agents.GH, models.OMP, models.Models(),
        accounts.token, print,
    )  # fmt: skip


@contextlib.contextmanager
def _exclusive() -> Iterator[None]:
    """One run at a time: two runs would both find the date unsent and both send."""
    import fcntl

    store.ensure_dirs()
    with open(store.STATE / "brief.lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BriefError("another brief run is in progress (it holds brief.lock)") from None
        yield


def channel(ctx: Context) -> tuple[int, telegram.Transport]:
    """The paired chat and the way to reach it. Raises, before anything is sent, when the bot is not paired or has no token."""
    chat = remote.Settings.load(store.STATE / "telegram.json").chat_id
    if chat is None:
        raise BriefError("the Telegram bot is not paired: run `agent-bridge telegram` once and send it the code it prints")
    return chat, ctx.api()


def deliver(api: telegram.Transport, chat: int, message: style.Message) -> int:
    """Send `message` to the chat's main thread (no message_thread_id): the id Telegram gives the message. Raises TelegramError
    when Telegram answers with an error, and whatever the transport raises when it cannot be reached: the caller tells those apart."""
    sent = api("sendMessage", {"chat_id": chat, **message.params()})
    message_id = sent.get("message_id") if isinstance(sent, dict) else None
    if isinstance(message_id, bool) or not isinstance(message_id, int):
        raise telegram.TelegramError("sendMessage", "answered without a message id")
    return message_id


def post(ctx: Context, message: style.Message) -> int:
    chat, api = channel(ctx)
    return deliver(api, chat, message)


def run(ctx: Context, dry_run: bool = False) -> None:
    now = ctx.now()
    try:
        prefs = load_prefs()
        state = State.load(state_path())
    except BriefError as e:
        _refuse(ctx, now, str(e), dry_run)
        raise
    if dry_run:
        _run(ctx, prefs, state, now, True)
        return
    with _exclusive():
        state = State.load(state_path())  # again, now that no other run can change it
        _run(ctx, prefs, state, now, False)


def _refuse(ctx: Context, now: datetime, reason: str, dry_run: bool) -> None:
    """Say, once a day and in Telegram, that the brief cannot run: the job runs unattended, so a log would say it to nobody."""
    ctx.out(f"Brief not sent: {reason}")
    if dry_run:
        return
    day = now.astimezone().date().isoformat()  # preferences that cannot be read do not say which zone the date is in
    try:
        state: State | None = State.load(state_path())
    except BriefError:
        state = None
    seen = state.runs.get(day) if state else None
    if seen and (
        seen["status"] in ("sent", "noted", "sending") or (seen["status"] == "refused" and seen.get("reason") == reason)
    ):
        return  # today's brief was sent (or may have been), or this was said already
    message_id = post(ctx, style.Message.line("problem", "The brief did not run.").add("\n", clean(reason, 600)))
    if state is not None:
        state.runs[day] = {"status": "refused", "reason": reason, "message_id": message_id}
        state.save(state_path())


def _run(ctx: Context, prefs: Prefs, state: State, now: datetime, dry_run: bool) -> None:
    today = now.astimezone(prefs.zone).date()
    day = today.isoformat()
    record = state.runs.get(day) or {}
    if not dry_run and record.get("status") in ("sent", "noted"):
        ctx.out(f"Brief {day}: already sent (message {record['message_id']}); nothing to do.")
        return
    if not dry_run and record.get("status") == "sending":
        _note_maybe_sent(ctx, state, day, now)
        return
    reads, spent = _read_sources(ctx, prefs, state, today, now)
    lines = decide(reads, state, today)
    reading = spent
    plan, spent, why = _plan(ctx, prefs, reads, lines, today, spent)
    since = parse_time(state.bookmarks.get("agents"))
    when = layout.since_words(since.astimezone(prefs.zone).date() if since else None, today)
    checked: set[str] = set()
    while True:
        laid = layout.compose(lines, reads, today, prefs.max_lines, plan, when)
        todo = [line.item for line in laid.shown if line.item.source == "github" and line.item.id not in checked]
        if not todo:
            break
        _recheck(ctx, prefs, reads["github"], todo)  # what a line asserts about a pull request was true a moment ago, not hours
        checked |= {item.id for item in todo}
        lines = decide(reads, state, today)
    how = "by the model" if plan else f"plain, because {why}"
    if dry_run:
        _preview(ctx, prefs, reads, laid, spent, (how, spent - reading), record)
        return
    _send(ctx, state, day, now, laid, lines, reads, spent, how)


def _read_sources(ctx: Context, prefs: Prefs, state: State, today: date, now: datetime) -> tuple[dict[str, Read], float]:
    reads: dict[str, Read] = {}
    spent = 0.0
    model: tuple[str | None, str | None] | str | None = (
        None  # resolved when the first omp read needs it; a str is why it cannot be
    )
    for source, settings in prefs.sources.items():
        if source == "github":
            reads[source] = sources.read_github(ctx.spawn, ctx.gh, ctx.env, settings["accounts"], ctx.token)
        elif source == "agents":
            reads[source] = sources.read_agents(now, parse_time(state.bookmarks.get("agents")))
        else:
            if model is None:
                try:
                    model = ctx.catalog.resolve("omp", prefs.model, None)
                except (ValueError, RuntimeError) as e:
                    model = f"the model {prefs.model!r} cannot be used: {clean(e, 160)}"
            if isinstance(model, str):
                reads[source] = Read(failure=model)
                continue
            prompt = (
                sources.slack_prompt(today, prefs.zone.key, settings["lookback_days"])
                if source == "slack"
                else sources.linear_prompt(today, prefs.zone.key)
            )
            try:
                reads[source] = sources.read_omp(
                    ctx.spawn, ctx.omp, ctx.env, source=source, server=settings["mcp_server"], prompt=prompt,
                    model=model[0], thinking=model[1], budget=prefs.max_cost - spent,
                )  # fmt: skip
            except SourceError as e:
                reads[source] = Read([], str(e), e.cost)
            spent += reads[source].cost
    return reads, spent


def _plan(
    ctx: Context, prefs: Prefs, reads: Mapping[str, Read], lines: list[Line], today: date, spent: float
) -> tuple[layout.Plan | None, float, str]:
    """The model's layout of `lines`: (its plan, what has been spent, ""), or (None, what has been spent, why there is none).

    One omp run with no tool at all, under what the reads left of `max_cost`. It never raises and never holds the brief back:
    no omp, a model that cannot be used, a spent budget, a failed run, an answer `parse_plan` does not accept, each is a plainer
    brief (the same sections ranked by the rules `decide` has always used, without the standfirst) and its reason in the log.
    """
    if not any(line.item.source in layout.REFS for line in lines):
        return None, spent, "there is nothing to choose among"
    moved = layout.moved_room(prefs.max_lines, sum(1 for read in reads.values() if read.failure))
    try:
        model, thinking = ctx.catalog.resolve("omp", prefs.model, None)
    except (ValueError, RuntimeError) as e:
        return None, spent, f"the model {prefs.model!r} cannot be used: {clean(e, 160)}"
    prompt, refs = layout.ask(lines, today, prefs.zone.key, moved)
    try:
        answer, cost = sources.ask_omp(
            ctx.spawn, ctx.omp, ctx.env, prompt=prompt, model=model, thinking=thinking, budget=prefs.max_cost - spent
        )
    except SourceError as e:
        return None, spent + e.cost, str(e)
    try:
        return layout.parse_plan(answer, refs, layout.standfirst_room(today), moved), spent + cost, ""
    except layout.PlanError as e:
        return None, spent + cost, f"its answer was not used: {e}"


def _recheck(ctx: Context, prefs: Prefs, read: Read, items: list[Item]) -> None:
    """Read the pull requests of `items` again and bring `read` up to date: what is not open any more goes, what is open is
    replaced by how it is now, and what could not be read again goes too and is named in `failure` (a pull request nobody can
    vouch for is not asserted; and with a failure the ledger and the bookmark are left as they were)."""
    if not ctx.gh:
        return
    logins = prefs.sources["github"]["accounts"]
    open_now, closed, unverified = sources.recheck_github(ctx.spawn, ctx.gh, ctx.env, logins, items, ctx.token)
    read.items = [open_now.get(item.id, item) for item in read.items if item.id not in closed and item.id not in unverified]
    if unverified:
        names = ", ".join(sorted(unverified)[:3]) + (f" and {len(unverified) - 3} more" if len(unverified) > 3 else "")
        why = next(iter(unverified.values()))
        read.failure = "; ".join(filter(None, [read.failure, f"{names} left out: could not be read again ({why})"]))


def _preview(
    ctx: Context,
    prefs: Prefs,
    reads: Mapping[str, Read],
    laid: layout.Layout,
    spent: float,
    layout_run: tuple[str, float],
    record: dict,
) -> None:
    ctx.out(laid.message.text)
    ctx.out("---")
    ctx.out("dry run: nothing was sent, and no state was written or changed")
    if record.get("status") in ("sent", "noted"):
        ctx.out(f"(today's brief was already sent, message {record['message_id']}: a real run would do nothing)")
    marks = {True: " [partly unavailable]", False: " [unavailable]"}
    ctx.out(
        "read: " + ", ".join(f"{s} {len(r.items)} item(s)" + (marks[r.partial] if r.failure else "") for s, r in reads.items())
    )
    if refused := [f"{s} {tool}" for s, r in reads.items() for tool in r.refused]:
        ctx.out("read-only gate refused (not a lost read): " + ", ".join(refused))
    if again := [f"{s} ({r.asked_again})" for s, r in reads.items() if r.asked_again]:
        ctx.out("asked again, in the same session: " + ", ".join(again))
    if dropped := [f"{s} {r.dropped}" for s, r in reads.items() if r.dropped]:
        ctx.out("dropped: id not verifiable: " + ", ".join(dropped))
    how, asked = layout_run
    ctx.out(f"layout: {how}" + (f" (the run cost ${asked:.4f})" if asked else ""))
    raw = laid.message.text.encode("utf-16-le")  # entities count UTF-16 code units
    links = [
        f"  {raw[2 * e['offset'] : 2 * (e['offset'] + e['length'])].decode('utf-16-le')} → {e['url']}"
        for e in laid.message.entities
        if e["type"] == "text_link"
    ]
    if links:
        ctx.out("\n".join(["links (the phone shows the words only):", *links]))
    ctx.out(
        f"lines: {laid.message.text.count(chr(10)) + 1} of {prefs.max_lines}; model cost: ${spent:.4f} of ${prefs.max_cost:.2f}"
    )


def _note_maybe_sent(ctx: Context, state: State, day: str, now: datetime) -> None:
    """The record says "sending" and never "sent": the run that wrote it ended before Telegram's answer was kept. The brief
    may be in the chat or not, and Telegram cannot be asked: a short note, not a second brief."""
    note = style.Message.line("problem", "Today's brief may be above: Telegram never confirmed it, so it is not sent twice.")
    message_id = post(ctx, note)
    state.runs[day] = {"status": "noted", "message_id": message_id, "noted": now.isoformat(timespec="seconds")}
    state.save(state_path())
    ctx.out(f"Brief {day}: an earlier run may have sent it; posted a note (message {message_id}) instead of a second brief.")


def _send(
    ctx: Context,
    state: State,
    day: str,
    now: datetime,
    laid: layout.Layout,
    lines: list[Line],
    reads: Mapping[str, Read],
    spent: float,
    how: str,
) -> None:
    chat, api = channel(ctx)  # a bot that is not paired, a token that is missing: nothing is recorded, nothing was sent
    state.runs[day] = {"status": "sending", "started": now.isoformat(timespec="seconds")}
    state.save(state_path())  # before the call: a run that dies in it leaves "sending", which the next run does not repeat
    try:
        message_id = deliver(api, chat, laid.message)
    except telegram.TelegramError as e:
        refused = e.status is not None and 400 <= e.status < 500  # Telegram answered, and said no
        if refused or not e.reached:  # ... or the request never left this Mac (no network): either way nothing was posted
            state.runs[day] = {"status": "failed", "reason": str(e), "started": now.isoformat(timespec="seconds")}
            state.save(state_path())
            if refused:
                raise BriefError(f"Telegram refused the brief ({e}); the next run tries again") from None
            raise BriefError(f"Telegram could not be reached ({e}); nothing was posted and the next run tries again") from None
        raise BriefError(
            f"Telegram did not confirm the brief ({e}): it may or may not be in the chat, so the next run posts a note"
        ) from None
    except Exception as e:
        raise BriefError(f"the brief may or may not be in the chat ({type(e).__name__}: {e}): the next run posts a note") from e
    left_out = {line.item.source for line in lines if line not in laid.shown}
    shown = {(line.item.source, line.item.id) for line in laid.shown}
    for source, read in reads.items():
        known = state.ledger.setdefault(source, {})
        for item in read.items:
            if (source, item.id) in shown:
                known[item.id] = {"status": item.status, "first": known.get(item.id, {}).get("first", day), "date": day}
        if read.failure is not None or read.dropped:
            continue  # what could not be read, or whose id could not be verified, is neither closed nor read: ledger and bookmark stay
        for gone in set(known) - {item.id for item in read.items}:
            del known[gone]  # reported, and not there any more: answered, merged, done
        if read.items and source not in left_out:  # a source with a line cut would lose it for good if its bookmark moved
            newest = max(item.at for item in read.items)
            kept = parse_time(state.bookmarks.get(source))
            state.bookmarks[source] = max(newest, kept or newest).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines_sent = laid.message.text.count("\n") + 1
    state.runs[day] = {
        "status": "sent", "message_id": message_id, "started": state.runs[day]["started"],
        "sent": ctx.now().isoformat(timespec="seconds"), "lines": lines_sent, "cost": round(spent, 4),
        "unavailable": [s for s, r in reads.items() if r.failure and not r.partial],
        "partial": [s for s, r in reads.items() if r.partial],
        "refused": [{"source": s, "tool": tool} for s, r in reads.items() for tool in r.refused],
        "asked_again": [s for s, r in reads.items() if r.asked_again],
        "dropped": {s: r.dropped for s, r in reads.items() if r.dropped},
        "layout": how, "items": list(laid.entries),
    }  # fmt: skip
    for other, record in state.runs.items():
        if other != day:
            record.pop("items", None)  # only the latest brief keeps its full list: what /brief shows is today's
    state.save(state_path())
    ctx.out(f"Brief {day}: sent (message {message_id}), {lines_sent} lines, ${spent:.4f}; layout {how}.")


# --- `/brief`: the full list ------------------------------------------------------------------------------------------


def today_pages(now: datetime | None = None) -> list[style.Message]:
    """`/brief`: today's brief in full, from the run record it left: every item that earned a place, ranked, in messages Telegram
    takes. A day with no brief, or a brief that kept no list (one from before the list existed), says so. BriefError when the
    state cannot be read: the bot says why."""
    now = now or datetime.now(timezone.utc)
    try:
        zone: tzinfo | None = load_prefs().zone
    except BriefError:
        zone = now.astimezone().tzinfo  # preferences that cannot be read do not say which zone today is in (see _refuse)
    today = now.astimezone(zone).date()
    record = State.load(state_path()).runs.get(today.isoformat())
    if not record or record["status"] != "sent":
        return [style.Message.line("brief", "No brief has been sent today.")]
    if "items" not in record:
        return [style.Message.line("brief", "Today's brief did not keep its list.")]
    sent = parse_time(record.get("sent"))
    return layout.pages(record["items"], today, sent.astimezone(zone).strftime("%H:%M") if sent else None)
