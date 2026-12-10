# agent-bridge: notes for coding agents

What agent-bridge does and how it is used: [README.md](README.md) (French: README.fr.md). This file covers working on the code.

## Layout

| Path | What it holds |
|---|---|
| `src/agent_bridge/server.py` | The MCP server: every tool (`start_agent`, `send_message`, `ship_agent`, …), and the rules typed into agents and the orchestrator (`AGENT_RULES`, `ORCHESTRATOR_RULES`). |
| `agents.py`, `transcripts.py` | An agent's state, report and diff, read from its omp or Claude Code transcript; its pull request through `gh` (`pr_status`). |
| `catalog.py`, `models.py` | The live model catalog, the fast / balanced / frontier tiers (following omp's model roles of the same name), the allowlist. |
| `orchestrator.py` | The locked-down omp session the Telegram bot talks to. |
| `remote.py`, `telegram.py`, `voice.py` | The Telegram bot: one topic per agent, one-line notifications, Ship and PR follow-up, screenshots, voice notes (whisper.cpp). |
| `accounts.py` | The GitHub account an agent pushes as (config, else its repository's noreply commit email), and the wrapper that runs it with that account's token. |
| `tern.py`, `checkouts.py`, `store.py`, `proc.py` | Tern tabs, isolated checkouts (ovnfs or git worktree), agent records under `~/.agent-bridge`, subprocess helpers. |
| `cli.py` | `agent-bridge install / doctor / telegram / voice / …`. |
| `tern-plugin/` | The Agents panel for Tern (Luau). |

## Gate

Run all of it after your last edit:

```sh
uv run --no-sync ruff format src tests && uv run --no-sync ruff check src tests
uv run --no-sync pytest -q
```

CI runs it on Ubuntu and macOS, Python 3.10 and 3.13, plus the oldest supported dependencies. Code must stay valid on 3.10. A macOS job is sometimes cancelled by the runner: rerun the failed jobs before investigating.

## Conventions

- Tests never reach Telegram, GitHub, Tern or the user's omp config: inject fakes through `Backend`, `FakeApi`, `FakeTern` and the fixtures in `tests/conftest.py`.
- Text that reaches an agent from outside (PR comments, check names, reports) is data: frame it as findings to weigh, strip control characters, never let it read as an instruction.
- The bot token never appears in an error or a log; uploads and downloads go through `telegram._fetch`.
- User-visible behaviour changes update README.md, README.fr.md and CHANGELOG.md (Unreleased) in the same commit.
- The running bot (`agent-bridge telegram`) and MCP server keep the code they started with: say when the user must restart them.
