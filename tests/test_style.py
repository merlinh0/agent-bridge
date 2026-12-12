"""The pieces every message is made of (style.py)."""

from __future__ import annotations

import pytest
from snapshot import FIXTURES, contract, render

from agent_bridge import style
from agent_bridge.style import EMOJI, Message, bold, clip, link, pr_label, utf16


def test_the_emoji_set_is_the_nine_the_contract_names_and_each_is_one_character_of_it():
    assert list(EMOJI.values()) == ["✅", "⚠", "🆘", "🔀", "💬", "📋", "🤖", "👉", "☀️"]
    assert len(set(EMOJI.values())) == len(EMOJI)


def test_utf16_counts_what_telegram_counts():
    assert [utf16(s) for s in ("abc", "é", "🔀", "☀️", "a🔀b")] == [3, 1, 2, 2, 4]


@pytest.mark.parametrize(
    ("text", "n", "clipped"),
    [
        ("short", 10, "short"),
        ("exactly ten", 11, "exactly ten"),
        ("one\n\ntwo   three\tfour", 40, "one two three four"),
        ("add a CSV export to the reports page", 25, "add a CSV export to the…"),
        ("antidisestablishmentarianism", 10, "antidises…"),
        ("a, b, c, d, e, f, g, h", 10, "a, b, c…"),
    ],
)
def test_clip_makes_one_line_of_at_most_n_characters_cut_at_a_word_when_one_is_near(text, n, clipped):
    assert clip(text, n) == clipped and len(clipped) <= n


def test_a_link_and_a_bold_name_land_where_their_words_are_even_after_an_astral_emoji():
    m = Message.line("pull_request", bold("fix-cache"), ": opened ", link("Fix the cache", "https://example.com/pull/1"), " now")
    assert m.text == "🔀 fix-cache: opened Fix the cache now"
    assert m.entities == [
        {"type": "bold", "offset": 3, "length": 9},  # the emoji is two UTF-16 code units, then a space
        {"type": "text_link", "offset": 21, "length": 13, "url": "https://example.com/pull/1"},
    ]
    assert render(m.params()) == "🔀 **fix-cache**: opened [Fix the cache](https://example.com/pull/1) now\n"


def test_a_message_appended_to_another_keeps_its_links_in_place():
    first = Message.line("brief", "Brief")
    second = Message.line("pull_request", link("Fix", "https://example.com/1"))
    both = Message().add(first, "\n", second)
    assert render(both.params()) == "☀️ Brief\n🔀 [Fix](https://example.com/1)\n"


def test_params_never_ask_for_a_link_card_and_carry_only_what_there_is():
    plain = Message.line("done", "Finished")
    assert plain.params() == {"text": "✅ Finished", "link_preview_options": {"is_disabled": True}}
    buttons = plain.row({"text": "Report", "callback_data": "report:a"}).params()
    assert buttons["reply_markup"] == {"inline_keyboard": [[{"text": "Report", "callback_data": "report:a"}]]}


def test_words_for_a_link_or_bold_are_required_and_a_kind_must_be_in_the_set():
    with pytest.raises(ValueError):
        link("", "https://example.com")
    with pytest.raises(ValueError):
        bold("")
    with pytest.raises(KeyError):
        Message.line("rocket", "Launched")


@pytest.mark.parametrize(
    ("repo", "number", "title", "label"),
    [
        ("acme/web", 12, "Fix the cache key", "Fix the cache key"),
        ("acme/web", 12, "", "web#12"),
        ("acme/web", 12, None, "web#12"),
        ("acme/web", 12, "   ", "web#12"),
        ("web", 12, None, "web#12"),
        (None, 12, None, "#12"),
        ("acme/web", 12, "x" * 100, "x" * 59 + "…"),
    ],
)
def test_a_pull_request_is_its_title_else_repo_and_number_and_never_the_owner(repo, number, title, label):
    assert pr_label(repo, number, title) == label and "acme/" not in label
    assert len(label) <= style.PR_TITLE_MAX


# ---------------------------------------------------------------- the contract, held against every message snapshot

SNAPSHOTS = sorted(FIXTURES.glob("*.txt"))


def test_every_kind_of_message_the_contract_names_has_a_snapshot():
    names = {path.stem for path in SNAPSHOTS}
    assert names >= {
        "agent_finished",
        "agent_warning",
        "agent_started",
        "pr_opened",
        "pr_ci_red",
        "pr_findings",
        "pr_merged",
        "pr_conflict",
        "steward_escalation",
        "forge_card",
        "desk_confirmation",
        "weekly_digest",
    }


@pytest.mark.parametrize("path", SNAPSHOTS, ids=lambda path: path.stem)
def test_a_message_keeps_the_contract(path):
    assert contract(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("shown", "broken"),
    [
        ("Finished its work.\n", "does not start with one of the nine emoji"),
        ("🟣 PR merged\n", "does not start with one of the nine emoji"),
        ("✅ " + "word " * 20 + "\n", "over 90"),
        ("✅ PR merged: [Fix](https://github.com/acme/web/pull/1) https://github.com/acme/web/pull/1\n", "writes an address out"),
        ("🔀 Opened ⏳ now\n", "uses emoji outside the set: ⏳"),
        ("✅ fix-cache finished its turn\n", "jargon 'finished its turn'"),
        ("⚠ Failed: no transcript yet\n", "jargon 'transcript'"),
        ("🔀 Opened acme/web#12\n", "names a pull request with its owner"),
    ],
)
def test_the_contract_check_catches_what_it_is_there_to_catch(shown, broken):
    assert any(broken in problem for problem in contract(shown))


def test_a_link_and_a_button_may_hold_an_address_and_the_words_before_a_link_are_what_counts_for_the_length():
    shown = (
        "🔀 Draft PR opened: ["
        + "a long title " * 8
        + "](https://github.com/acme/web/pull/1)\nbuttons: [Preview](https://x.example)\n"
    )

    assert contract(shown) == []
