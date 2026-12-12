"""How the daily brief reads on a phone, piece by piece: what a model's answer may be, what fits in `max_lines`, and the full list
behind `/brief`. The whole brief, end to end, is in test_brief.py; the snapshots are tests/fixtures/messages/brief_*.txt."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest
from brief_world import NOW, write_prefs

from agent_bridge import brief, style
from agent_bridge import brief_layout as layout
from agent_bridge.brief_sources import Item, Read

DAY = "2026-12-11"
MONDAY = date(2026, 12, 14)
SLACK_ID = "D012AB3CD:1733900000.123456"


def _lines() -> dict[str, layout.Line]:
    """Four items a model sees, by the ids its prompt gives them."""
    at = NOW
    waits = Item(
        "github", "acme/app#1", "Fix login", "yours, CI red", True, at, "https://github.com/acme/app/pull/1", phrase="CI red"
    )
    asked = Item(
        "github", "acme/app#2", "Add export", "review requested", True, at, "https://github.com/acme/app/pull/2", review=True
    )
    moved = Item(
        "github", "acme/app#3", "Docs", "yours, approved", False, at, "https://github.com/acme/app/pull/3", phrase="approved"
    )
    mention = Item("slack", SLACK_ID, "Marc: refund cap", "mention", True, at, "https://acme.slack.com/archives/D1/p1")
    return {
        "G1": layout.Line(waits, "new"),
        "G2": layout.Line(asked, "new"),
        "G3": layout.Line(moved, "new"),
        "S1": layout.Line(mention, "new"),
    }


def plan_text(**changes: object) -> str:
    body = {
        "standfirst": "a red check and a review.",
        "first": "G1",
        "top3": ["G2", "S1"],
        "moved": ["G3"],
        "short": {"G1": "Login"},
    }
    return json.dumps({**body, **changes})


# --- what a model may add, and what it may not ---------------------------------------------------------------------------


def test_an_answer_that_is_exactly_what_was_asked_is_a_plan_in_the_items_own_terms():
    refs = _lines()

    plan = layout.parse_plan(plan_text(short={"G1": "Login fix", "G3": "Docs"}), refs, 70, 5)

    assert plan.standfirst == "a red check and a review." and plan.first == ("github", "acme/app#1")
    assert plan.top == (("github", "acme/app#2"), ("slack", SLACK_ID)) and plan.moved == (("github", "acme/app#3"),)
    assert plan.short == {
        ("github", "acme/app#1"): "Login fix",
        ("github", "acme/app#3"): "Docs",
    }  # the words; links are the items'
    assert layout.parse_plan(f"```json\n{plan_text()}\n```", refs, 70, 5).first == plan.first
    nothing_waits = {k: v for k, v in refs.items() if not v.item.waiting}
    assert layout.parse_plan(plan_text(first=None, top3=[], moved=["G3"], short={}), nothing_waits, 70, 5).first is None


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("not json at all", "not JSON"),
        ("[1]", "exactly standfirst"),
        (json.dumps({"standfirst": "x", "first": None}), "exactly standfirst"),
        (plan_text(extra=1), "exactly standfirst"),
        (plan_text(first="G9"), "'G9', which is not one of the items"),
        (plan_text(first=1), "1, which is not one of the items"),
        (plan_text(first="G3"), "G3, which does not wait"),  # what moved is not what to do first
        (plan_text(first=None), "first is null, and items wait"),
        (plan_text(top3=["G3"]), "G3, which does not wait"),
        (plan_text(moved=["G2"]), "G2, which waits"),  # what waits on the user did not move without them
        (plan_text(top3=["G1"]), "chosen twice"),
        (plan_text(top3=["G2", "S1", "G2"]), "chosen twice"),
        (plan_text(top3=["G2", "S1", "G1", "G3"]), "at most 3 ids"),
        (plan_text(moved=["G3", "G3"]), "chosen twice"),
        (plan_text(standfirst=""), "standfirst is not text"),
        (plan_text(standfirst=7), "standfirst is not text"),
        (plan_text(standfirst="x" * 71), "standfirst has 71 characters, over 70"),
        (plan_text(standfirst="one\ntwo"), "line break"),
        (plan_text(standfirst="☀️ a good day"), "emoji"),
        (plan_text(short={"G9": "x"}), "not one of the items"),
        (plan_text(short=["x"]), "short is not an object"),
        (plan_text(short={"G1": "y" * 71}), "short[G1] has 71 characters, over 70"),
        (plan_text(short={"G1": "see https://evil.example/login"}), "address"),
        (plan_text(short={"G1": "[Login](https://evil.example)"}), "address"),
        (plan_text(short={"G1": "www.evil.example now"}), "address"),
        (plan_text(short={"G1": "docs.evil.example/login"}), "address"),
        (plan_text(short={"G1": "Login\u202e"}), "hidden character"),
        (plan_text(short={"G1": "🔥 Login"}), "emoji"),
        (plan_text(short={"G1": 5}), "short[G1] is not text"),
        (plan_text(standfirst="."), "standfirst has no letter or digit"),
        (plan_text(standfirst=" … "), "standfirst has no letter or digit"),
        (plan_text(short={"G1": "."}), "short[G1] has no letter or digit"),
        (plan_text(short={"G1": "—"}), "short[G1] has no letter or digit"),
        (plan_text(standfirst="verify at secure-login.com"), "address"),
        (plan_text(standfirst="ping @evil_helpdesk"), "address"),
        (plan_text(standfirst="mail help@evil.example"), "address"),
        (plan_text(short={"G1": "Login on secure-login.com"}), "address"),
        (plan_text(short={"G1": "@evil_helpdesk wrote"}), "address"),
        (plan_text(short={"G1": "Fix auth.py race"}), "address"),  # a file name ends like a country's domain: Telegram links it
    ],
)
def test_an_answer_that_is_anything_else_is_not_used_and_says_what_was_wrong(text, why):
    with pytest.raises(layout.PlanError, match=re.escape(why)):
        layout.parse_plan(text, _lines(), 70, 5)


@pytest.mark.parametrize(
    "words", ["mostly reviews, e.g. v1.2 and 3.5 days.", "wait... then U.S. rules", "2 PRs. Check them", "CI red on 1.5k lines"]
)
def test_ordinary_punctuation_is_not_an_address(words):
    assert layout.parse_plan(plan_text(standfirst=words), _lines(), 70, 5).standfirst == words
    assert layout.parse_plan(plan_text(short={"G1": words}), _lines(), 70, 5).short == {("github", "acme/app#1"): words}


# --- how much fits ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("since", "words"),
    [
        (None, "in total"),
        (date(2026, 12, 11), "today"),
        (date(2026, 12, 10), "yesterday"),
        (date(2026, 12, 7), "since Mon"),
        (date(2026, 12, 5), "since Sat"),
        (date(2026, 12, 4), "since Dec 4"),  # a week ago: a weekday would be ambiguous
    ],
)
def test_the_agents_cost_says_since_when_in_the_words_a_person_uses(since, words):
    assert layout.since_words(since, date(2026, 12, 11)) == words


def test_max_lines_counts_every_line_and_a_source_that_failed_always_has_its_line():
    today = date(2026, 12, 11)
    lines = [
        layout.Line(Item("github", f"acme/app#{n}", f"Pull request {n}", "review requested", True, NOW, review=True), "new")
        for n in range(1, 9)
    ]
    reads = {s: Read(failure=f"{s} is down") for s in ("github", "slack", "linear", "agents")}

    tiny = layout.compose(lines, reads, today, 6, None, "yesterday")

    assert tiny.message.text.splitlines() == [
        "☀️ Friday Dec 11",
        "+8 more · /brief",  # every blank line gives way before a source's line does
        "⚠ GitHub could not be read: github is down",
        "⚠ Slack could not be read: slack is down",
        "⚠ Linear could not be read: linear is down",
        "⚠ Agents could not be read: agents is down",
    ]
    assert tiny.shown == () and tiny.hidden == 8
    for room in range(6, 25):
        laid = layout.compose(lines, {"slack": Read(failure="slack is down")}, today, room, None, "yesterday")
        rows = laid.message.text.splitlines()
        assert len(rows) <= room and rows[0] == "☀️ Friday Dec 11" and rows[-1] == "⚠ Slack could not be read: slack is down"
        assert laid.hidden + len(laid.shown) == 8


def test_a_message_never_has_more_links_than_telegram_keeps():
    lines = [
        layout.Line(
            Item("github", f"acme/app#{n}", f"Pull request {n}", "yours", False, NOW, f"https://github.com/acme/app/pull/{n}"),
            "new",
        )
        for n in range(1, 131)
    ]  # 130 lines that moved without the user, and room for all of them: the links past the hundredth would lose theirs, unsaid

    reads = {"github": Read([x.item for x in lines])}

    laid = layout.compose(lines, reads, date(2026, 12, 11), 200, None, "yesterday")

    assert len(laid.message.entities) <= layout.MAX_ENTITIES
    assert len(laid.message.text.splitlines()) > 90 and laid.message.text.splitlines()[-1].startswith("+")
    assert laid.hidden == 130 - len(laid.shown) and laid.hidden > 0  # what did not fit is counted, and in the full list


# --- the full list: /brief ----------------------------------------------------------------------------------------------


def test_brief_says_when_there_is_no_brief_today_or_it_kept_no_list(state):
    write_prefs({"github": True})
    assert [p.text for p in brief.today_pages(NOW)] == ["☀️ No brief has been sent today."]

    brief.State({}, {}, {DAY: {"status": "sent", "message_id": 5}}).save(brief.state_path())  # from before the list existed
    assert [p.text for p in brief.today_pages(NOW)] == ["☀️ Today's brief did not keep its list."]
    brief.State({}, {}, {DAY: {"status": "noted", "message_id": 5}}).save(brief.state_path())
    assert [p.text for p in brief.today_pages(NOW)] == ["☀️ No brief has been sent today."]  # a note is not the brief
    assert [p.text for p in brief.today_pages(NOW.replace(day=14))] == ["☀️ No brief has been sent today."]  # nor is yesterday's

    brief.State({}, {}, {DAY: {"status": "sent", "message_id": 5, "items": []}}).save(brief.state_path())
    assert [p.text for p in brief.today_pages(NOW)] == ["☀️ Friday Dec 11 · nothing to list"]


GOOD = {"waiting": True, "parts": [["a", "https://x.example/", 0], [" b", None, 0], ["c", None, 1]]}
LOST_PART = "a part with no words"
NOT_SHOWN = "a part that is neither plain, bold nor a link"


@pytest.mark.parametrize(
    ("items", "kept", "said"),
    [
        ("x", None, "its list, which is not a list"),
        ([{"waiting": True}], [], "a line that is not a line"),
        ([{"waiting": "yes", "parts": [["a", None, 0]]}], [], "a line that is not a line"),
        ([{"waiting": True, "parts": []}], [], "a line without words"),
        ([{"waiting": True, "parts": [["", None, 0]]}], [], LOST_PART),  # its only part: the line goes with it
        ([{"waiting": True, "parts": [["a", None, 2]]}], [], NOT_SHOWN),
        ([{"waiting": True, "parts": [["a", "https://x.example/", 1]]}], [], NOT_SHOWN),  # bold and a link at once
        ([{"waiting": True, "parts": [["a", 5, 0]]}], [], NOT_SHOWN),
        (
            [GOOD, {"waiting": False, "parts": [["x", None, 0], ["", None, 0], [" y", None, 0]]}],
            [GOOD, {"waiting": False, "parts": [["x", None, 0], [" y", None, 0]]}],
            LOST_PART,
        ),  # one part of one line: only that part is lost
    ],
)
def test_a_part_of_the_list_that_cannot_be_shown_costs_that_part_and_is_said_never_the_state_file(
    state, capsys, items, kept, said
):
    run = {"status": "sent", "message_id": 5, "items": items}
    brief.State({"github": "2026-12-10T18:00:00Z"}, {}, {DAY: run}).save(brief.state_path())

    loaded = brief.State.load(brief.state_path())  # BriefError: the bookkeeping of every brief refused for what /brief shows

    record = loaded.runs[DAY]
    assert record["status"] == "sent" and record["message_id"] == 5 and loaded.bookmarks == {"github": "2026-12-10T18:00:00Z"}
    assert record.get("items") == kept  # None: the record keeps no list at all
    said_in_the_log = capsys.readouterr().err
    assert said in said_in_the_log and DAY in said_in_the_log and "brief-state.json" in said_in_the_log


def test_a_list_that_is_sound_is_kept_as_it_was_and_nothing_is_said(state, capsys):
    brief.State({}, {}, {DAY: {"status": "sent", "message_id": 5, "items": [GOOD]}}).save(brief.state_path())

    assert brief.State.load(brief.state_path()).runs[DAY]["items"] == [GOOD]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("source", ["github", "agents"])
def test_a_title_that_is_only_a_period_still_has_words_and_leaves_a_run_record_that_can_be_read(state, capsys, source):
    github = source == "github"
    only = Item(
        source, "acme/app#9" if github else "fix-cache", ".", "needs you", True, NOW, "https://github.com/acme/app/pull/9" if github else None,
        phrase="" if github else "needs you", review=github,
    )  # fmt: skip

    laid = layout.compose([layout.Line(only, "new")], {source: Read([only])}, date(2026, 12, 11), 15, None, "yesterday")

    (entry,) = laid.entries  # ValueError for a pull request (a link on no words), an empty part for an agent
    assert entry["parts"][0] == (["app#9", "https://github.com/acme/app/pull/9", 0] if github else ["fix-cache", None, 1])
    assert all(part[0] for part in entry["parts"]) and ("app#9" in laid.message.text if github else True)
    brief.State({}, {}, {DAY: {"status": "sent", "message_id": 5, "items": list(laid.entries)}}).save(brief.state_path())
    assert brief.State.load(brief.state_path()).runs[DAY]["items"] == list(laid.entries) and capsys.readouterr().err == ""


def test_the_full_list_is_paged_under_telegrams_limit_with_every_link_where_its_words_are():
    entries = [
        {
            "waiting": n % 3 == 0,
            "parts": [["Pull 🔀 ", None, 0], [f"Title {n} 🚀", f"https://example.com/{n}", 0], [", CI green", None, 0]],
        }
        for n in range(150)
    ]

    pages = layout.pages(entries, date(2026, 12, 11), "08:30")

    assert len(pages) > 1
    assert pages[0].text.splitlines()[0] == "☀️ Friday Dec 11 · 150 items, as read at 08:30"
    urls = []
    for page in pages:
        assert style.utf16(page.text) <= 4096 and len(page.entities) <= layout.MAX_ENTITIES
        assert page.text.splitlines()[-1] not in ("Waiting on you", "Moved without you")  # a heading never ends a page
        assert not page.text.startswith("\n") and not page.text.endswith("\n")
        raw = page.text.encode("utf-16-le")
        for e in page.entities:
            words = raw[2 * e["offset"] : 2 * (e["offset"] + e["length"])].decode("utf-16-le")
            if e["type"] == "text_link":
                n = int(e["url"].rsplit("/", 1)[1])
                assert words == f"Title {n} 🚀"  # the link is on its own words, past any emoji before it
                urls.append(n)
            else:
                assert e["type"] == "bold" and words in ("Waiting on you", "Moved without you")
    expected = [n for n in range(150) if n % 3 == 0] + [n for n in range(150) if n % 3]
    assert urls == expected  # each item once, what waits first, in the order they were ranked
