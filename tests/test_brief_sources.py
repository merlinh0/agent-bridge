"""What the brief reads: pull requests from gh, Slack and Linear from a read-only omp run, the agents from agent-bridge's own state."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from brief_world import GH, LINEAR_URL, NOW, OMP, World, item, pr, refusal
from conftest import say

from agent_bridge import agents, proc, server, store, tern
from agent_bridge import brief_sources as sources

LOGINS = ("merlin-naboo", "sashabriffaux-png", "merlinh0")
SLACK_ID = "D012AB3CD:1733900000.123456"


def read(world: World, logins=LOGINS) -> sources.Read:
    return sources.read_github(world, GH, {}, logins, world.token)


def asked(world: World, *nodes: dict, account: str = "merlin-naboo") -> None:
    world.search[(account, "review-requested")] = [list(nodes)]


def mine(world: World, *nodes: dict, account: str = "merlinh0") -> None:
    world.search[(account, "author")] = [list(nodes)]


# --- GitHub ------------------------------------------------------------------------------------------------------------


def test_a_pull_request_is_the_users_when_they_wrote_it_or_are_asked_to_review_it_by_name():
    world = World()
    mine(world, pr(1), pr(2, author="someone-else"))  # a search that returned another author's: not theirs
    asked(world, pr(3, author="claire", asked=["Merlin-Naboo"]), pr(4, author="claire", teams=["reviewers"]))

    done = read(world)

    assert done.failure is None
    assert {i.id: (i.status, i.waiting) for i in done.items} == {
        "acme/app#1": ("yours, CI green", False),
        "acme/app#3": ("review requested, CI green", True),  # logins are not case-sensitive; a team's request names nobody
    }


def test_what_waits_on_the_user_is_a_review_asked_of_them_or_red_ci_on_their_own_pull_request():
    world = World()
    mine(
        world,
        pr(1, ci="FAILURE", failed=["lint"]),
        pr(2, ci="PENDING"),
        pr(3, decision="CHANGES_REQUESTED"),
        pr(4, ci=None, draft=True),
    )
    asked(world, pr(5, author="claire", asked=["merlin-naboo"], ci="FAILURE", failed=["lint"]))

    statuses = {i.id: (i.status, i.waiting) for i in read(world).items}

    assert statuses == {
        "acme/app#1": ("yours, CI red: lint", True),
        "acme/app#2": ("yours, CI pending", False),
        "acme/app#3": ("yours, CI green, changes requested", False),
        "acme/app#4": ("yours, draft", False),  # no checks at all: nothing is said about CI
        "acme/app#5": ("review requested, CI red: lint", True),
    }


def test_red_ci_lists_each_failing_check_once_three_at_most_and_the_rollup_alone_can_turn_it_red():
    world = World()
    mine(world, pr(1, ci="FAILURE", failed=["a", "b", "a", "c", "d", "e"]), pr(2, ci="ERROR"))

    statuses = {i.id: i.status for i in read(world).items}

    assert statuses == {"acme/app#1": "yours, CI red: a, b, c +2", "acme/app#2": "yours, CI red"}


def test_a_pull_request_is_said_with_one_status_phrase_and_the_first_name_of_whoever_wrote_it():
    world = World()
    mine(
        world,
        pr(1, ci="FAILURE", failed=["lint", "e2e"], decision="APPROVED"),  # red outweighs what a reviewer decided
        pr(2, decision="CHANGES_REQUESTED"),
        pr(3, decision="APPROVED"),
        pr(4, draft=True),
        pr(5, ci="PENDING"),
        pr(6, ci=None),  # no checks at all: nothing is said about CI
        pr(7),
    )
    asked(
        world,
        pr(8, author="claire", name="Claire Martin", asked=["merlin-naboo"]),
        pr(9, author="renovate[bot]", asked=["merlin-naboo"], ci="FAILURE", failed=["lint"]),  # a bot has no name
        pr(10, author="zoe", name="  Zoé  de Nantes", asked=["merlin-naboo"]),
        pr(11, author="rocket", name="🚀 team", asked=["merlin-naboo"]),  # no first name in that
    )

    said = {i.id: (i.phrase, i.who, i.review) for i in read(world).items}

    assert said == {
        "acme/app#1": ("CI red: lint, e2e", "", False),
        "acme/app#2": ("changes requested", "", False),
        "acme/app#3": ("approved", "", False),
        "acme/app#4": ("draft", "", False),
        "acme/app#5": ("CI running", "", False),
        "acme/app#6": ("", "", False),
        "acme/app#7": ("CI green", "", False),
        "acme/app#8": ("review asked, CI green", "Claire", True),
        "acme/app#9": ("review asked, CI red: lint", "", True),
        "acme/app#10": ("review asked, CI green", "Zoé", True),
        "acme/app#11": ("review asked, CI green", "", True),
    }  # the status the ledger knows is not any of these words: see the tests above


def test_a_name_a_phone_would_make_tappable_is_not_said_after_by():
    world = World()
    asked(
        world,
        pr(1, author="eve", name="secure-login.com Support", asked=["merlin-naboo"]),  # a stranger chooses their profile name
        pr(2, author="mallory", name="@evil_helpdesk", asked=["merlin-naboo"]),
        pr(3, author="trudy", name="help@evil.example", asked=["merlin-naboo"]),
        pr(4, author="marie", name="Marie-Claire Dupont", asked=["merlin-naboo"]),
    )

    assert {i.id: i.who for i in read(world).items} == {
        "acme/app#1": "",
        "acme/app#2": "",
        "acme/app#3": "",
        "acme/app#4": "Marie-Claire",
    }


def test_the_same_pull_request_seen_by_two_of_the_accounts_is_one_item_with_both_roles():
    world = World()
    node = pr(1, author="merlin-naboo", asked=["sashabriffaux-png"])
    world.search[("merlin-naboo", "author")] = [[node]]
    world.search[("sashabriffaux-png", "review-requested")] = [[node]]

    (only,) = read(world).items

    assert (only.id, only.status, only.waiting, only.via) == (
        "acme/app#1",
        "yours, review requested, CI green",
        True,
        "merlin-naboo",
    )


def test_a_search_is_read_to_its_last_page_and_one_that_never_ends_is_a_failure_not_a_short_list():
    world = World()
    world.search[("merlinh0", "author")] = [[pr(1)], [pr(2)], [pr(3)]]
    assert [i.id for i in read(world).items] == ["acme/app#1", "acme/app#2", "acme/app#3"]

    world.search[("merlinh0", "author")] = [[pr(n)] for n in range(1, 20)]
    done = read(world)
    assert done.failure == "merlinh0: more than 300 pull requests match 'is:pr is:open author:merlinh0': not read"


def test_an_account_that_cannot_be_read_is_named_and_the_others_are_still_read():
    world = World()
    mine(world, pr(1))
    world.gh_failures["sashabriffaux-png"] = "gh: HTTP 401: Bad credentials"
    world.gh_failures["merlin-naboo"] = "no login for merlin-naboo"

    done = read(world)

    assert [i.id for i in done.items] == ["acme/app#1"]
    assert (
        done.failure
        == "merlin-naboo: gh has no login for merlin-naboo; sashabriffaux-png: gh: HTTP 401: Bad credentials (exit 1)"
    )


def test_an_answer_that_is_not_what_graphql_gives_is_a_failure_that_says_so():
    world = World()
    node = pr(1)
    del node["reviewRequests"]
    mine(world, node)

    done = read(world)

    assert done.items == [] and done.failure.startswith("merlinh0: unexpected answer from gh (KeyError: 'reviewRequests')")
    assert sources.read_github(world, None, {}, LOGINS, world.token).failure.startswith("gh not found")


def test_each_account_is_read_with_its_own_token_and_the_token_never_reaches_a_command_line():
    world = World()

    read(world)

    gh_calls = [c for c in world.calls if c[0] == GH]
    assert len(gh_calls) == 6 and not any(
        "tok-" in arg for call in gh_calls for arg in call
    )  # two searches for each of three accounts


def test_a_pull_request_is_read_again_by_the_account_that_saw_it_and_what_is_not_open_is_closed():
    world = World()
    mine(world, pr(1), pr(2), pr(3), pr(4))
    items = read(world).items
    world.nodes.update(
        {"PR_acme/app_2": pr(2, state="CLOSED"), "PR_acme/app_3": None, "PR_acme/app_4": pr(4, ci="FAILURE", failed=["x"])}
    )

    open_now, closed, unverified = sources.recheck_github(world, GH, {}, LOGINS, items, world.token)

    assert set(open_now) == {"acme/app#1", "acme/app#4"} and open_now["acme/app#4"].status == "yours, CI red: x"
    assert closed == {"acme/app#2"} and unverified == {"acme/app#3": "GitHub no longer shows it to merlinh0"}


def test_a_review_that_was_given_since_is_no_longer_a_pull_request_the_user_is_asked_about():
    world = World()
    asked(world, pr(1, author="claire", asked=["merlin-naboo"]))
    items = read(world).items
    world.nodes["PR_acme/app_1"] = pr(1, author="claire", asked=[])  # the request is gone once the review is in

    open_now, closed, unverified = sources.recheck_github(world, GH, {}, LOGINS, items, world.token)

    assert open_now == {} and closed == {"acme/app#1"} and unverified == {}


# --- Slack and Linear, through omp ----------------------------------------------------------------------------------


def read_omp(world: World, **changes):
    args = {
        "source": "slack",
        "server": "slack",
        "prompt": "P",
        "model": "acme/mid-1",
        "thinking": "medium",
        "budget": 0.5,
        **changes,
    }
    return sources.read_omp(world, OMP, {"KEEP": "1", "AGENT_BRIDGE_AGENT": "desk", "AGENT_BRIDGE_CONFIRM_DIR": "/x"}, **args)


def test_the_omp_run_has_no_built_in_tool_one_server_and_a_gate_that_cannot_ask(state):
    world = World()
    world.omp_answers["slack"] = (0, json.dumps([item("slack", SLACK_ID, "Hello", "dm")]), 0.07, True)

    done = read_omp(world)

    (call,) = world.omp_calls
    argv = call["argv"]
    assert argv[:2] == [OMP, "-p"] and argv[-1] == "P"  # print mode, the prompt as the last argument
    assert argv[argv.index("--tools") + 1] == ""  # not one built-in tool
    assert argv[argv.index("--only-mcp") + 1] == "slack"
    assert Path(argv[argv.index("--trusted-extension") + 1]) == server.CONFIRM_GATE  # a gate that fails to load stops omp
    assert "-e" not in argv and "--extension" not in argv and "--hook" not in argv  # which `-e` would not do
    assert argv[argv.index("--approval-mode") + 1] == "write" and "--auto-approve" not in argv
    assert argv[argv.index("--max-cost") + 1] == "0.5000" and argv[argv.index("--model") + 1] == "acme/mid-1"
    assert argv[argv.index("--thinking") + 1] == "medium" and "--no-title" in argv and "--no-context-files" in argv
    assert (
        call["env"]["AGENT_BRIDGE_GATE_MODE"] == "read-only" and call["env"]["PI_AUTO_QA"] == "0" and call["env"]["KEEP"] == "1"
    )
    assert (
        "AGENT_BRIDGE_AGENT" not in call["env"] and "AGENT_BRIDGE_CONFIRM_DIR" not in call["env"]
    )  # nobody to ask, no request file
    assert "autoqa: false" in call["overlay"]
    assert call["cwd_existed"] and not Path(call["cwd"]).exists()  # its own directory, and what Slack said is not kept
    assert [i.id for i in done.items] == [SLACK_ID] and done.cost == 0.07
    assert done.failure is None and done.partial is False  # every call worked: nothing to say


def test_the_model_flags_are_left_out_when_the_preferences_name_no_model(state):
    world = World()

    read_omp(world, model=None, thinking=None)

    assert "--model" not in world.omp_calls[0]["argv"] and "--thinking" not in world.omp_calls[0]["argv"]


def ask(world: World, **changes):
    args = {"prompt": "P", "model": "acme/small-1", "thinking": "low", "budget": 0.4, **changes}
    return sources.ask_omp(world, OMP, {"KEEP": "1", "AGENT_BRIDGE_AGENT": "desk", "AGENT_BRIDGE_CONFIRM_DIR": "/x"}, **args)


def test_the_layout_run_has_no_tool_of_any_kind_and_says_what_it_answered_and_what_it_spent(state):
    world = World()
    world.synthesis = (0, '{"ok": true}', 0.03)

    answer, cost = ask(world)

    (call,) = world.synthesis_calls
    argv = call["argv"]
    assert (answer, cost) == ('{"ok": true}', 0.03) and world.omp_calls == []  # it is not one of the reads
    assert argv[:2] == [OMP, "-p"] and argv[-1] == "P"
    assert "--no-tools" in argv and argv[argv.index("--tools") + 1] == ""  # no built-in, MCP or extension tool, no memory
    assert not {"--only-mcp", "--trusted-extension", "-e", "--extension", "--hook", "--auto-approve"} & set(argv)
    assert argv[argv.index("--max-cost") + 1] == "0.4000" and argv[argv.index("--model") + 1] == "acme/small-1"
    assert argv[argv.index("--thinking") + 1] == "low" and "--no-title" in argv and "--no-context-files" in argv
    assert call["env"]["PI_AUTO_QA"] == "0" and call["env"]["KEEP"] == "1"
    assert "AGENT_BRIDGE_AGENT" not in call["env"] and "AGENT_BRIDGE_CONFIRM_DIR" not in call["env"]
    assert call["cwd"] and not Path(call["cwd"]).exists()  # its own directory, and what the items said is not kept


@pytest.mark.parametrize(
    ("code", "why"), [(3, r"^stopped at its spending cap \(\$0.40\)$"), (1, r"^omp failed: error: it went wrong \(exit 1\)$")]
)
def test_a_layout_run_that_failed_is_a_failure_with_its_reason_and_its_cost(state, code, why):
    world = World()
    world.synthesis = (code, "", 0.04)

    with pytest.raises(sources.SourceError, match=why) as caught:
        ask(world)

    assert caught.value.cost == 0.04  # what it spent is counted whether or not it worked


def test_a_layout_run_without_omp_or_without_budget_is_never_started(state):
    world = World()

    with pytest.raises(sources.SourceError, match="omp not found"):
        sources.ask_omp(world, None, {}, prompt="P", model=None, thinking=None, budget=0.5)
    with pytest.raises(sources.SourceError, match="budget of this run is spent"):
        ask(world, budget=0.0)

    assert world.synthesis_calls == []


@pytest.mark.parametrize(
    ("code", "out", "worked", "why", "runs"),
    [
        (3, "Cost cap reached", True, r"^stopped at its spending cap \(\$0.50\)$", 1),
        (1, "", True, r"^omp failed: error: it went wrong \(exit 1\)$", 1),
        (0, "I could not reach Slack, sorry.", True, "^the answer is not a JSON array, even after asking again$", 2),
        (0, '{"items": []}', True, "^the answer is not a JSON array of at most 100 items, even after asking again$", 2),
        (0, "[]", False, r"^no slack tool call worked \(is its login still valid in omp\?\)$", 1),
        (0, json.dumps([item("slack", SLACK_ID)] * 2), True, r"repeats D012AB3CD.*, even after asking again$", 2),
    ],
)
def test_an_omp_run_that_failed_or_cannot_be_trusted_is_a_failure_with_its_reason_and_its_cost(
    state, code, out, worked, why, runs
):
    world = World()
    world.omp_answers["slack"] = (code, out, 0.04, worked)

    with pytest.raises(sources.SourceError, match=why) as caught:
        read_omp(world)

    assert len(world.omp_calls) == runs  # an answer that cannot be used is asked for once more, never twice
    assert caught.value.cost == pytest.approx(0.04 * runs)  # what it spent is counted whether or not it worked


def test_a_run_where_a_call_failed_is_a_partial_read_that_keeps_what_it_found(state):
    world = World()
    world.omp_answers["slack"] = (0, json.dumps([item("slack", SLACK_ID, "Hello", "dm")]), 0.07, True)
    world.omp_errors["slack"] = [("search_public", "ratelimited")]

    done = read_omp(world)

    assert [i.id for i in done.items] == [SLACK_ID] and done.cost == 0.07  # what it found is real
    assert done.partial is True and done.failure == "1 of 2 slack tool calls failed (search_public: ratelimited)"


def test_an_empty_answer_after_a_failed_call_is_a_partial_read_and_not_nothing(state):
    world = World()
    world.omp_errors["slack"] = [("search_public_and_private", "ratelimited"), ("search_public_and_private", "ratelimited")]

    done = read_omp(world)

    assert done.items == [] and done.partial is True
    assert done.failure == "2 of 3 slack tool calls failed (the first: search_public_and_private: ratelimited)"


def test_a_call_the_read_only_gate_refused_is_recorded_apart_and_is_not_a_lost_read(state):
    world = World()
    world.omp_errors["slack"] = [("whoami", refusal("slack", "whoami"))]

    done = read_omp(world)

    assert done.refused == ["whoami"]  # kept: an attempted write in an unattended run is worth knowing about
    assert done.partial is False and done.failure is None  # but nothing the read looked for is missing


def test_a_refusal_beside_a_call_that_failed_leaves_only_the_failed_call_in_the_failure(state):
    world = World()
    world.omp_errors["slack"] = [("whoami", refusal("slack", "whoami")), ("search_public", "ratelimited")]

    done = read_omp(world)

    assert done.refused == ["whoami"]
    assert done.partial is True and done.failure == "1 of 2 slack tool calls failed (search_public: ratelimited)"


def test_when_only_refused_calls_were_made_nothing_was_read_and_the_gate_is_named(state):
    world = World()
    world.omp_answers["slack"] = (0, "[]", 0.03, False)
    world.omp_errors["slack"] = [("whoami", refusal("slack", "whoami")), ("whoami", refusal("slack", "whoami"))]

    with pytest.raises(sources.SourceError, match=r"^no slack tool call worked: the read-only gate refused whoami$") as caught:
        read_omp(world)

    assert caught.value.cost == 0.03


def test_only_the_gates_own_words_about_that_very_call_are_a_refusal(state):
    world = World()
    world.omp_errors["slack"] = [
        ("search_public", "ratelimited: this run only reads. Nothing was done."),  # a server that quotes the words
        ("search_public", refusal("slack", "send_message")),  # the words, about another call
    ]

    done = read_omp(world)

    assert done.refused == []
    assert done.partial is True and done.failure.startswith(
        "2 of 3 slack tool calls failed (the first: search_public: ratelimited"
    )


def test_the_refusal_words_are_the_ones_the_gate_writes():
    gate = sources.GATE.read_text(encoding="utf-8")

    assert all(words in gate for words in sources.GATE_REFUSALS)  # one side changes, the other must follow
    assert refusal("slack", "whoami") == f"mcp__slack_whoami{sources.GATE_REFUSALS[0]}"


def test_the_prompts_give_the_identity_they_need_without_looking_the_user_up():
    linear = sources.linear_prompt(NOW.date(), "Europe/Paris")
    slack = sources.slack_prompt(NOW.date(), "Europe/Paris", 7)

    assert 'assignee "me"' in linear and "whoami" in linear  # said to be refused, so that it is not tried
    assert "slack_read_user_profile" in slack and "whoami" in slack
    assert "read_file" in slack and "files" in slack  # a brief needs the text of a message, not what it attaches


def test_the_linear_prompt_names_the_fields_the_issue_list_accepts_so_that_the_call_is_not_refused_for_a_wrong_one():
    # Measured on 2026-12-12 with real reads: 4 of 8 ended "partly read" because the model asked list_issues for a field name
    # (the eighth of its `fields`) that the tool does not know. These six are in the tool's enum, and `id` always comes back.
    linear = " ".join(sources.linear_prompt(NOW.date(), "Europe/Paris").split())

    assert 'fields: ["title", "url", "status", "statusType", "labels", "updatedAt"]' in linear
    assert "refuses any other field name" in linear


def test_when_every_call_failed_nothing_was_read_and_the_first_error_is_named(state):
    world = World()
    world.omp_answers["slack"] = (0, "[]", 0.03, False)
    world.omp_errors["slack"] = [("search_public", "invalid_auth")]

    with pytest.raises(sources.SourceError, match=r"^every slack tool call failed \(search_public: invalid_auth\)$") as caught:
        read_omp(world)

    assert caught.value.cost == 0.03


def test_an_answer_that_cannot_be_used_says_which_calls_failed_when_some_did(state):
    world = World()
    world.omp_answers["slack"] = (0, "I could not search Slack.", 0.05, True)  # the model gave up, in prose
    world.omp_errors["slack"] = [("search_public", "ratelimited")]

    with pytest.raises(
        sources.SourceError,
        match=r"^the answer is not a JSON array, even after asking again; 1 of 2 slack tool calls failed \(search_public: ratelimited\)$",
    ):
        read_omp(world)


def test_an_answer_that_cannot_be_used_is_asked_for_once_more_in_the_same_session_with_what_was_wrong(state):
    world = World()
    world.omp_answers["slack"] = [
        (0, "These are the messages that wait for you: …", 0.03, True),
        (0, json.dumps([item("slack", SLACK_ID, "Hello", "dm")]), 0.02, True),
    ]

    done = read_omp(world)

    assert [i.id for i in done.items] == [SLACK_ID] and done.failure is None and done.partial is False
    assert done.cost == pytest.approx(0.05) and done.asked_again == "the answer is not a JSON array"
    first, second = world.omp_calls
    assert "--continue" not in first["argv"] and "--continue" in second["argv"]  # the same session: it keeps what it read
    words = second["argv"][-1]
    assert words.startswith("That answer cannot be used: the answer is not a JSON array.") and "ONLY the JSON array" in words
    assert "Do not call any tool" in words
    # Measured on 2026-12-12 with real Slack answers: asked only to answer again, the model padded 24 message ids with ".000000"
    # (it had no real timestamps for them) and the answer passed. With a way out it said what was missing: a failure, as before.
    assert "do not answer [] and do not guess" in words and "say in one sentence what is missing" in words
    for flag in ("--only-mcp", "--trusted-extension", "--session-dir", "--max-cost", "--approval-mode", "--tools"):
        assert (
            second["argv"][second["argv"].index(flag) + 1] == first["argv"][first["argv"].index(flag) + 1]
        )  # same tools, gate, cap
    assert second["env"]["AGENT_BRIDGE_GATE_MODE"] == "read-only" and "AGENT_BRIDGE_AGENT" not in second["env"]


def test_there_is_no_second_ask_when_no_call_worked_or_the_budget_is_spent(state):
    world = World()
    world.omp_answers["slack"] = (0, "Sorry, nothing.", 0.03, False)  # no call worked: nothing was read to answer from
    with pytest.raises(sources.SourceError, match="^the answer is not a JSON array$"):
        read_omp(world)
    assert len(world.omp_calls) == 1

    spent = World()
    spent.omp_answers["slack"] = (0, "Sorry, nothing.", 0.5, True)  # the first run took the whole cap
    with pytest.raises(sources.SourceError, match="^the answer is not a JSON array$") as caught:
        read_omp(spent)
    assert len(spent.omp_calls) == 1 and caught.value.cost == 0.5


def test_the_second_ask_is_stopped_at_the_cap_like_any_run_and_counts_what_the_session_spent(state):
    world = World()
    world.omp_answers["slack"] = [(0, "Sorry, nothing.", 0.3, True), (3, "Cost cap reached", 0.2, True)]

    with pytest.raises(sources.SourceError, match=r"^stopped at its spending cap \(\$0.50\)$") as caught:
        read_omp(world)

    assert caught.value.cost == pytest.approx(0.5) and "--max-cost" in world.omp_calls[1]["argv"]


def test_an_omp_that_is_not_there_or_has_no_budget_is_never_started(state):
    world = World()

    with pytest.raises(sources.SourceError, match="omp not found"):
        sources.read_omp(world, None, {}, source="slack", server="slack", prompt="P", model=None, thinking=None, budget=0.5)
    with pytest.raises(sources.SourceError, match="budget of this run is spent"):
        read_omp(world, budget=0)

    assert world.calls == []


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (item("slack", SLACK_ID) | {"extra": 1}, "it is not an object with exactly"),
        ({k: v for k, v in item("slack", SLACK_ID).items() if k != "at"}, "it is not an object with exactly"),
        (item("linear", "NAB-1"), "its source is 'linear', not 'slack'"),
        (item("slack", "general"), "'general' is not a slack id"),
        (item("slack", SLACK_ID) | {"waiting_on_user": "yes"}, "waiting_on_user is not true or false"),
        (item("slack", SLACK_ID) | {"title": " "}, "no title or no status"),
        (item("slack", SLACK_ID) | {"at": "2026-12-11T07:12:00"}, "its time is not ISO 8601 with an offset"),
        (item("slack", SLACK_ID) | {"at": 1733900000}, "its time is not ISO 8601 with an offset"),
        (item("slack", SLACK_ID, url="http://acme.slack.com/x"), "its url is not an https link on slack.com"),
        (item("slack", SLACK_ID, url="https://slack.com.evil.example/x"), "its url is not an https link on slack.com"),
        (item("slack", SLACK_ID, url="https://slack.com@evil.example/x"), "its url is not an https link on slack.com"),
        (item("slack", SLACK_ID, url="https://user:pw@acme.slack.com/x"), "its url is not an https link on slack.com"),
        (item("slack", SLACK_ID, url="https://acme.slack.com/a b"), "its url is not an https link on slack.com"),
        (
            item("slack", SLACK_ID, url="https://acme.slack.com/" + "a" * 600),
            "its url is not an https link on slack.com",
        ),  # Telegram's limit
        ("a string", "it is not an object with exactly"),
    ],
)
def test_one_element_that_is_not_what_was_asked_makes_the_whole_answer_unusable(answer, why):
    with pytest.raises(sources.SourceError, match=why):
        sources.parse_answer(json.dumps([item("slack", "C012AB3CD:1733900001.000100"), answer]), "slack")


@pytest.mark.parametrize(
    "ident",
    [
        "C0CMWAL1RV3:1797000379.000000",  # six zeros: a time that was padded, not read (measured on 2026-12-12: the model did it)
        "C0CMWAL1RV3:1797000379",  # no fraction: the tool gave the model a truncated time
        "C0CMWAL1RV3:1797000379.9278",  # four digits
        "C0CMWAL1RV3:1797000379.9278491",  # seven digits
        "C0CMWAL1RV3:17970003799278.491",  # milliseconds, not seconds
        "C0CMWAL1RV3:1797000379.00",
    ],
)
def test_a_slack_item_whose_id_is_not_a_real_message_time_is_dropped_and_counted_never_linked(ident):
    real, also = SLACK_ID, "C012AB3CD:1733900001.000100"  # a fraction of 000100 is a time: only all zeros is not

    items, dropped = sources.parse_answer(json.dumps([item("slack", real), item("slack", ident), item("slack", also)]), "slack")

    assert [i.id for i in items] == [real, also] and dropped == 1


def test_an_item_that_is_malformed_still_makes_the_whole_answer_unusable_beside_a_dropped_one():
    padded = "C0CMWAL1RV3:1797000379.000000"
    with pytest.raises(sources.SourceError, match="item 2 of the answer is not valid: 'general' is not a slack id"):
        sources.parse_answer(json.dumps([item("slack", padded), item("slack", "general")]), "slack")
    with pytest.raises(sources.SourceError, match="item 1 of the answer is not valid: its url is not an https link on slack.com"):
        sources.parse_answer(json.dumps([item("slack", padded, url="https://evil.example/x")]), "slack")  # not excused


def test_a_read_that_dropped_some_items_keeps_the_rest_and_counts_the_others_quietly(state):
    world = World()
    padded = item("slack", "C0CMWAL1RV3:1797000379.000000", "Padded", "mention")
    world.omp_answers["slack"] = (0, json.dumps([item("slack", SLACK_ID, "Hello", "dm"), padded]), 0.04, True)

    done = read_omp(world)

    assert [i.id for i in done.items] == [SLACK_ID] and done.dropped == 1
    assert done.failure is None and done.partial is False and len(world.omp_calls) == 1  # quiet, and not asked again


def test_a_read_whose_every_item_was_dropped_is_unusable_and_is_not_asked_again(state):
    world = World()
    padded = [item("slack", "C0CMWAL1RV3:1797000379.000000"), item("slack", "D012AB3CD:1733900000")]
    world.omp_answers["slack"] = (0, json.dumps(padded), 0.04, True)

    with pytest.raises(sources.SourceError, match=r"^every item of the answer was dropped: id not verifiable$") as caught:
        read_omp(world)

    assert (
        caught.value.cost == 0.04 and len(world.omp_calls) == 1
    )  # the model has no real times to give: asking again cannot help


@pytest.mark.parametrize(
    ("source", "ident", "url"),
    [
        ("slack", SLACK_ID, "https://evil.example\\.slack.com/x"),  # a browser reads \ as /: the host it opens is evil.example
        ("slack", SLACK_ID, "https://evil.example\\@acme.slack.com/x"),
        ("slack", SLACK_ID, "https://acme.slack.com\\evil/x"),
        (
            "slack",
            SLACK_ID,
            "https://acme.slack.com/archives/C1/p1\\..\\x",
        ),  # no link to Slack or Linear holds a backslash at all
        ("slack", SLACK_ID, "https://evil.example%5c.slack.com/x"),  # the same, percent-encoded in the host
        (
            "slack",
            SLACK_ID,
            "https://evil.example\u200b.slack.com/x",
        ),  # a character that draws nothing, which a host parser drops
        ("slack", SLACK_ID, "https://evil.example\u3002slack.com/x"),  # an ideographic full stop, which one reads as a dot
        ("linear", "NAB-12", "https://evil.example\\.linear.app/x"),
    ],
)
def test_a_link_a_browser_would_read_as_another_host_is_refused(source, ident, url):
    with pytest.raises(sources.SourceError, match=f"its url is not an https link on {sources.HOSTS[source]}"):
        sources.parse_answer(json.dumps([item(source, ident, url=url)]), source)


@pytest.mark.parametrize("url", ["https://evil.example\\.slack.com/x", "https://acme.slack.com/a\\b", "https://github.com/a/b\\"])
def test_a_link_with_a_backslash_is_not_a_link_to_put_in_a_message(url):
    assert sources._https(url) is None
    assert sources._https(url.replace("\\", "/")) == url.replace("\\", "/")  # the same address with a slash is one


def test_the_links_the_real_slack_and_linear_give_are_still_accepted():
    for source, ident, url in [
        (
            "slack",
            SLACK_ID,
            "https://welcome-to-naboo.slack.com/archives/C0CN3FS9DFT/p1796900919701579?thread_ts=1796740727.831609&cid=C0CN3FS9DFT",
        ),
        ("slack", SLACK_ID, "https://app.slack.com/client/T0123ABCD/C0123ABCD"),
        ("slack", SLACK_ID, "https://slack.com/app_redirect?channel=C0123ABCD"),
        (
            "linear",
            "EVENT-636",
            "https://linear.app/naboo-team/issue/EVENT-636/one-event-app-data-contract-for-the-app-and-the-pwa",
        ),
    ]:
        (only,), _ = sources.parse_answer(json.dumps([item(source, ident, url=url)]), source)
        assert only.url == url


def test_an_answer_in_a_code_fence_is_read_and_the_text_in_it_is_cleaned():
    text = (
        "```json\n"
        + json.dumps([item("linear", "NAB-12", "Fix\tlogin\n\u200b now", "In  Progress", False, "2026-12-11T08:00:00+01:00")])
        + "\n```"
    )

    (only,), _ = sources.parse_answer(text, "linear")

    assert (only.title, only.status, only.waiting, only.url) == ("Fix login ⟨U+200B⟩ now", "In Progress", False, LINEAR_URL)
    assert only.at == datetime(2026, 12, 11, 7, 0, tzinfo=timezone.utc)  # any offset, kept as UTC
    assert sources.parse_answer("[]", "linear") == ([], 0)


def test_a_slack_status_and_a_linear_state_are_said_in_plain_words():
    def said(source: str, ident: str, status: str) -> str:
        (only,), _ = sources.parse_answer(json.dumps([item(source, ident, status=status)]), source)
        return only.phrase

    assert [said("slack", SLACK_ID, s) for s in ("mention", "dm", "Thread reply")] == [
        "mentioned you",
        "wrote to you",
        "Thread reply",
    ]
    assert [said("linear", "NAB-12", s) for s in ("In Progress", "Blocked", "QA", "Ready for QA")] == [
        "in progress",
        "blocked",
        "QA",  # an acronym keeps its capitals
        "ready for QA",
    ]


def test_the_calls_of_a_server_are_counted_by_how_they_ended(tmp_path):
    (tmp_path / "sub").mkdir()

    def result(tool: str, error: object, said: str | None = None) -> dict:
        message = {"role": "toolResult", "toolName": tool, "isError": error}
        if said is not None:
            message["content"] = [{"type": "text", "text": said}]
        return {"type": "message", "message": message}

    lines = [
        result("mcp__slack_search_public", True, "ratelimited"),  # failed: the search the brief is about
        result("mcp__slack_read_channel", False),  # worked
        result("mcp__linear_whoami", False),  # another server's
        {"type": "message", "message": {"role": "assistant", "content": "mcp__slack_search_public"}},  # a claim is not a call
        result("mcp__my_server_read", False),
        result("mcp__slack_read_thread", None),  # not said either way: neither worked nor failed
        result(
            "mcp__slack_read_file",
            True,
            "Validation failed for tool:\n  - fields/6: bad\u202e value\n\nReceived arguments:\n" + "x" * 300,
        ),
    ]
    (tmp_path / "sub" / "s.jsonl").write_text("".join(json.dumps(e) + "\nnot json\n" for e in lines), encoding="utf-8")

    slack = sources.mcp_calls(tmp_path, "slack")

    assert slack.worked == 1 and [tool for tool, _ in slack.failed] == [
        "search_public",
        "read_file",
    ]  # without the server's prefix
    assert slack.failed[0][1] == "ratelimited"
    reason = slack.failed[1][1]
    assert (
        "\n" not in reason
        and "⟨U+202E⟩" in reason
        and reason.startswith("Validation failed for tool: - fields/6:")
        and len(reason) <= 90
    )
    assert (sources.mcp_calls(tmp_path, "linear").worked, sources.mcp_calls(tmp_path, "linear").failed) == (1, [])
    assert sources.mcp_calls(tmp_path, "My-Server").worked == 1  # omp spells a server's tools in lower case with underscores
    assert sources.mcp_calls(tmp_path, "hubspot") == sources.Calls()


def test_spawn_returns_what_a_command_did_and_never_raises_for_one_that_did_not_run():
    done = proc.spawn(["/bin/sh", "-c", "echo out; echo err >&2; exit 3"])
    assert done == proc.Done(3, "out\n", "err\n")
    assert proc.spawn(["/bin/sh", "-c", "exec sleep 5"], timeout=0.2) == proc.Done(proc.TIMED_OUT, "", "timed out after 0 s")
    assert proc.spawn(["/nonexistent/program"]).code == 127
    assert proc.spawn(["/bin/sh", "-c", "cat; echo end"]).out == "end\n"  # nothing waits on stdin


# --- the user's agents -------------------------------------------------------------------------------------------------


def make_agent(name: str, written: datetime, *messages: tuple[str, str | None, str], **fields) -> dict:
    session_dir = store.SESSIONS / name
    session_dir.mkdir(parents=True)
    agent = {
        "name": name, "engine": "omp", "role": None, "repo": "/r", "cwd": "/r", "branch": f"agent/{name}", "created_at": 1.0,
        "session_dir": str(session_dir), "block": None, "task": f"Do {name}", **fields,
    }  # fmt: skip
    store.save(agent)
    for role, stop, text in messages:
        say(agent, role, stop, text)
    if messages:
        os.utime(session_dir / "session.jsonl", (written.timestamp(), written.timestamp()))
    return agent


def spend(agent: dict, cost: float, at: str, entry_id: str) -> None:
    entry = {
        "type": "message",
        "id": entry_id,
        "timestamp": at,
        "message": {"role": "assistant", "stopReason": "stop", "usage": {"cost": {"total": cost}}},
    }
    with (Path(agent["session_dir"]) / "session.jsonl").open("a") as f:
        f.write(json.dumps(entry) + "\n")


def agent_items(since: datetime | None = None) -> dict[str, sources.Item]:
    done = sources.read_agents(NOW, since)
    assert done.failure is None, done.failure
    return {i.id: i for i in done.items}


def test_an_agent_that_finished_waits_for_the_user_and_says_what_it_did_and_what_it_cost(state, fake_tern):
    agent = make_agent("fix-cache", NOW - timedelta(hours=2))
    spend(agent, 0.40, "2026-12-10T08:00:00Z", "old")
    spend(agent, 0.25, "2026-12-11T05:00:00Z", "new")
    say(agent, "assistant", "stop", "Done.\n\n## Report\nFixed the cache key; 3 files changed.\nMore detail.")
    os.utime(Path(agent["session_dir"]) / "session.jsonl", ((NOW - timedelta(hours=2)).timestamp(),) * 2)
    since = datetime(2026, 12, 11, 0, 0, tzinfo=timezone.utc)

    first, later = agent_items()["fix-cache"], agent_items(since)["fix-cache"]

    assert (first.status, first.waiting, first.fresh, first.phrase) == ("waits for you", True, True, "needs you")
    assert first.cost == pytest.approx(0.65)  # all of it
    assert (later.title, later.fresh) == ("Fixed the cache key; 3 files changed.", True)
    assert later.cost == pytest.approx(0.25)  # since the last brief
    assert agent_items(NOW - timedelta(hours=1))["fix-cache"].fresh is False  # nothing happened since the last brief


def test_an_agent_that_works_does_not_wait_and_one_whose_tab_died_mid_turn_does(state, fake_tern):
    working = make_agent("live", NOW, ("user", None, "go"), ("assistant", "toolUse", "reading"), block=fake_tern.add("omp"))
    dead = make_agent("dead", NOW, ("user", None, "go"), ("assistant", "toolUse", "reading"), block=999)

    items = agent_items()

    assert (items["live"].status, items["live"].waiting) == ("working", False)
    assert (items["dead"].status, items["dead"].waiting) == ("stopped mid-turn", True)
    assert working["name"] and dead["name"]


def test_without_tern_a_turn_that_is_not_finished_is_not_called_working(state, monkeypatch):
    make_agent("a", NOW, ("user", None, "go"), ("assistant", "toolUse", "reading"))
    make_agent("b", NOW, ("assistant", "stop", "Done."))
    monkeypatch.setattr(tern, "scan", lambda: (_ for _ in ()).throw(RuntimeError("Tern is not running")))

    items = agent_items()

    assert items["a"].status == "turn not finished (Tern is not running: not checked)" and items["a"].waiting is False
    assert items["b"].status == "waits for you" and items["b"].waiting is True  # the transcript alone says a turn ended


def test_the_orchestrator_is_not_an_agent_to_report_and_a_desk_agent_that_answered_waits_for_nothing(state, fake_tern):
    make_agent("orchestrator", NOW, ("assistant", "stop", "Hi"), role="orchestrator")
    make_agent("desk", NOW, ("assistant", "stop", "## Report\nThree open tickets."), role="desk", branch=None)

    items = agent_items()

    assert list(items) == ["desk"] and items["desk"].waiting is False and items["desk"].title == "Three open tickets."


def test_a_shipped_agent_says_its_pull_request_and_one_that_is_merged_waits_for_nothing(state, fake_tern, monkeypatch):
    make_agent("red", NOW, ("assistant", "stop", "Done."), shipped_at=1.0)
    make_agent("merged", NOW, ("assistant", "stop", "Done."), shipped_at=1.0)
    make_agent("blind", NOW, ("assistant", "stop", "Done."), shipped_at=1.0)
    check = {"name": "lint", "state": "failure", "url": None}
    prs = {
        "agent/red": {
            "number": 7,
            "url": "https://github.com/a/b/pull/7",
            "state": "open",
            "draft": True,
            "checks": [check],
            "conflicts": True,
        },
        "agent/merged": {
            "number": 8,
            "url": "https://github.com/a/b/pull/8",
            "state": "merged",
            "draft": False,
            "checks": [],
            "conflicts": False,
        },
    }

    def pr_status(t):
        if t["branch"] not in prs:
            raise RuntimeError("gh failed (1): HTTP 502")
        return prs[t["branch"]]

    monkeypatch.setattr(agents, "pr_status", pr_status)

    items = agent_items()

    assert items["red"].status == "waits for you, PR #7 draft, CI red: lint, conflicts" and items["red"].waiting is True
    assert items["red"].url == "https://github.com/a/b/pull/7"
    assert items["red"].phrase == "needs you, draft PR, CI red: lint, conflicts"
    assert items["merged"].status == "waits for you, PR #8 merged" and items["merged"].waiting is False
    assert items["merged"].phrase == "needs you, merged PR"
    assert (
        items["blind"].status == "waits for you, PR not read (gh failed (1): HTTP 502)" and items["blind"].waiting is True
    )  # no claim made
    assert items["blind"].phrase == "needs you, its pull request could not be read"


def test_an_agent_whose_record_cannot_be_read_is_named_and_the_others_are_still_reported(state, fake_tern):
    make_agent("good", NOW, ("assistant", "stop", "Done."))
    store.save({"name": "bad", "created_at": 2.0})  # a record with no engine: an agent-bridge from before, or a hand edit

    done = sources.read_agents(NOW, None)

    assert [i.id for i in done.items] == ["good"] and done.failure == "bad: KeyError: 'engine'"


def test_records_that_cannot_even_be_listed_make_the_whole_source_unavailable_not_empty(state, fake_tern):
    make_agent("good", NOW, ("assistant", "stop", "Done."))
    store.save({"name": "odd", "engine": "omp", "created_at": "yesterday"})  # cannot be sorted with the others

    done = sources.read_agents(NOW, None)

    assert done.items == [] and done.failure.startswith("the agents' records cannot be read (TypeError: ")
