"""The agent ledger: what is recorded for an agent, how a report counts it, and when the weekly digest is due."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest

from agent_bridge import agents, cli, ledger, store, usage

T0 = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc).timestamp()
MERGED_AT = "2026-12-08T15:00:00Z"


def spend(total: float, entry_id: str, model: str = "big-1", provider: str = "other", **tokens) -> dict:
    usage_ = {"input": 10, "output": 5, "cacheRead": 100, "cacheWrite": 1000, **tokens, "cost": {"total": total}}
    return {
        "type": "message",
        "id": entry_id,
        "message": {"role": "assistant", "provider": provider, "model": model, "usage": usage_},
    }


def write_session(path, *entries: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))


def task(name="fix-cache", **fields) -> dict:
    return {
        "name": name,
        "engine": "omp",
        "repo": "/work/app",
        "cwd": f"/work/{name}",
        "branch": f"agent/{name}",
        "model": "other/big-1",
        "created_at": T0,
        "session_dir": str(store.SESSIONS / name),
        "session_file": None,
        **fields,
    }


def pr(state="merged", title="feat: export", number=7, closed_at=MERGED_AT) -> dict:
    return {
        "number": number,
        "url": f"https://github.com/acme/app/pull/{number}",
        "title": title,
        "state": state,
        "closed_at": None if state == "open" else closed_at,
    }


def agent_with_cost(name="fix-cache", total=1.5) -> dict:
    t = task(name)
    write_session(store.SESSIONS / name / "main.jsonl", spend(total, "a"))
    return t


# ---------------------------------------------------------------- what the session files say


def test_usage_sums_main_session_subagents_and_side_calls_and_counts_a_forked_entry_once(tmp_path):
    main, sub = tmp_path / "main.jsonl", tmp_path / "main" / "sub.jsonl"
    side = {"type": "model_usage", "id": "side", "usage": {"input": 1, "output": 1, "cost": {"total": 0.25}}}
    write_session(main, spend(1.0, "a"), spend(2.0, "b", model="mid-1", provider="acme"), side)
    # The subagent starts with a copy of entry "a" whose cost is zeroed: it must not count twice, nor hide the cost.
    write_session(sub, spend(0.0, "a"), spend(0.5, "c"))

    total = usage.read(usage.files(None, str(main)))

    assert total.cost_usd == pytest.approx(3.75)
    assert total.tokens == {"input": 10 * 3 + 1, "output": 5 * 3 + 1, "cache_read": 300, "cache_write": 3000}
    assert total.models == ["acme/mid-1", "other/big-1"]


def test_usage_since_counts_what_was_recorded_after_it_each_entry_by_its_own_time(tmp_path):
    main, sub = tmp_path / "main.jsonl", tmp_path / "main" / "sub.jsonl"
    side = {"type": "model_usage", "id": "side", "timestamp": "2026-12-10T10:00:01.000Z", "usage": {"cost": {"total": 0.25}}}
    write_session(
        main,
        spend(1.0, "a") | {"timestamp": "2026-12-09T10:00:00.000Z"},
        spend(2.0, "b") | {"timestamp": "2026-12-10T10:00:00.000Z"},
        side,
        spend(4.0, "untimed"),
    )
    # The subagent repeats entry "a" with its cost zeroed: the entry that carries the cost, and its time, count.
    write_session(
        sub,
        spend(0.0, "a") | {"timestamp": "2026-12-09T10:00:00.000Z"},
        spend(0.5, "c") | {"timestamp": "2026-12-11T09:00:00.000Z"},
    )
    files = usage.files(None, str(main))
    since = datetime(2026, 12, 10, tzinfo=timezone.utc).timestamp()

    assert usage.read(files).cost_usd == pytest.approx(7.75)
    assert usage.read(files, since).cost_usd == pytest.approx(
        2.75
    )  # b, the side call and c; "a" is older, "untimed" cannot be placed
    os.utime(main, (0, 0))  # a transcript nothing was written to since is not even read
    assert usage.read(files, since).cost_usd == pytest.approx(0.5)


def test_an_unreadable_transcript_is_an_error_not_a_smaller_total(tmp_path):
    with pytest.raises(OSError):
        usage.read([tmp_path / "gone.jsonl"])


# ---------------------------------------------------------------- recording


def test_stopping_an_agent_writes_its_line_and_writing_it_again_replaces_it(state):
    t = agent_with_cost(total=1.5)

    first = ledger.record(t, ended=True, pr=pr("merged", "fix(cache): stale key"), now=T0 + 3600)
    write_session(store.SESSIONS / t["name"] / "more.jsonl", spend(0.5, "z"))
    second = ledger.record(t, ended=True, pr=pr("merged", "fix(cache): stale key"), now=T0 + 7200)

    assert ledger.load() == [second]
    assert first["cost_usd"] == pytest.approx(1.5) and second["cost_usd"] == pytest.approx(2.0)
    assert second | {"cost_usd": 0, "recorded_at": 0, "ended_at": 0, "wall_seconds": 0, "tokens": 0} == {
        "name": "fix-cache",
        "repo": "/work/app",
        "branch": "agent/fix-cache",
        "engine": "omp",
        "models": ["other/big-1"],
        "started_at": T0,
        "ended_at": 0,
        "wall_seconds": 0,
        "cost_usd": 0,
        "tokens": 0,
        "outcome": "merged",
        "pr_url": "https://github.com/acme/app/pull/7",
        "pr_number": 7,
        "pr_title": "fix(cache): stale key",
        "pr_closed_at": datetime(2026, 12, 8, 15, tzinfo=timezone.utc).timestamp(),
        "fix": True,
        "shipped_at": None,
        "github_account": None,
        "recorded_at": 0,
    }
    assert second["wall_seconds"] == 7200 and second["tokens"]["cache_write"] == 2000


def test_the_same_name_started_again_is_another_agent(state):
    ledger.record(agent_with_cost("fix-cache"), ended=True, pr=pr("merged"), now=T0 + 60)
    ledger.record({**agent_with_cost("fix-cache"), "created_at": T0 + 999}, ended=True, pr=pr("closed"), now=T0 + 1200)

    assert [e["outcome"] for e in ledger.load()] == ["merged", "closed"]


@pytest.mark.parametrize(
    ("fields", "found", "outcome"),
    [
        ({"shipped_at": T0 + 30}, pr("merged"), "merged"),
        ({"shipped_at": T0 + 30}, pr("closed"), "closed"),
        ({"shipped_at": T0 + 30}, pr("open"), "shipped"),
        ({"shipped_at": T0 + 30}, None, "abandoned"),
        ({"role": "desk", "repo": None, "branch": None}, None, "desk"),
    ],
)
def test_the_outcome_is_the_pull_requests_state(state, monkeypatch, fields, found, outcome):
    monkeypatch.setattr(agents, "pr_status", lambda t: found)  # what gh finds for the agent's branch

    assert ledger.record(task(**fields), ended=True, now=T0 + 60)["outcome"] == outcome


@pytest.mark.parametrize(
    ("title", "fix"),
    [
        ("fix: x", True),
        ("fix(api): x", True),
        ("Fix(api)!: x", True),
        ("feat: fix the thing", False),
        ("fixes #1", False),
        ("", False),
    ],
)
def test_a_fix_is_a_title_that_starts_with_fix(title, fix):
    assert ledger.is_fix(title) is fix


def test_a_pull_request_gh_cannot_read_is_unknown_and_never_overwrites_what_was_known(state, monkeypatch):
    def broken(t):
        raise RuntimeError("gh: no network")

    monkeypatch.setattr(agents, "pr_status", broken)
    t = {**agent_with_cost(), "shipped_at": T0 + 30}

    assert ledger.record(t, ended=True, now=T0 + 60)["outcome"] == "unknown"
    ledger.record(t, ended=True, pr=pr("merged"), now=T0 + 120)
    again = ledger.record(t, ended=True, now=T0 + 180)

    assert again["outcome"] == "merged" and again["pr_number"] == 7


def test_a_live_agent_recorded_on_a_pull_request_change_has_not_ended(state):
    t = agent_with_cost()

    live = ledger.record(t, ended=False, pr=pr("open"), now=T0 + 60)
    assert live["ended_at"] is None and live["wall_seconds"] is None and live["outcome"] == "shipped"

    ledger.record(t, ended=True, pr=pr("open"), now=T0 + 600)
    after = ledger.record(t, ended=False, pr=pr("merged"), now=T0 + 900)  # merged while its tab is closed

    assert after["ended_at"] == T0 + 600 and after["wall_seconds"] == 600 and after["outcome"] == "merged"


def test_claude_code_has_no_cost_data_and_the_ledger_says_so(state):
    entry = ledger.record(task(engine="claude", model="opus", session_dir=None), ended=True, pr=pr("open"), now=T0 + 60)

    assert entry["cost_usd"] is None and entry["tokens"] is None and entry["models"] == ["opus"]


def test_an_adopted_session_is_read_from_its_file_and_its_subagents_directory(state, tmp_path):
    session = tmp_path / "omp" / "s.jsonl"
    write_session(session, spend(1.0, "a"))
    write_session(tmp_path / "omp" / "s" / "sub.jsonl", spend(0.5, "b"))

    entry = ledger.record(task(session_dir=None, session_file=str(session)), ended=True, pr=pr("open"), now=T0 + 60)

    assert entry["cost_usd"] == pytest.approx(1.5)


def test_a_broken_ledger_is_an_error_naming_the_line(state):
    store.LEDGER.write_text('{"name": "a", "started_at": 1.0}\nnot json\n')

    with pytest.raises(ValueError, match=r"ledger.jsonl:2"):
        ledger.load()


# ---------------------------------------------------------------- reading the pull request again


def test_a_forgotten_agents_open_pull_request_is_settled_when_it_merges_and_its_cost_stays(state):
    t = agent_with_cost(total=2.0)
    ledger.record(t, ended=True, pr=pr("open"), now=T0 + 600)
    ledger.record(task("live"), ended=False, pr=pr("open", number=9), now=T0 + 600)  # live: the bot follows it itself
    [line] = ledger.pending(ledger.load())
    assert line["name"] == "fix-cache"

    settled = ledger.settle(line, pr("merged", "fix: stale key"))

    assert ledger.pending(ledger.load()) == []
    assert (settled["outcome"], settled["fix"], settled["cost_usd"], settled["wall_seconds"]) == ("merged", True, 2.0, 600)


def test_settling_with_no_pull_request_found_settles_an_unknown_one_as_abandoned_and_keeps_a_shipped_one(state, monkeypatch):
    monkeypatch.setattr(agents, "pr_status", lambda t: (_ for _ in ()).throw(RuntimeError("down")))
    unknown = ledger.record({**agent_with_cost("a"), "shipped_at": T0 + 30}, ended=True, now=T0 + 60)
    monkeypatch.setattr(agents, "pr_status", lambda t: None)
    shipped = ledger.record(agent_with_cost("b"), ended=True, pr=pr("open"), now=T0 + 60)

    assert ledger.settle(unknown, None)["outcome"] == "abandoned"
    assert ledger.settle(shipped, None)["outcome"] == "shipped"


def test_an_agent_the_bridge_never_shipped_is_not_credited_with_a_pull_request_of_its_branch(state, monkeypatch):
    # gh finds a merged pull request whose head is the agent's branch: a release pull request from `dev` (an adopted session
    # sits on it), or an earlier life of the name agent/<name>. Nothing says it is this agent's work.
    asked = []
    monkeypatch.setattr(agents, "pr_status", lambda t: asked.append(t["name"]) or pr("merged", "chore: release 2.4", number=88))

    unshipped = ledger.record(agent_with_cost("a"), ended=True, now=T0 + 60)
    shipped = ledger.record({**agent_with_cost("b"), "shipped_at": T0 + 30}, ended=True, now=T0 + 60)

    assert (unshipped["outcome"], unshipped["pr_number"], unshipped["pr_url"], unshipped["fix"]) == (
        "abandoned",
        None,
        None,
        False,
    )
    assert (shipped["outcome"], shipped["pr_number"]) == ("merged", 88)  # the one the bridge shipped is still read
    assert asked == ["b"]  # and gh is not even asked about the other
    totals = ledger.totals(ledger.load())
    assert (totals["merged"], totals["abandoned"], totals["cost_per_merged_pr"]) == (
        1,
        1,
        pytest.approx(3.0),
    )  # 1.5 + 1.5 over one


def test_a_line_whose_agent_was_never_shipped_is_read_as_having_no_pull_request(monkeypatch):
    asked = []
    monkeypatch.setattr(agents, "pr_status", lambda t: asked.append(t) or pr("merged"))
    base = {"repo": "/work/app", "branch": "dev", "github_account": None}

    assert ledger.read_pr_of({**base, "shipped_at": None}) is None
    assert ledger.read_pr_of(base) is None  # a line written before shipped_at was kept
    assert asked == []


def test_an_unknown_line_of_an_agent_never_shipped_is_settled_as_abandoned_not_onto_the_branchs_latest_pull_request(
    state, monkeypatch
):
    # The bot settles each stopped agent's unknown line with ledger.settle(entry, ledger.read_pr_of(entry)).
    monkeypatch.setattr(agents, "pr_status", lambda t: pr("merged", "chore: release 2.4", number=88))
    line = {
        **agent_with_cost("a"),
        "outcome": "unknown",
        "ended_at": T0 + 60,
        "shipped_at": None,
        "cost_usd": 1.5,
        "tokens": None,
    }
    store.LEDGER.write_text(json.dumps({**line, "started_at": T0, "pr_url": None, "pr_number": None, "fix": False}) + "\n")
    [entry] = ledger.pending(ledger.load())

    settled = ledger.settle(entry, ledger.read_pr_of(entry))

    assert (settled["outcome"], settled["pr_number"]) == ("abandoned", None) and ledger.pending(ledger.load()) == []


def test_the_pull_request_is_read_where_the_agent_ran(monkeypatch):
    seen = []
    monkeypatch.setattr(agents, "pr_status", lambda t: seen.append(t) or None)
    ledger.read_pr_of({"repo": "/work/app", "branch": "agent/x", "shipped_at": 5.0, "github_account": "me"})

    assert seen == [{"cwd": "/work/app", "branch": "agent/x", "shipped_at": 5.0, "github_account": "me"}]


# ---------------------------------------------------------------- reports


def line(name, outcome="merged", cost=1.0, closed=MERGED_AT, fix=False, ended=T0 + 3600, **fields) -> dict:
    when = datetime.fromisoformat(closed.replace("Z", "+00:00")).timestamp() if closed else None
    return {
        "name": name,
        "repo": "/work/app",
        "started_at": T0,
        "ended_at": ended,
        "wall_seconds": round(ended - T0) if ended else None,
        "cost_usd": cost,
        "models": ["other/big-1"],
        "outcome": outcome,
        "pr_number": 7 if outcome == "merged" else None,
        "pr_title": "fix: x" if fix else "feat: x",
        "pr_closed_at": when if outcome in ("merged", "closed") else None,
        "fix": fix,
        **fields,
    }


def paris(day: str, hour: int = 0) -> float:
    return datetime.fromisoformat(f"{day}T{hour:02d}:00:00").replace(tzinfo=ledger.PARIS).timestamp()


@pytest.mark.parametrize(
    ("closed", "counted"),
    [
        ("2026-11-30T22:59:59Z", False),  # 23:59:59 in Paris on the 30th
        ("2026-11-30T23:00:00Z", True),  # midnight in Paris: [since
        ("2026-12-01T22:59:59Z", True),
        ("2026-12-01T23:00:00Z", False),  # until)
    ],
)
def test_a_day_is_a_day_in_paris_and_the_window_is_since_included_until_excluded(closed, counted):
    chosen = ledger.select([line("a", closed=closed)], ledger.parse_day("2026-12-01"), ledger.parse_day("2026-12-02"))

    assert bool(chosen) is counted


def test_an_agent_is_counted_when_its_pull_request_merged_not_when_it_was_stopped():
    merged_early = line("a", closed="2026-12-02T10:00:00Z", ended=paris("2026-12-20", 9))
    abandoned = line("b", outcome="abandoned", closed=None, ended=paris("2026-12-20", 9))

    chosen = ledger.select([merged_early, abandoned], paris("2026-12-02"), paris("2026-12-03"))

    assert [e["name"] for e in chosen] == ["a"]


def test_totals_spread_all_spend_over_the_merged_pull_requests_and_count_the_unpriced():
    entries = [
        line("a", cost=1.0, fix=True),
        line("b", cost=3.0),
        line("c", outcome="abandoned", cost=2.0, closed=None),
        line("d", outcome="closed", cost=0.5),
        line("claude", outcome="shipped", cost=None, closed=None),
    ]

    t = ledger.totals(entries)

    assert t["cost_usd"] == 6.5 and t["uncosted"] == 1
    assert t["merged"] == 2 and t["cost_per_merged_pr"] == 3.25
    assert (t["fix"], t["fix_share"], t["abandoned"], t["agents"]) == (1, 0.5, 1, 5)


def test_totals_with_no_merged_pull_request_have_no_cost_per_pr_and_no_fix_share():
    t = ledger.totals([line("a", outcome="abandoned", closed=None)])

    assert t["cost_per_merged_pr"] is None and t["fix_share"] is None


def test_the_ledger_command_prints_agents_merged_prs_and_totals(state, capsys):
    ledger.record(agent_with_cost("fix-cache", 1.5), ended=True, pr=pr("merged", "fix: stale key"), now=T0 + 5400)
    ledger.record(agent_with_cost("old", 9.0), ended=True, pr=pr("merged", number=3, closed_at="2026-11-02T10:00:00Z"), now=T0)

    cli.main(["ledger", "--since", "2026-12-01"])
    out = capsys.readouterr().out

    assert "| fix-cache | app | merged | #7 | $1.50 | 1h30 | other/big-1 |" in out
    assert "| #7 | fix: stale key | fix-cache | $1.50 | 1h30 |" in out
    assert "old" not in out
    assert "- merged pull requests: 1, cost per merged PR $1.50" in out
    assert "- fix share of merged: 100% (1 of 1)" in out and "- agents abandoned: 0" in out


def test_the_ledger_command_prints_json_and_says_when_it_is_empty(state, capsys):
    cli.main(["ledger", "--since", "2026-12-01"])
    assert "No agent recorded in this period." in capsys.readouterr().out

    ledger.record(agent_with_cost(), ended=True, pr=pr("merged"), now=T0 + 60)
    cli.main(["ledger", "--format", "json", "--until", "2027-01-01"])
    data = json.loads(capsys.readouterr().out)
    assert data["totals"]["merged"] == 1 and data["agents"][0]["name"] == "fix-cache"


def test_the_ledger_command_refuses_a_day_that_is_not_one(state):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        ledger.parse_day("12/01/2026")


# ---------------------------------------------------------------- the weekly digest


def test_the_digest_is_due_from_monday_nine_paris_until_it_is_posted_that_week():
    week = "2026-W51"
    assert ledger.digest_due(paris("2026-12-14", 8), "2026-W50") is None  # Monday, before 09:00
    assert ledger.digest_due(paris("2026-12-14", 9), "2026-W50") == week
    assert ledger.digest_due(paris("2026-12-16", 15), "2026-W50") == week  # the bot was down on Monday
    assert ledger.digest_due(paris("2026-12-16", 15), week) is None  # already posted
    assert ledger.digest_due(paris("2026-12-21", 9), week) == "2026-W52"


def test_the_week_key_follows_the_iso_year():
    assert ledger.week_key(paris("2026-12-28", 10)) == "2026-W53"
    assert ledger.week_key(paris("2027-01-03", 10)) == "2026-W53"
    assert ledger.week_key(paris("2027-01-04", 10)) == "2027-W01"


def test_the_digest_reports_last_week_against_the_one_before():
    in_week = lambda day: f"2026-12-{day:02d}T10:00:00Z"
    entries = [
        line("a", cost=2.0, fix=True, closed=in_week(8)),
        line("b", cost=4.0, closed=in_week(9)),
        line("c", outcome="abandoned", cost=6.0, closed=None, ended=paris("2026-12-10", 12)),
        line("d", cost=1.0, closed=in_week(2)),  # the week before
        line("e", cost=9.0, closed=in_week(14)),  # this week: not counted yet
    ]

    text = ledger.digest(entries, paris("2026-12-14", 9), ["fix-cache", "desk"])

    assert text.splitlines() == [
        "🤖 Week 2026-W50 (07 Dec to 13 Dec)",
        "Merged PRs: 2 (week before: 1)",
        "Cost per merged PR: $6.00 (week before: $1.00)",
        "Fix share of merged: 50% (1 of 2) (week before: 0%)",
        "Spend: $12.00 over 3 agents, 1 abandoned",
        "Costliest agents:",
        "  1. c $6.00 (abandoned)",
        "  2. b $4.00 (merged)",
        "  3. a $2.00 (merged)",
        "Waiting on you: fix-cache, desk",
    ]


def test_a_quiet_week_still_gets_a_short_honest_digest():
    lines = ledger.digest([], paris("2026-12-14", 9), []).splitlines()

    assert 6 <= len(lines) <= 10
    assert "Cost per merged PR: n/a (week before: n/a)" in lines and "Waiting on you: nothing" in lines


def test_the_digest_line_says_the_week_in_one_sentence_and_who_waits():
    in_week = lambda day: f"2026-12-{day:02d}T10:00:00Z"
    entries = [
        line("a", cost=2.0, closed=in_week(8)),
        line("b", cost=4.5, closed=in_week(9)),
        line("e", cost=9.0, closed=in_week(14)),
    ]
    now = paris("2026-12-14", 9)

    assert ledger.digest_line(entries, now, 0) == "Last week: 2 PRs merged, $6.50 spent"
    assert ledger.digest_line(entries, now, 1) == "Last week: 2 PRs merged, $6.50 spent; 1 agent waits for you"
    assert ledger.digest_line(entries[:1], now, 3) == "Last week: 1 PR merged, $2.00 spent; 3 agents wait for you"


def test_a_quiet_week_and_a_week_with_nothing_merged_say_so_and_no_cost_means_no_spend():
    now = paris("2026-12-14", 9)
    abandoned = line("c", outcome="abandoned", cost=3.1, closed=None, ended=paris("2026-12-10", 12))
    unpriced = line("d", outcome="abandoned", cost=None, closed=None, ended=paris("2026-12-10", 12))

    assert ledger.digest_line([], now, 0) == "Last week: no agent ran"
    assert ledger.digest_line([abandoned], now, 0) == "Last week: no PR merged, $3.10 spent"
    assert ledger.digest_line([unpriced], now, 0) == "Last week: no PR merged"


def test_the_week_a_digest_was_posted_under_gives_back_the_same_week():
    posted = paris("2026-12-14", 9)
    assert ledger.week_start(ledger.week_key(posted)) == posted
    assert ledger.week_start("2026-W53") == paris("2026-12-28", 9)  # a 53-week year
    with pytest.raises(ValueError):
        ledger.week_start("2026-W54")
