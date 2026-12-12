"""The daily brief's world, faked: gh, omp and launchctl as the job calls them, and what they answer.

No test of the brief reaches GitHub, Slack, Linear, Telegram, launchd or the clock.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from agent_bridge import brief, proc, store

GH, OMP = "/fake/gh", "/fake/omp"
NOW = datetime(2026, 12, 11, 7, 30, tzinfo=timezone.utc)  # 08:30 in Paris on a Friday
CHAT = 100
SLACK_URL = "https://acme.slack.com/archives/D012AB3CD/p1733900000123456"
LINEAR_URL = "https://linear.app/acme/issue/NAB-12/fix-login"


def pr(
    number: int,
    repo: str = "acme/app",
    author: str = "merlinh0",
    name: str | None = None,
    asked: Sequence[str] = (),
    teams: Sequence[str] = (),
    draft: bool = False,
    ci: str | None = "SUCCESS",
    failed: Sequence[str] = (),
    decision: str | None = None,
    state: str = "OPEN",
    updated: str = "2026-12-11T06:00:00Z",
    title: str | None = None,
) -> dict:
    """A pull request as GraphQL gives it (`fragment pr` in brief_sources.py)."""
    contexts = [
        {"__typename": "CheckRun", "name": n, "status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": None} for n in failed
    ]
    contexts.append(
        {"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "SUCCESS", "detailsUrl": None}
    )
    reviewers = [{"requestedReviewer": {"login": login}} for login in asked] + [{"requestedReviewer": {}} for _ in teams]
    return {
        "id": f"PR_{repo}_{number}",
        "number": number,
        "title": title or f"Pull request {number}",
        "url": f"https://github.com/{repo}/pull/{number}",
        "isDraft": draft,
        "state": state,
        "updatedAt": updated,
        "reviewDecision": decision,
        "repository": {"nameWithOwner": repo},
        "author": {"login": author, "name": name},
        "reviewRequests": {"nodes": reviewers},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": ci, "contexts": {"nodes": contexts}} if ci else None}}]},
    }


def item(
    source: str,
    ident: str,
    title: str = "A title",
    status: str = "mention",
    waiting: bool = True,
    at: str = "2026-12-11T06:00:00Z",
    url: str | None = None,
) -> dict:
    """What an omp read is asked to answer with, one element of the JSON array."""
    default = {"slack": SLACK_URL, "linear": LINEAR_URL}.get(source, "https://github.com/x")
    return {
        "source": source,
        "id": ident,
        "title": title,
        "url": url or default,
        "status": status,
        "waiting_on_user": waiting,
        "at": at,
    }


def refusal(server: str, tool: str) -> str:
    """What the read-only gate (confirm_gate.ts) says when it refuses a call: the tool result omp keeps, word for word."""
    return f"mcp__{server}_{tool} could send or change something, and this run only reads. Nothing was done."


class World:
    """gh, omp and launchctl: `world(argv, env=…, timeout=…, cwd=…)` is a `brief_sources.Spawn`."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.omp_calls: list[dict] = []  # {"argv", "env", "cwd", "cwd_existed"}
        self.search: dict[tuple[str, str], list[list[dict]]] = {}  # (account, "author" | "review-requested") → pages of nodes
        self.nodes: dict[
            str, dict | None
        ] = {}  # GraphQL id → what `nodes(ids:)` answers instead (None: GitHub shows it to nobody)
        self.gh_failures: dict[str, str] = {}  # account → what gh says instead of answering
        self.nodes_failure: str | None = None
        # MCP server → (exit code, stdout, USD, a call worked); or a list of them, one per run of that server, the last one staying
        self.omp_answers: dict[str, tuple[int, str, float, bool] | list[tuple[int, str, float, bool]]] = {}
        self.omp_errors: dict[str, list[tuple[str, str]]] = {}  # MCP server → (tool, what it said) of each call that errored
        # What the layout's omp run (no tool at all) answers: (exit code, stdout, USD), or a function of its prompt. It fails by
        # default: a test that is not about the model gets the plain layout.
        self.synthesis: tuple[int, str, float] | Callable[[str], tuple[int, str, float]] = (1, "", 0.0)
        self.synthesis_calls: list[dict] = []  # {"argv", "env", "cwd", "prompt"} of each one

    def token(self, gh: str, account: str) -> str:
        if account in self.gh_failures and self.gh_failures[account].startswith("no login"):
            raise RuntimeError(f"gh has no login for {account}")
        return f"tok-{account}"

    def __call__(
        self, argv: Sequence[str], *, env: Mapping[str, str] | None = None, timeout: float = 60, cwd: Path | str | None = None
    ) -> proc.Done:
        self.calls.append(tuple(argv))
        if argv[0] == GH:
            return self._gh(argv, env or {})
        if argv[0] == OMP:
            return self._omp(argv, env or {}, cwd)
        raise AssertionError(f"unexpected command: {argv}")

    def _gh(self, argv: Sequence[str], env: Mapping[str, str]) -> proc.Done:
        assert argv[1:3] == ["api", "graphql"], argv
        account = env["GH_TOKEN"].removeprefix("tok-")
        if account in self.gh_failures:
            return proc.Done(1, "", self.gh_failures[account])
        fields: dict[str, list[str]] = {}
        for flag, value in zip(argv[3::2], argv[4::2]):
            assert flag == "-f", argv
            key, _, text = value.partition("=")
            fields.setdefault(key, []).append(text)
        if "q" in fields:
            role = "author" if f"author:{account}" in fields["q"][0] else "review-requested"
            pages = self.search.get((account, role), [[]])
            index = int(fields["after"][0].removeprefix("page")) if "after" in fields else 0
            more = index + 1 < len(pages)
            page = {"pageInfo": {"hasNextPage": more, "endCursor": f"page{index + 1}"}, "nodes": pages[index]}
            return proc.Done(0, json.dumps({"data": {"search": page}}), "")
        if self.nodes_failure:
            return proc.Done(1, "", self.nodes_failure)
        found = {node["id"]: node for pages in self.search.values() for page in pages for node in page}
        answers = [
            self.nodes[i] if i in self.nodes else found.get(i) for i in fields["ids[]"]
        ]  # what was found, unless told otherwise
        return proc.Done(0, json.dumps({"data": {"nodes": answers}}), "")

    def _omp(self, argv: Sequence[str], env: Mapping[str, str], cwd: Path | str | None) -> proc.Done:
        sessions = Path(argv[argv.index("--session-dir") + 1])
        if "--only-mcp" not in argv:  # the layout's run: no tool at all
            self.synthesis_calls.append({"argv": list(argv), "env": dict(env), "cwd": cwd, "prompt": argv[-1]})
            code, out, cost = self.synthesis(argv[-1]) if callable(self.synthesis) else self.synthesis
            entry = {"type": "message", "id": "a1", "timestamp": NOW.isoformat()}
            entry["message"] = {"role": "assistant", "usage": {"cost": {"total": cost}}}
            (sessions / "session.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
            return proc.Done(code, out, "" if code == 0 else "error: it went wrong")
        server = argv[argv.index("--only-mcp") + 1]
        overlay = Path(argv[argv.index("--config") + 1]).read_text(encoding="utf-8")  # the run's temporary directory goes away
        cwd_existed = cwd is not None and Path(cwd).is_dir()
        self.omp_calls.append({"argv": list(argv), "env": dict(env), "cwd": cwd, "cwd_existed": cwd_existed, "overlay": overlay})
        answers = self.omp_answers.get(server, (0, "[]", 0.0, True))
        if isinstance(answers, list):
            answers = answers.pop(0) if len(answers) > 1 else answers[0]
        code, out, cost, worked = answers
        again = "--continue" in argv  # one more turn of the same session: its file keeps what the first run wrote
        entries = [
            {
                "type": "message",
                "id": "a2" if again else "a1",
                "timestamp": NOW.isoformat(),
                "message": {"role": "assistant", "usage": {"cost": {"total": cost}}},
            }
        ]
        if worked and not again:
            name = f"mcp__{server}_search"
            entries.append({"type": "message", "id": "t1", "message": {"role": "toolResult", "toolName": name, "isError": False}})
        for n, (tool, said) in enumerate([] if again else self.omp_errors.get(server, ()), 1):
            message = {
                "role": "toolResult",
                "toolName": f"mcp__{server}_{tool}",
                "isError": True,
                "content": [{"type": "text", "text": said}],
            }
            entries.append({"type": "message", "id": f"e{n}", "message": message})
        with (sessions / "session.jsonl").open("a" if again else "w", encoding="utf-8") as session:
            session.write("".join(json.dumps(e) + "\n" for e in entries))
        return proc.Done(code, out, "" if code == 0 else "error: it went wrong")

    def omp_servers(self) -> list[str]:
        return [call["argv"][call["argv"].index("--only-mcp") + 1] for call in self.omp_calls]


def prompt_items(prompt: str) -> list[dict]:
    """The items of a layout prompt, as the model sees them (`id`, `source`, `title`, `status`, `waiting`, `kind`, …)."""
    body = prompt.split("Items:\n[\n", 1)[1].split("\n]\n", 1)[0]
    return [json.loads(line.rstrip(",")) for line in body.splitlines()]


def layout_answer(
    standfirst: str = "a quiet day.",
    first: str | None = None,
    top3: Sequence[str] = (),
    moved: Sequence[str] = (),
    short: Mapping[str, str] | None = None,
    cost: float = 0.01,
) -> Callable[[str], tuple[int, str, float]]:
    """What the model answers, written with the titles of the items instead of the ids its prompt gives them."""

    def answer(prompt: str) -> tuple[int, str, float]:
        ids = {i["title"]: i["id"] for i in prompt_items(prompt)}
        body = {
            "standfirst": standfirst,
            "first": ids[first] if first else None,
            "top3": [ids[t] for t in top3],
            "moved": [ids[t] for t in moved],
            "short": {ids[t]: words for t, words in (short or {}).items()},
        }
        return 0, json.dumps(body), cost

    return answer


def write_prefs(sources_: Mapping[str, object] | None = None, **changes: object) -> dict:
    """brief.json in the state directory: the template, with these sources only (all of them when None) and these changes."""
    data = json.loads(json.dumps(brief.TEMPLATE))
    if sources_ is not None:
        data["sources"] = {name: data["sources"][name] if value is True else value for name, value in sources_.items()}
    data.update(changes)
    brief.prefs_path().write_text(json.dumps(data), encoding="utf-8")
    return data


def pair() -> None:
    """The Telegram bot's file, as it is once paired: where the brief finds the chat."""
    (store.STATE / "telegram.json").write_text(
        json.dumps({"user_id": 1, "chat_id": CHAT, "offset": 0, "topics": {}}), encoding="utf-8"
    )
