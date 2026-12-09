# Changelog

## 0.1.0 (unreleased)

- MCP server that lets a Claude conversation (Claude Desktop, Claude Code, any MCP client) orchestrate
  coding agents running in Tern tabs: omp (any provider configured on the machine) or Claude Code.
- One isolated copy of the repository and branch per agent: an ovnfs checkout when ovnfs is installed (keeps
  ignored files such as node_modules and .env), a git worktree otherwise; state, report and diff read from
  session transcripts and git.
- Adopt existing sessions: live omp / Claude Code panes in any Tern window, or saved sessions reopened in a tab.
- Model choice per agent: exact model or `auto:fast|balanced|frontier`, tiers recomputed from the live
  omp catalog so new releases are picked up automatically; no vendor favoured by default.
- Model policy: an allowlist (glob patterns) and a pinned model per tier, set by the orchestrator for the
  session or by the user in `~/.agent-bridge/config.json`; enforced server-side.
- `agent-bridge install | uninstall | doctor | models | status | diff | auto-approve | notify` CLI and a one-line `install.sh`.
- Agent status shows the model the session actually runs on and its current branch; adopting a session on a
  model the policy does not allow returns a warning.
- Tools carry MCP annotations and titles: Claude runs the reading tools without asking, asks for the ones
  that act until allowed, and keeps asking for the destructive ones (`stop_agent`, `press_keys`).
- Tern plugin (`tern-plugin/`): an Agents panel (state, model, report, diff, jump to the agent's tab), a palette
  command and a widget counting agents; backed by the new `agent-bridge status [--json]` and `agent-bridge diff`.
- `agent-bridge telegram`: drive the agents from a phone. Plain text goes to an orchestrator (a long-lived omp
  session with the agent-bridge tools, in its own Tern tab, with no shell, no file edits, no other MCP server, and
  no `press_keys` or `stop_agent`); `/status`, `/report`, `/diff`, `/screen` and `/to` read or message one agent;
  finished turns are posted with Report / Diff / Screen buttons, stalls with a Screen button. Long polling (no open
  port), one paired account, one running bot at a time, token kept in the macOS Keychain and out of every error.
- Telegram: a delivered message, typed or spoken, gets a 👀 reaction instead of a reply.
- Telegram: one topic per agent in the bot's private chat (falls back to a single chat when Telegram refuses
  topics). Writing in an agent's topic talks to that agent, and `/report`, `/diff`, `/screen` there need no name.
  Messages are short: a finished agent is one line (`✅ name: summary · 3 files +40 −2`) with Report / Diff /
  Screen buttons; an orchestrator reply over 500 characters is cut, with a More button for the rest.
- The orchestrator writes each agent's task as a brief (goal, context, constraints, done when, verify with,
  out of scope) from the request, the user's answers and the repository, and picks the tier for the difficulty.
- Voice notes on Telegram: transcribed locally with whisper.cpp (`agent-bridge voice setup` downloads the model,
  `agent-bridge voice test <file>` tries it), then handled like typed text. `doctor` reports whether
  voice notes are ready.
- `agent-bridge notify on`: an omp hook that shows a desktop notification when a session finishes its turn.
- Hardened for untrusted tool arguments: validated agent names, confined session files, no shell or option
  parsing of caller text, fail-closed cleanup, `auto_approve` off until the user enables it, nothing typed
  into a pane whose agent has exited, owner-only state.
