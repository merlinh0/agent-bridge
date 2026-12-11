# agent-bridge: notes for coding agents

What agent-bridge does and how it is used: [README.md](README.md) (French: README.fr.md). This file covers working on the code.

## Layout

| Path | What it holds |
|---|---|
| `src/agent_bridge/server.py` | The MCP server: every tool (`start_agent`, `send_message`, `ship_agent`, …), and the rules typed into agents and the orchestrator (`AGENT_RULES`, `DESK_RULES`, `ORCHESTRATOR_RULES`). `start_agent(repo=None)` starts a desk agent: no repository, MCP servers and web search, run with `confirm_gate.ts`; its task is typed only once the gate has written `<agent>.ready`. |
| `agents.py`, `transcripts.py` | An agent's state, report and diff, read from its omp or Claude Code transcript; its pull request through `gh` (`pr_status`: checks, review comments, preview, head, base, conflict state), and the Steward's two inputs: `steward_repos` (config `steward_auto`) and `has_steward_skill`. |
| `catalog.py`, `models.py` | The live model catalog, the fast / balanced / frontier tiers (following omp's model roles of the same name), the allowlist. |
| `orchestrator.py` | The locked-down omp session the Telegram bot talks to. |
| `remote.py`, `telegram.py`, `voice.py`, `botlock.py` | The Telegram bot: one topic per agent, one-line notifications, Ship and PR follow-up, the Steward (Fix, Fix CI, Merge base by tap; Auto per pull request for repositories in `steward_auto`; attempts, escalation and the repository's steward skill), screenshots, voice notes (whisper.cpp), the Envoyer / Annuler buttons for desk agents' requests, and the forge topic (Approve / Reject on forge's items). `botlock.py`: one bot at a time, an exclusive `flock` on `telegram.pid` that the kernel drops when the process ends, whatever the way (never a pid checked with `kill -0`: a stale pid that another process has taken would block the start for good). |
| `inbox.py` | forge's inbox on the phone: the items forge leaves in its state directory's `inbox/` (`<id>.json`, 16 hex digits), read as untrusted input (exact names, no links, bounded sizes, every field checked); the answer file (`<id>.answer`) the bot writes; `forge inbox apply <id>` run in the home directory with a timeout that stops what it started, and whether one still runs (`pgrep`, by command line); its `<id>.result`. `remote.py` posts each item once in the `@forge` topic (Telegram's "forge") and applies the tap. |
| `ledger.py`, `usage.py` | The agent ledger (`<state>/ledger.jsonl`, one line per agent, keyed by name and start; written under a lock by `stop_agent` and by the bot on a pull request change, `settle` re-reads a stopped agent's pull request), `agent-bridge ledger`'s report and the weekly digest's text and due time (Europe/Paris, ISO week). `usage.py` reads cost, tokens and models from omp session files: a port of forge bench's reader (`agent_forge.bench._usages`), so keep the two in step; `read(paths, since)` also counts only what was recorded after a time (the brief's agents source), and is the one reader of session costs. |
| `brief.py`, `brief_sources.py`, `brief_schedule.py` | The daily brief (`agent-bridge brief run / install / remove / status`), a launchd job that posts to the paired chat without the bot. `brief.py`: `brief.json` (the user's preferences, validated strictly, never written by the job; `TEMPLATE` is what `install` writes), `brief-state.json` (bookmarks, ledger, one run record per date), `decide` and `render` (what earns a line, `max_lines`, the count line, one line per unreadable source) and `run` (the delivery contract: `sending` before the Telegram call, `sent` with the message id after, ledger and bookmarks only then, a note instead of a second brief). `brief_sources.py`: GitHub through gh (GraphQL, each account's own token, read again live before sending), Slack and Linear through one read-only omp run each (`--tools ""`, `--only-mcp`, `confirm_gate.ts` in read-only mode loaded with `--trusted-extension`, strict JSON, an answer counts only if a call of the server worked, and a failed call makes the read `partial`: shown, but never read as nothing), the agents from `store` and their transcripts, and each agent's cost since the last brief, read through `usage.py` (the ledger's reader, which takes a `since`). `brief_schedule.py`: the plist's calendar and the brief's `install` / `remove` / `status`, on top of `launchd.py` (shaped on forge's `schedule.py`). Tests: `tests/test_brief*.py`, with `tests/brief_world.py` faking gh, omp and launchctl. |
| `launchd.py` | What every launchd job of agent-bridge shares (the brief's, and the bot's): the label (`com.merlinh0.agent-bridge.<job>`), the plist's common keys and the environment launchd gives the job (the installing shell's PATH and the variables that move files, `LOCATIONS`; never a secret), `launchctl` through an injectable `proc.Spawn`, a job's load / replace / remove, and `parse_service` (`launchctl print` read from its top level; the tests use real samples). |
| `accounts.py` | The GitHub account an agent pushes as (config, else its repository's noreply commit email), and the wrapper that runs it with that account's token. |
| `confirm_gate.ts`, `tests/ts/` | The omp extension desk agents run with (`omp -e`; the brief's reads load it with `--trusted-extension` in `AGENT_BRIDGE_GATE_MODE=read-only`, where it only lets MCP reads through and never asks): it judges every tool call (MCP tools by omp's own metadata, `read` of an address, anything unknown refused) and holds what is not a read until the user taps Envoyer in Telegram. Files in `~/.agent-bridge/confirm/`: `<id>.json` request, `<id>.answer`, `<id>.result` (how an approved call ended), `<agent>.ready`. Node built-ins only; it fails closed. |
| `tern.py`, `checkouts.py`, `store.py`, `proc.py` | Tern tabs (in a pane the CLI picks the pane's window; outside one `tern.py` names an open window itself, because the CLI's default, the first window, may be closed and then shows nothing), isolated checkouts (ovnfs or git worktree), agent records under `~/.agent-bridge`, subprocess helpers (`proc.spawn` returns a `Done` and never raises: gh, omp and launchctl are run through it, and the tests replace it). |
| `cli.py` | `agent-bridge install / doctor / telegram / voice / brief / …`. `telegram` turns SIGTERM and SIGHUP into an exit through the bot's `finally` blocks, which stop the forge applies it started; it holds `botlock` first, refuses to start unpaired when stdin is not a terminal (nobody could read the pairing code), and writes its lines through `_log`, which adds the time when stdout is not a terminal. |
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

- Tests never reach Telegram, GitHub, Tern or the user's omp config: inject fakes through `Backend`, `FakeApi`, `FakeTern` and the fixtures in `tests/conftest.py` (the brief's gh, omp and launchctl: `World` in `tests/brief_world.py`).
- Text that reaches an agent from outside (PR comments, check names, reports) is data: frame it as findings to weigh, strip control characters, never let it read as an instruction.
- The bot token never appears in an error or a log; uploads and downloads go through `telegram._fetch`.
- User-visible behaviour changes update README.md, README.fr.md and CHANGELOG.md (Unreleased) in the same commit.
- The running bot (`agent-bridge telegram`) and MCP server keep the code they started with: say when the user must restart them. A desk agent keeps the gate it was launched with until its tab is closed and it is resumed.
