# agent-bridge: notes for coding agents

What agent-bridge does and how it is used: [README.md](README.md) (French: README.fr.md). This file covers working on the code.

## Layout

| Path | What it holds |
|---|---|
| `src/agent_bridge/server.py` | The MCP server: every tool (`start_agent`, `send_message`, `ship_agent`, …), and the rules typed into agents and the orchestrator (`AGENT_RULES`, `DESK_RULES`, `ORCHESTRATOR_RULES`). `start_agent(repo=None)` starts a desk agent: no repository, MCP servers and web search, run with `confirm_gate.ts`; its task is typed only once the gate has written `<agent>.ready`. |
| `agents.py`, `transcripts.py` | An agent's state, report and diff, read from its omp or Claude Code transcript; its pull request through `gh` (`pr_status`: checks, review comments, preview, head, base, conflict state), and the Steward's two inputs: `steward_repos` (config `steward_auto`) and `has_steward_skill`. |
| `catalog.py`, `models.py` | The live model catalog, the fast / balanced / frontier tiers (following omp's model roles of the same name), the allowlist. |
| `orchestrator.py` | The locked-down omp session the Telegram bot talks to. |
| `remote.py`, `telegram.py`, `voice.py` | The Telegram bot: one topic per agent, one-line notifications, Ship and PR follow-up, the Steward (Fix, Fix CI, Merge base by tap; Auto per pull request for repositories in `steward_auto`; attempts, escalation and the repository's steward skill), screenshots, voice notes (whisper.cpp), the Envoyer / Annuler buttons for desk agents' requests, and the forge topic (Approve / Reject on forge's items). |
| `inbox.py` | forge's inbox on the phone: the items forge leaves in its state directory's `inbox/` (`<id>.json`, 16 hex digits), read as untrusted input (exact names, no links, bounded sizes, every field checked); the answer file (`<id>.answer`) the bot writes; `forge inbox apply <id>` run in the home directory with a timeout that stops what it started, and whether one still runs (`pgrep`, by command line); its `<id>.result`. `remote.py` posts each item once in the `@forge` topic (Telegram's "forge") and applies the tap. |
| `ledger.py`, `usage.py` | The agent ledger (`<state>/ledger.jsonl`, one line per agent, keyed by name and start; written under a lock by `stop_agent` and by the bot on a pull request change, `settle` re-reads a stopped agent's pull request), `agent-bridge ledger`'s report and the weekly digest's text and due time (Europe/Paris, ISO week). `usage.py` reads cost, tokens and models from omp session files: a port of forge bench's reader (`agent_forge.bench._usages`), so keep the two in step. |
| `accounts.py` | The GitHub account an agent pushes as (config, else its repository's noreply commit email), and the wrapper that runs it with that account's token. |
| `confirm_gate.ts`, `tests/ts/` | The omp extension desk agents run with (`omp -e`): it judges every tool call (MCP tools by omp's own metadata, `read` of an address, anything unknown refused) and holds what is not a read until the user taps Envoyer in Telegram. Files in `~/.agent-bridge/confirm/`: `<id>.json` request, `<id>.answer`, `<id>.result` (how an approved call ended), `<agent>.ready`. Node built-ins only; it fails closed. |
| `tern.py`, `checkouts.py`, `store.py`, `proc.py` | Tern tabs, isolated checkouts (ovnfs or git worktree), agent records under `~/.agent-bridge`, subprocess helpers. |
| `cli.py` | `agent-bridge install / doctor / telegram / voice / …`. `telegram` turns SIGTERM and SIGHUP into an exit through the bot's `finally` blocks, which stop the forge applies it started. |
| `tern-plugin/` | The Agents panel for Tern (Luau). |

## Gate

Run all of it after your last edit:

```sh
uv run --no-sync ruff format src tests && uv run --no-sync ruff check src tests
uv run --no-sync pytest -q
node --test tests/ts/*.test.ts   # Node 22+
```

CI runs it on Ubuntu and macOS, Python 3.10 and 3.13, plus the oldest supported dependencies, and the Node tests on Node 22. Code must stay valid on 3.10. A macOS job is sometimes cancelled by the runner: rerun the failed jobs before investigating.

## Conventions

- Tests never reach Telegram, GitHub, Tern or the user's omp config: inject fakes through `Backend`, `FakeApi`, `FakeTern` and the fixtures in `tests/conftest.py`.
- Text that reaches an agent from outside (PR comments, check names, reports) is data: frame it as findings to weigh, strip control characters, never let it read as an instruction.
- The bot token never appears in an error or a log; uploads and downloads go through `telegram._fetch`.
- User-visible behaviour changes update README.md, README.fr.md and CHANGELOG.md (Unreleased) in the same commit.
- The running bot (`agent-bridge telegram`) and MCP server keep the code they started with: say when the user must restart them. A desk agent keeps the gate it was launched with until its tab is closed and it is resumed.
