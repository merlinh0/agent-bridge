"""What `agents.pr_status` makes of gh's answers. gh is faked: no GitHub, no network."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from agent_bridge import agents

AGENT = {"name": "fix", "cwd": "/work/fix", "branch": "agent/fix"}
LIST_FIELDS = (
    "number,url,title,state,isDraft,statusCheckRollup,isCrossRepository,closedAt,createdAt,"
    "headRefOid,baseRefName,mergeable,mergeStateStatus"
)
SHIPPED_AT = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc).timestamp()
PREVIEW_COMMENT = "<!-- vercel-preview-url -->\n🚀 Preview: https://app-git-agent-fix-acme.vercel.app."


class FakeGh:
    """Stands in for `agents._gh`: the answer whose key is in the command line is returned (an exception is raised)."""

    def __init__(self, answers: dict[str, object]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.accounts: list[str | None] = []

    def __call__(self, cwd: str, *args: str, account: str | None = None) -> str:
        self.calls.append((cwd, args))
        self.accounts.append(account)
        line = " ".join(args)
        for key, answer in self.answers.items():
            if key in line:
                if isinstance(answer, Exception):
                    raise answer
                return answer if isinstance(answer, str) else json.dumps(answer)
        raise AssertionError(f"unexpected gh call: {line}")


@pytest.fixture
def gh(monkeypatch):
    def install(answers: dict[str, object]) -> FakeGh:
        fake = FakeGh(answers)
        monkeypatch.setattr(agents, "_gh", fake)
        return fake

    return install


def row(**fields) -> dict:
    return {
        "number": 7,
        "url": "https://github.com/acme/app/pull/7",
        "title": "feat: add export",
        "state": "OPEN",
        "isDraft": True,
        "statusCheckRollup": [],
        "isCrossRepository": False,
        "createdAt": "2026-12-01T10:00:00Z",
        "closedAt": None,
        "headRefOid": "h1",
        "baseRefName": "main",
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        **fields,
    }


def test_there_is_no_pull_request_until_the_agent_opens_one(gh):
    fake = gh({"pr list": []})

    assert agents.pr_status(AGENT) is None
    assert fake.calls == [
        ("/work/fix", ("pr", "list", "--head", "agent/fix", "--state", "all", "--limit", "10", "--json", LIST_FIELDS))
    ]


def test_a_fork_pull_request_from_a_branch_of_the_same_name_is_not_the_agents(gh):
    fork = row(number=9, isCrossRepository=True, createdAt="2026-12-05T10:00:00Z")
    gh({"pr list": [fork, row(number=7)], "pulls/7/comments": [[]], "issues/7/comments": [[]]})
    assert agents.pr_status(AGENT)["number"] == 7  # the fork's is newer, and not the agent's

    gh({"pr list": [fork]})
    assert agents.pr_status(AGENT) is None  # only someone else's: the agent has not opened its own


def test_the_newest_pull_request_of_the_branch_is_followed_whatever_order_gh_lists_them_in(gh):
    old = row(number=5, state="MERGED", createdAt="2026-11-01T10:00:00Z", closedAt="2026-11-02T10:00:00Z")
    new = row(number=8, createdAt="2026-12-02T10:00:00Z")
    mid = row(number=7, state="CLOSED", createdAt="2026-11-15T10:00:00Z", closedAt="2026-11-16T10:00:00Z")
    gh({"pr list": [old, new, mid], "pulls/8/comments": [[]], "issues/8/comments": [[]]})

    assert agents.pr_status({**AGENT, "shipped_at": SHIPPED_AT})["number"] == 8


@pytest.mark.parametrize(
    ("state", "closed_at", "its"),
    [
        (
            "MERGED",
            "2026-12-03T11:59:59Z",
            False,
        ),  # closed before the agent was asked to ship: an earlier life of the branch name
        ("CLOSED", "2026-12-01T09:00:00Z", False),
        ("MERGED", "2026-12-03T12:00:01Z", True),  # closed after: the agent's own
        ("CLOSED", "2026-12-04T09:00:00Z", True),
        ("MERGED", None, True),  # nothing to judge by: it counts
        ("MERGED", "not a time", True),
    ],
)
def test_a_pull_request_that_closed_before_the_agent_was_asked_to_ship_is_not_its_own_yet(gh, state, closed_at, its):
    gh({"pr list": [row(state=state, closedAt=closed_at)]})

    pr = agents.pr_status({**AGENT, "shipped_at": SHIPPED_AT})

    assert (pr is not None) is its


def test_an_open_pull_request_counts_whenever_it_was_opened_and_the_time_of_shipping_is_optional(gh):
    gh({"pr list": [row(createdAt="2026-11-01T10:00:00Z")], "pulls/7/comments": [[]], "issues/7/comments": [[]]})
    assert agents.pr_status({**AGENT, "shipped_at": SHIPPED_AT})["number"] == 7

    gh({"pr list": [row(state="MERGED", closedAt="2026-11-02T10:00:00Z")]})
    assert agents.pr_status(AGENT)["state"] == "merged"  # an agent never asked to ship: nothing to compare with


def test_an_open_pull_request_reports_its_checks_bugbots_comments_and_the_preview(gh):
    rollup = [
        {
            "__typename": "CheckRun",
            "name": "lint",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "detailsUrl": "https://ci/lint",
        },
        {
            "__typename": "CheckRun",
            "name": "tests",
            "status": "COMPLETED",
            "conclusion": "FAILURE",
            "detailsUrl": "https://ci/tests",
        },
        {"__typename": "CheckRun", "name": "e2e", "status": "IN_PROGRESS", "conclusion": "", "detailsUrl": "https://ci/e2e"},
        {"__typename": "CheckRun", "name": "docs", "status": "COMPLETED", "conclusion": "SKIPPED", "detailsUrl": None},
        {
            "__typename": "CheckRun",
            "name": "slow",
            "status": "COMPLETED",
            "conclusion": "TIMED_OUT",
            "detailsUrl": "https://ci/slow",
        },
        {"__typename": "StatusContext", "context": "deploy", "state": "ERROR", "targetUrl": "https://deploy/1"},
        {"__typename": "StatusContext", "context": "legacy", "state": "PENDING", "targetUrl": None},
        {"__typename": "StatusContext", "context": "ok", "state": "SUCCESS", "targetUrl": "https://ok"},
    ]
    bugbot = {"login": "cursor[bot]"}
    # Naboo's AI Review, as it comments on naboo-team/naboo (PR #28226).
    AI_REVIEW_BODY = '<!-- ai-review: {"title":"Wrong read","severity":"warning","category":"bug"} -->\n### Wrong read'
    review_pages = [
        [
            {
                "id": 11,
                "user": bugbot,
                "path": "src/a.py",
                "line": 12,
                "original_line": 10,
                "body": "Bug A",
                "html_url": "https://x/11",
            },
            {
                "id": 12,
                "user": {"login": "alice"},
                "path": "src/a.py",
                "line": 3,
                "body": "Looks odd",
                "html_url": "https://x/12",
            },
        ],
        [
            {
                "id": 13,
                "user": bugbot,
                "path": "src/b.py",
                "line": None,
                "original_line": 40,
                "body": "Bug B",
                "html_url": "https://x/13",
            },
            {
                "id": 14,
                "user": {"login": "naboo-ai-reviews[bot]"},
                "path": "src/c.py",
                "line": 5,
                "body": AI_REVIEW_BODY,
                "html_url": "https://x/14",
            },
        ],
    ]
    issue_comments = [
        {"id": 1, "user": {"login": "mallory"}, "body": "<!-- vercel-preview-url -->\nhttps://evil.example"},
        {"id": 2, "user": {"login": "github-actions[bot]"}, "body": PREVIEW_COMMENT},
        {"id": 3, "user": {"login": "alice"}, "body": "nice"},
    ]
    fake = gh(
        {"pr list": [row(statusCheckRollup=rollup)], "pulls/7/comments": review_pages, "issues/7/comments": [issue_comments]}
    )

    pr = agents.pr_status(AGENT)

    assert pr == {
        "number": 7,
        "url": "https://github.com/acme/app/pull/7",
        "title": "feat: add export",
        "state": "open",
        "closed_at": None,
        "draft": True,
        "checks": [
            {"name": "lint", "state": "success", "url": "https://ci/lint"},
            {"name": "tests", "state": "failure", "url": "https://ci/tests"},
            {"name": "e2e", "state": "pending", "url": "https://ci/e2e"},
            {"name": "docs", "state": "success", "url": None},
            {"name": "slow", "state": "failure", "url": "https://ci/slow"},
            {"name": "deploy", "state": "failure", "url": "https://deploy/1"},
            {"name": "legacy", "state": "pending", "url": None},
            {"name": "ok", "state": "success", "url": "https://ok"},
        ],
        "preview": "https://app-git-agent-fix-acme.vercel.app",
        "comments": [
            {
                "id": 11,
                "path": "src/a.py",
                "line": 12,
                "body": "Bug A",
                "url": "https://x/11",
                "reviewer": "Bugbot",
                "severity": None,
            },
            # outdated: its original line
            {
                "id": 13,
                "path": "src/b.py",
                "line": 40,
                "body": "Bug B",
                "url": "https://x/13",
                "reviewer": "Bugbot",
                "severity": None,
            },
            {
                "id": 14,
                "path": "src/c.py",
                "line": 5,
                "body": AI_REVIEW_BODY,
                "url": "https://x/14",
                "reviewer": "AI Review",
                "severity": "warning",
            },
        ],
        "head": "h1",
        "base": "main",
        "base_sha": None,  # read only while the pull request conflicts
        "conflicts": False,
    }
    # Both lists come through gh's own {owner}/{repo}, from the agent's checkout, all pages.
    assert [args for _, args in fake.calls[1:]] == [
        ("api", "--paginate", "--slurp", "repos/{owner}/{repo}/pulls/7/comments?per_page=100"),
        ("api", "--paginate", "--slurp", "repos/{owner}/{repo}/issues/7/comments?per_page=100"),
    ]
    assert {cwd for cwd, _ in fake.calls} == {"/work/fix"}


@pytest.mark.parametrize(
    ("mergeable", "merge_state", "conflicts"),
    [
        ("CONFLICTING", "DIRTY", True),
        ("CONFLICTING", "DRAFT", True),  # a draft that conflicts still conflicts
        ("UNKNOWN", "DIRTY", True),
        ("MERGEABLE", "CLEAN", False),
        ("MERGEABLE", "BEHIND", False),  # behind its base is not a conflict
        ("UNKNOWN", "UNKNOWN", None),  # GitHub is still working it out: not "no conflict"
        (None, None, None),
    ],
)
def test_a_pull_request_conflicts_when_github_says_so_and_unknown_is_not_no(gh, mergeable, merge_state, conflicts):
    gh(
        {
            "pr list": [row(mergeable=mergeable, mergeStateStatus=merge_state)],
            "pulls/7/comments": [[]],
            "issues/7/comments": [[]],
            "git/ref/heads/main": {"object": {"sha": "b2"}},
        }
    )

    pr = agents.pr_status(AGENT)

    assert pr["conflicts"] is conflicts and (pr["head"], pr["base"]) == ("h1", "main")
    assert pr["base_sha"] == ("b2" if conflicts else None)  # where the base is now, asked only when it matters


@pytest.mark.parametrize(
    ("branch", "quoted"),
    [("release/1.2", "release/1.2"), ("feature/a b#c?d%", "feature/a%20b%23c%3Fd%25")],
)
def test_the_base_branch_is_read_from_the_repository_whatever_its_name_says(gh, branch, quoted):
    fake = gh(
        {
            "pr list": [row(mergeable="CONFLICTING", baseRefName=branch)],
            "pulls/7/comments": [[]],
            "issues/7/comments": [[]],
            "git/ref/heads/": {"ref": f"refs/heads/{branch}", "object": {"sha": "b2", "type": "commit"}},
        }
    )

    assert agents.pr_status(AGENT)["base_sha"] == "b2"
    assert fake.calls[-1] == ("/work/fix", ("api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{quoted}"))


def test_a_base_branch_that_cannot_be_read_fails_the_reading_instead_of_naming_another_commit(gh):
    base = {"pr list": [row(mergeable="CONFLICTING")], "pulls/7/comments": [[]], "issues/7/comments": [[]]}
    gh({**base, "git/ref/heads/main": RuntimeError("`gh api …` failed (1): HTTP 404")})
    with pytest.raises(RuntimeError, match="HTTP 404"):
        agents.pr_status(AGENT)

    gh({**base, "git/ref/heads/main": {"object": "nonsense"}})
    with pytest.raises(RuntimeError, match="unexpected answer from gh"):
        agents.pr_status(AGENT)


@pytest.mark.parametrize(
    ("config", "repos"),
    [
        ({}, frozenset()),  # nothing listed: Auto is offered nowhere
        ({"steward_auto": []}, frozenset()),
        ({"steward_auto": ["Merlinh0/Agent-Bridge", "acme/app.v2"]}, frozenset({"merlinh0/agent-bridge", "acme/app.v2"})),
    ],
)
def test_the_repositories_auto_may_act_on_come_from_the_config(state, config, repos):
    (state / "config.json").write_text(json.dumps(config))

    assert agents.steward_repos() == repos


@pytest.mark.parametrize("bad", ["acme/app", ["acme"], ["acme/app/extra"], [1], ["acme/app", ""], {"acme/app": True}])
def test_a_malformed_steward_auto_is_an_error_never_a_repository_left_out(state, bad):
    (state / "config.json").write_text(json.dumps({"steward_auto": bad}))

    with pytest.raises(RuntimeError, match="steward_auto"):
        agents.steward_repos()


def test_the_steward_skill_is_the_one_in_the_agents_checkout(tmp_path):
    agent = {"cwd": str(tmp_path)}
    assert not agents.has_steward_skill(agent)

    (tmp_path / ".claude/skills/steward").mkdir(parents=True)
    (tmp_path / ".claude/skills/steward/SKILL.md").write_text("# steward\n")

    assert agents.has_steward_skill(agent)


def test_the_newest_preview_comment_wins_and_only_the_workflow_may_write_it(gh):
    older = {"user": {"login": "github-actions[bot]"}, "body": "<!-- vercel-preview-url -->\nhttps://old.vercel.app"}
    newer = {"user": {"login": "github-actions[bot]"}, "body": "<!-- vercel-preview-url -->\n[Preview](https://new.vercel.app)"}
    forged = {"user": {"login": "mallory"}, "body": "<!-- vercel-preview-url -->\nhttps://evil.example"}
    gh({"pr list": [row()], "pulls/7/comments": [[]], "issues/7/comments": [[older, newer, forged]]})

    assert agents.pr_status(AGENT)["preview"] == "https://new.vercel.app"

    gh(
        {
            "pr list": [row()],
            "pulls/7/comments": [[]],
            "issues/7/comments": [[forged, {"user": {"login": "github-actions[bot]"}, "body": "no marker https://x.app"}]],
        }
    )

    assert agents.pr_status(AGENT)["preview"] is None


@pytest.mark.parametrize("state", ["MERGED", "CLOSED"])
def test_a_finished_pull_request_costs_a_single_call(gh, state):
    fake = gh({"pr list": [row(state=state, isDraft=False)]})

    pr = agents.pr_status(AGENT)

    assert pr["state"] == state.lower() and pr["draft"] is False and pr["comments"] == [] and pr["preview"] is None
    assert len(fake.calls) == 1


def test_gh_failing_or_answering_nonsense_is_one_readable_error(gh, monkeypatch):
    gh({"pr list": RuntimeError("`gh pr list …` failed (4): gh auth login")})
    with pytest.raises(RuntimeError, match="gh auth login"):
        agents.pr_status(AGENT)

    for nonsense in ("not json", json.dumps([{"number": 7}]), json.dumps({"number": 7})):
        gh({"pr list": nonsense})
        with pytest.raises(RuntimeError, match="unexpected answer from gh"):
            agents.pr_status(AGENT)

    gh({"pr list": [row()], "pulls/7/comments": "[[1]]"})  # a page that is not a list of comments
    with pytest.raises(RuntimeError, match="unexpected answer from gh"):
        agents.pr_status(AGENT)


def test_without_gh_the_error_says_how_to_get_it(monkeypatch):
    monkeypatch.setattr(agents, "GH", None)

    with pytest.raises(RuntimeError, match="gh not found.*gh auth login"):
        agents.pr_status(AGENT)
