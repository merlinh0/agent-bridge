# agent-bridge — orchestrate parallel AI coding agents from Claude (MCP server)

**agent-bridge** is an MCP server that turns a Claude conversation (Claude Desktop or Claude Code) into an **orchestrator for parallel AI coding agents**. Each agent runs in its own [Tern](https://docs.stencil.so/tern) terminal tab, in its own **isolated copy of the repository** ([ovnfs](https://github.com/stencil-hq/ovnfs) checkout or git worktree) and branch. Agents can use **any model available on your machine** through [omp (oh-my-pi)](https://github.com/can1357/oh-my-pi), or run as Claude Code.

The orchestrator plans the work, starts the agents, follows their progress, reads their reports and diffs, and sends corrections. You don't copy-paste anything between the two.

[![CI](https://github.com/merlinh0/agent-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/merlinh0/agent-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![MCP](https://img.shields.io/badge/MCP-server-8A2BE2)

[Français](README.fr.md)

```mermaid
flowchart LR
  O["Claude Desktop / Claude Code<br/>(orchestrator)"] -- MCP tools --> B["agent-bridge"]
  B -- "tern new tab · send · capture" --> T["Tern session 'agents'<br/>one tab per agent"]
  B -- "ovnfs new / git worktree add" --> W["own copy + branch agent/&lt;name&gt;"]
  T --> A["omp (any provider) or Claude Code<br/>model + thinking per agent"]
  A -- "session transcript" --> B
  W -- "git diff" --> B
```

## Features

- **Parallel coding agents, isolated.** Each agent gets its own copy of the repository and branch (`agent/<name>`), so agents never step on each other or on your checkout. With [ovnfs](https://github.com/stencil-hq/ovnfs) installed the copy is a copy-on-write checkout that opens in about a second and keeps the files git ignores (`node_modules`, `.env`, build caches), so agents can run the project without reinstalling anything; otherwise it is a git worktree.
- **Any model, any provider.** The default omp engine can use every model omp exposes on your machine: Anthropic, OpenAI / Codex, LiteLLM or other proxies, local models, and any other provider you configured. Claude Code is available as a second engine.
- **Model choice that stays current.** Set an exact model, or use `auto:fast`, `auto:balanced` or `auto:frontier`. The tiers are recomputed from the live model catalog, so a newly released model appears in them as soon as omp lists it. No vendor is favoured by default.
- **You decide which models are used.** Give the orchestrator rules such as "only use `openai-codex/*`" or "frontier = opus". It records them with `set_model_policy`, and the server enforces them on every start.
- **Thinking level per task.** Low reasoning for mechanical edits, high for design or hard bugs. You can switch an agent's model or thinking level mid-task; it keeps its full history.
- **Pick up existing sessions.** Discover omp and Claude Code sessions already running in any Tern window and drive them in place. Saved sessions can be reopened in a new tab with their full history.
- **Hands-off monitoring.** `wait_for_agents` returns when a turn ends. You get each agent's final report (a `## Report` section), its commits, and a full diff that includes uncommitted edits. The server warns you when an agent looks stuck on an approval or dialog.
- **Live view.** Every agent is a normal Tern tab: watch it work, or type into it yourself.
- **An Agents panel in Tern.** The optional [Tern plugin](tern-plugin/) lists your agents with their state, model and report, jumps to an agent's tab, shows its diff, and adds a widget counting them.
- **Desk agents for Slack, Linear, HubSpot and the web.** From Telegram, an agent with no repository uses the MCP servers you configured in omp and web search: it reads freely, and anything that sends or changes something, or fetches a web address, waits for your **Send** on the phone. See [Telegram](#telegram).
- **A daily brief on Telegram.** Every weekday morning, one message with what waits on you (pull requests, reviews, red CI, Slack, Linear, your agents), from a job that launchd runs without the bot. See [Daily brief](#daily-brief).

## Quick start

Requirements:
- macOS (what it is tested on; Linux should work wherever Tern and omp run, but is untested);
- [Tern](https://docs.stencil.so/tern), running;
- [omp](https://github.com/can1357/oh-my-pi), logged in to at least one provider;
- Claude Desktop, or Claude Code, as the orchestrator;
- git.

```sh
curl -LsSf https://raw.githubusercontent.com/merlinh0/agent-bridge/main/install.sh | sh
```

The installer:
1. installs [uv](https://docs.astral.sh/uv/) if needed;
2. installs the `agent-bridge` command;
3. registers it in Claude Desktop and Claude Code (backing up the Claude Desktop config first);
4. runs `agent-bridge doctor`.

Then quit and reopen Claude Desktop.

<details>
<summary>Manual install</summary>

```sh
uv tool install git+https://github.com/merlinh0/agent-bridge
agent-bridge install            # --no-desktop / --no-claude-code / --dry-run
agent-bridge doctor
```

Or register it yourself in `claude_desktop_config.json`:

```json
{ "mcpServers": { "agent-bridge": { "command": "/absolute/path/to/agent-bridge", "args": ["serve"] } } }
```
</details>

## Usage

Start a conversation in Claude Desktop and give it a goal:

```text
You orchestrate my coding agents (agent-bridge tools).
Repository: ~/code/my-app. Goal: add CSV export to the reports page, with tests.
Model rules: only use openai-codex/* and anthropic/claude-sonnet-*; frontier tier = openai-codex/gpt-6.1-sol.
Split the goal into independent tasks, show me the plan, then start one agent per task with the right
model tier. Loop on wait_for_agents → get_agent → get_diff, send corrections, and ask me before cleanup.
```

Other things you can ask:
- "List the omp sessions running in Tern and take over the one working on the API."
- "Reopen yesterday's session on the landing page and ask it to finish the tests."
- "Restart the `fix-cache` agent on the frontier tier with high thinking."

### Fewer approval prompts in Claude

Every tool tells Claude what it does, so Claude asks only where it matters:

- **Reading tools run without asking**: `list_agents`, `get_agent`, `get_diff`, `wait_for_agents`, `capture_screen`, `discover_sessions`, `list_models`, `get_model_policy`.
- **Tools that act ask until you allow them**: `start_agent`, `send_message`, `ship_agent`, `adopt_session`, `set_model_policy`. Click **Always allow** on the first prompt, or set them all at once in **Customize › Connectors › agent-bridge › Tool permissions**.
- **Destructive tools keep asking**: `stop_agent` (can delete an agent's copy and branch) and `press_keys` (can approve a command an agent wants to run). You can still allow them there, knowingly.

These are Claude's prompts. An agent's own approval prompts, inside its session, are a separate thing: see `auto_approve` under [Security](#security).

## Tools

| Tool | What it does |
|---|---|
| `start_agent(task, repo?, name?, base?, engine?, model?, thinking?, auto_approve?, isolate?)` | Creates the agent's copy of the repository and branch `agent/<name>`, then starts the agent in a Tern tab. Without `repo` (or with it null) it starts a [desk agent](#telegram) instead: no repository, omp only, the MCP servers you configured and web search |
| `discover_sessions(include_saved?, limit?)` | Lists omp / Claude Code sessions running in Tern (any window) and recent saved sessions |
| `adopt_session(block? \| session_file?, name?, base?)` | Takes over a live session in place, or reopens a saved one in a new tab |
| `list_agents()` / `get_agent(name, history?)` | Shows state, model, thinking level, last message (the report), commits and uncommitted changes |
| `get_diff(name, path?, stat_only?)` | Shows everything changed since the base commit: commits, uncommitted edits and new files |
| `send_message(name, message, model?, thinking?)` | Sends a follow-up or a correction. Passing `model` or `thinking` restarts the agent on that model, with its full history |
| `ship_agent(name)` | Asks an idle agent to push its branch and open a draft pull request (`gh pr create --draft`), then end its turn with the PR's URL. Refused while it works, without a branch of its own, and on the repository's main branch. Call it only when you ask to ship |
| `wait_for_agents(names?, timeout_s?)` | Blocks until an agent finishes its turn |
| `capture_screen(name)` / `press_keys(name, keys)` | Shows an agent's screen and answers approval prompts or dialogs |
| `stop_agent(name, cleanup?, force?)` | Closes the tab, and with `cleanup` removes the agent's copy and branch. Refuses if work is unmerged. An adopted session is only forgotten: nothing of it is closed or deleted. Its [ledger](#agent-ledger-and-weekly-digest) line is written first; when that fails the result says `ledger: not written: <why>` and the stop goes on |
| `list_models(engine?, filter?, refresh?)` | Lists every available model with its thinking levels and price, the current tiers, and whether each model is allowed |
| `get_model_policy()` / `set_model_policy(allowed_models?, tiers?)` | Reads or sets the model rules |

Agent states: `starting`, `working`, `idle` (turn finished, waiting for you), `exited`, `closed`.

## Model selection and policy

`model` accepts:
- an exact omp selector from `list_models`, such as `openai-codex/gpt-6.1-sol` or `anthropic/claude-sonnet-5-5`;
- for Claude Code, a Claude model or alias (`opus`, `sonnet`, `haiku`);
- an automatic tier: `auto:fast`, `auto:balanced` or `auto:frontier`.

`thinking` accepts `off`…`max` for omp, and `low`…`max` for Claude Code (passed as `--effort`). Levels a model doesn't support are rejected, and the error lists the valid ones.

**How tiers are computed.** The tiers come from the live catalog (`omp models --json`), so nothing is hard-coded:
1. Keep chat models that have a price.
2. Keep the newest version of each model family (an undated id wins over its dated copies).
3. Split by output price: the cheapest third is `fast`, the most expensive third is `frontier`, the rest is `balanced`.

Default thinking is `low`, `medium` and `high` respectively. Run `list_models(refresh=True)` or `agent-bridge models --refresh` to pick up a model that just launched. Free and local models are never auto-picked, but you can always select them by name.

**Policy.** The orchestrator calls `set_model_policy` when you state rules. They hold until the MCP server restarts, which usually means until you restart the app. For permanent defaults, put the same two keys in `~/.agent-bridge/config.json`:

```json
{
  "allowed_models": ["openai-codex/*", "anthropic/claude-sonnet-*", "claude-code/*"],
  "tiers": { "frontier": "openai-codex/gpt-6.1-sol" }
}
```

- `allowed_models` is a list of glob patterns. omp models match on their selector; Claude Code models match on `claude-code/<model>`. An empty list allows everything.
- `tiers` pins the model a tier stands for, instead of the automatic pick.
- With an allowlist, an agent started without a model gets `auto:balanced` from the allowed models instead of the engine's default.
- Disallowed models are refused when an agent starts, resumes or switches model.

## Tern plugin

```sh
tern plugin install github.com/merlinh0/agent-bridge/tern-plugin
```

Then **Show agents** in the palette (`cmd+alt+shift+a`) opens the Agents panel: every agent with its state, model, reasoning level and last activity, and for the selected one its branch, commits, how to merge it and its last message. `Enter` goes to the agent's tab, `d` shows its diff. Place the **Agents** widget in the widget bar (palette › Edit widgets…) for a `3 agents · 1 working · 1 needs you` count. See [tern-plugin/](tern-plugin/).

The command line behind it is usable on its own: `agent-bridge status` (or `--json`) and `agent-bridge diff <agent>`.

## Notifications

The orchestrator learns that an agent finished through `wait_for_agents`, but only while it is waiting. To be told yourself, even when no conversation is following the agents, turn on desktop notifications:

```sh
agent-bridge notify on     # off to remove
```

This installs a small omp hook (`~/.omp/agent/hooks/post/agent-bridge-notify.ts`). Every omp session started afterwards, in Tern or not, with or without agent-bridge, shows a notification when it finishes a turn and waits for input (macOS; Linux uses `notify-send` when available). Subagents and `omp -p` runs stay silent.

## Telegram

Drive your agents from your phone. A Telegram bot sits in front of an **orchestrator**: a long-lived omp session in its own Tern tab with the agent-bridge tools.

1. In Telegram, open @BotFather, send `/newbot`, and pick a name and a username ending in `bot`. BotFather replies with a token.
2. Store the token in the macOS Keychain (paste it at the hidden prompt). On Linux, set `AGENT_BRIDGE_TELEGRAM_TOKEN` instead.
   ```sh
   security add-generic-password -U -a "$USER" -s agent-bridge-telegram -w
   ```
3. Run the bot, and keep it running: a Tern tab works.
   ```sh
   agent-bridge telegram
   ```
   The first run prints a 6-digit pairing code. Open your bot in Telegram, press **Start**, and send the code within 10 minutes. From then on the bot obeys that account only. `agent-bridge telegram --unpair` forgets it.

   Pairing needs a terminal, because the code is printed there: started with none attached (a launchd job, `nohup`), a bot that is not paired refuses to start and says why, instead of running for ten minutes and then ignoring everyone. When its output goes to a file or a pipe rather than a terminal, every line starts with the time (ISO 8601 with the UTC offset), and the bot logs when it starts (`Starting the bot (pid …)`) and what stopped it (`Stopped by SIGTERM.`).

   **Keep it running with launchd.** A launchd job starts the bot at login and again after a crash, so no Tern tab has to stay open:

   ```sh
   agent-bridge telegram install   # writes ~/Library/LaunchAgents/com.merlinh0.agent-bridge.telegram.plist, loads it, waits for "connected"
   agent-bridge telegram status    # loaded? running (pid)? last exit? who holds the lock? how big is the log?
   agent-bridge telegram remove    # stops the bot with SIGTERM (it ends through its `finally` blocks), deletes that plist and no other file
   ```

   - **What runs.** `/usr/bin/caffeinate -s agent-bridge telegram`. `caffeinate` execs the bot, so launchd's SIGTERM reaches it and its exit code is the job's; `-s` keeps the Mac awake **on AC power only**: on battery the Mac sleeps as usual, and the bot with it. launchd starts the bot again 30 s later (`ThrottleInterval`: a choice, unmeasured; that launchd keeps to it was measured) when it exits with a failure (a crash, `kill`, an error at start), never after a clean stop. `ExitTimeOut` is 15 s: launchd's default, 5 s on this macOS, would kill a bot still stopping forge (it waits up to 6 s, by its own limits).
   - **`install` checks first.** It refuses unless the bot is paired (pair once in a terminal), its token is in the Keychain (`AGENT_BRIDGE_TELEGRAM_TOKEN` in your shell does not count: the job never gets it), and no bot runs outside launchd: stop the one in your Tern tab first (the lock sees it, and a bot started by a version from before the lock existed too). Then it waits until the bot has finished starting (its `Listening.` line, after its own `Starting the bot (pid …)`: `Telegram bot @…` comes earlier, before the commands are registered and Tern is read), or stops, and shows the end of the log in that case. Run it again after changing the `PATH` or a variable below: it rewrites the plist and restarts the bot; with nothing to change it says so.
   - **What the job has.** The `PATH` and `HOME` of the shell that ran `install`, and, when set there, `AGENT_BRIDGE_HOME`, `_TERN`, `_TERN_SESSION`, `_OMP`, `_OMP_SESSIONS`, `_CLAUDE`, `_GH`, `_OVNFS`, `_FORGE`, `_ISOLATION`, `PI_CODING_AGENT_DIR`, `OMP_PROFILE`, `GH_CONFIG_DIR`, `CLAUDE_CONFIG_DIR`, `XDG_CONFIG_HOME` and `XDG_STATE_HOME`; never a token (the bot reads its own from the Keychain, which works from a job). Not `TERN_WINDOW_KEY`: outside a Tern pane the bridge picks an open window itself (see Troubleshooting).
   - **The log** is `~/.agent-bridge/telegram.log`, every line stamped with the time. When the bot starts under launchd and the log is over 1 MiB (unmeasured: about 10 000 lines), it is copied to `telegram.log.1`, replacing the last copy, and emptied in place (the brief does the same with `brief.log`); between two starts nothing caps it. `status` shows its size. Empty it by hand in place with `: > ~/.agent-bridge/telegram.log`: launchd appends, so the bot goes on writing at the start of the file (checked).
   - **Tern and login.** The bot reads agents through Tern, and a launchd agent starts when you log in, often before you have opened Tern. With Tern closed the bot goes on listening: it logs `Tern cannot be used (…)` once, answers what needs Tern (a message to the orchestrator, `/status`, a button on an agent's message) with `⚠ Tern is not open: …`, handles the rest (`/help`, forge's Approve and Reject, Send and Cancel), and logs `Tern is open again.` once when it is back. Its periodic checks (finished turns, pull requests, new forge items, the weekly digest) wait until Tern is open, and the agents it finds then are where it starts from, not news. After a restart the bot is back once you are logged in. Not verified: a repository under Desktop or Documents (macOS may refuse a program that no app launched), the lid closed, and whether the `Background` priority slows replies when the Mac is busy.
   - **Stopping it.** `remove`: a bot you `kill` is started again. `--unpair` needs the bot stopped too, so `remove` first.

What you can do:

- **Write anything.** In the main chat the text goes to the orchestrator, which proposes a plan, starts agents once you say go, and replies there. A 👀 reaction on your message means it was delivered. The first message starts the orchestrator. Replies over 500 characters are cut: tap **More** for the rest.
- **One topic per agent.** Each agent gets its own topic in the bot's chat, created when the bot first sees it. Write or speak in a topic to talk to that agent, and use `/report`, `/diff`, `/screen` there without a name. If Telegram refuses topics, everything stays in the one chat and you use `/to <agent> <message>`.
- **Use commands.** `/status`, `/brief` (today's brief in full), `/report <agent>` (the full report), `/diff <agent>`, `/screen <agent>` (approvals, dialogs), `/ship <agent>`, and `/to <agent> <message>` to talk to one agent directly.
- **Messages you can read in a second.** Every message the bot (and the [daily brief](#daily-brief)) sends is one idea: one emoji, then one short sentence in plain English, at most about 90 characters before a link. The nine emoji each mean one thing everywhere: ✅ done, ⚠ problem, 🆘 needs you, 🔀 pull request, 💬 message, 📋 ticket, 🤖 agent, 👉 first thing, ☀️ brief. What more there is stays behind a button (**Report**, **Details**, **Prompt**), never in the message. A reason too long for its line (an error, why Auto could not hand something over) is cut short, and all of it is behind **Details**, kept until the bot restarts, and in the bot's log. A link rides on words, never a bare address, and a pull request is its title, or `repo#N` when it has none, never `owner/repo`. An agent's name is in bold only where the message is not already in that agent's own topic. `style.py` holds these pieces, `tests/fixtures/messages/` the exact text of every kind of message (what a reviewer reads), and a test holds each of them to the rules.
- **Know what an agent was asked.** When an agent starts, its topic gets `🤖 Started: <its goal>`, the first sentence of the brief's Goal, with a **Prompt** button: tap it and the whole task comes as plain text, in messages of at most 4096 characters. The task is read from the agent's record, so the button works after a restart. Every brief the orchestrator writes opens with `## User request (verbatim)`: your exact words from the conversation, every message that shaped the task, in order and untranslated. An agent whose task begins with that section (`start_agent` asks every caller for it) is told to check its final work against it, one ask at a time, before its Report, and the Report says which asks are done. The agents that were there when the bot started, the orchestrator and sessions you adopted get no Started line.
- **Get notified, briefly.** When an agent finishes, its topic gets one line, `✅` and the first line of its Report, with **Report**, **Diff**, **Screen** and **Ship** buttons, then the screenshots it took. An agent that stopped in the middle of its work says `⚠ Stopped: its tab was closed` (or `it exited`) with the same buttons but Ship, and a stalled one gets one line, `⚠ No activity for a while: it may be waiting for you`, with **Screen**.
- **Ship.** The **Ship** button, `/ship [agent]` (no name needed in the agent's topic), or "ship" / "open the PR" said to the orchestrator: the agent pushes its branch, opens a **draft** pull request with `gh pr create --draft`, following the repository's pull request template and conventions, and ends its turn with the PR's URL. Opening the pull request is Ship's job; **Fix** and **Fix CI** (below) later ask the agent to push its fixes to that same branch. It needs the GitHub CLI, logged in with `gh auth login` (`agent-bridge doctor` checks that it is there).
- **Follow the pull request.** For a shipped agent the bot reads the newest pull request of its branch in your repository (a fork's, or one that closed before you last shipped the agent, is ignored): at most once a minute, one agent per check so that it keeps listening to you, and every 5 minutes while `gh` keeps failing. It posts one line in the topic only when something changes:
  - `🔀 Draft PR opened: <its title>` (the title is the link) with a **Preview** button once there is a preview. The preview URL comes from the `<!-- vercel-preview-url -->` comment that `github-actions[bot]` keeps up to date; if it appears later, a `🔀 Preview ready` line brings the button;
  - `⚠ Conflicts with main` with a **Merge base** button, when GitHub says the pull request conflicts with its base branch (not while it is still working that out, which is not "no conflict"), and `✅ No conflicts with main any more` once it stops;
  - `✅ CI passed`, or `⚠ CI failed: lint, tests` with a **Fix CI** button, once every check has finished;
  - `💬 Bugbot left 2 comments` with a **Fix** button, for the inline comments of an AI reviewer, each counted once: Cursor Bugbot (`cursor[bot]`) or Naboo's AI Review (`naboo-ai-reviews[bot]`, its severity passed on to the agent). Other reviewers: set `review_bots` (GitHub login → name) in `~/.agent-bridge/config.json`;
  - `✅ PR merged: <its title>` or `🔀 PR closed without merging: <its title>`, and then the bot stops watching it. Shipping the agent again starts a new look.

  **Fix** and **Fix CI** type the findings into the agent's session (file, line and comment; failed checks and their links), framed as review findings to weigh and not as orders, and ask it to fix what is real, push to the same branch and report. 👀 on the line means it was delivered. What was already announced is kept in `~/.agent-bridge/telegram.json`, so a restart does not repeat it.

  **Merge base** types a request into the agent's session: fetch the base branch, merge it into its own (never rebase, never force-push), resolve each conflict keeping the intent of both sides, run the repository's checks, push to the same branch and report. If the two intents cannot both hold, the agent aborts the merge, pushes nothing and says what clashes.

  **Steward: attempts, Auto, the repository's skill.** The three buttons (Fix CI, Fix, Merge base) are the Steward by hand, and Auto is the Steward on its own.
  - **Auto** is a switch per pull request, off by default (a new pull request of the same agent starts off again): the `Auto: off` button at the end of those lines, offered only for repositories listed in `steward_auto` in `~/.agent-bridge/config.json` (`"steward_auto": ["owner/repo"]`, `owner/repo` as in the pull request's URL, any case). With Auto on, a conflict, red CI and new review comments are handed to the agent without a tap, as the buttons do, and one line says each time what was asked (`🤖 Auto: fixing CI: lint (try 2 of 3)`). It acts only on an idle agent, one request per check (conflict first, since checks do not run on a conflicting pull request, then CI, then review comments), and hands a conflict or a CI failure over once per head commit: the agent is not asked again until it has pushed, however many commits land on the base branch meanwhile. It never merges the pull request.
  - **Three attempts, then you.** Each issue has a key: a conflict by the base commit it conflicts with, a failing check by its name, a review finding by who raised it, where and about what (not by its comment, so the same finding raised again after a push is the same issue). An issue is handed to the agent at most three times, taps included. Then the topic gets one line, `🆘 Needs you: CI lint, tried 3×`, with the manual button, and Auto leaves it alone. When the issues do not fit one line it says how many (`🆘 Needs you: 2 issues, tried 3×`) and **Details** lists them. A tap always goes through, resets nothing, and says how many times the issue was tried before (`🤖 Tried before: CI lint 3×. The count is kept`). A new base commit is a new conflict, with attempts of its own, once the agent has pushed since it was last asked.
  - **The repository's own instructions.** When the agent's checkout has `.claude/skills/steward/SKILL.md`, every one of these requests ends with an instruction to read it first and follow it (the rules in the request still hold).
  - The switch, the attempts and what was handed over are kept in `telegram.json` with the pull request, and dropped with the agent.

- **Review from the phone.** Agents save PNG screenshots of every view they change, at desktop and mobile width, in `~/.agent-bridge/screenshots/<agent>/`, outside their checkout so they are never committed, and name in their Report the views they could not reach (login, missing data). Right after the finished line the bot sends the ones saved since the last time into the agent's topic, as one album: up to 10, newest first, with the file names as captions. Each image is sent once. Telegram takes a photo only up to 10 MB, 10 000 px for its width plus its height, and 20 times as long as wide: an image beyond that is named in a `⚠` line instead of being sent, and if Telegram still refuses one photo of an album, the others come one by one.
- **Desk agents: Slack, Linear, HubSpot, the web.** What is not about a repository goes to a **desk agent**: an agent with no repository that uses the MCP servers you configured in omp (Slack, Linear, HubSpot, …) and web search, to answer questions, summarize and do discovery. Ask the orchestrator ("what did support say today?", "summarize my open Linear issues", "tell Claire in Slack that we ship on Thursday"): it starts one named `desk` the first time, messages it afterwards, and the agent gets its own topic like the others. It runs omp in `~/.agent-bridge/desk` with four built-in tools only (`read`, `grep`, `glob`, `web_search`: no shell, no edits), and an omp extension, `confirm_gate.ts`, judges every tool call before it runs:
  - **Reads run freely.** An MCP tool runs at once when its server does not say that it writes (omp's read-only hint is not `false`) and its own name starts with a read verb (`get`, `list`, `search`, `read`, `query`, `discover`, `extract`, `whoami`, `fetch`, `find`, `guidance`), or is HubSpot's `tool_guidance`. When the server gives no hint, the name must also have no write verb anywhere (`get_post` asks). Reading and searching local files runs at once, and so does web search (see the last point).
  - **Anything that sends or changes something asks you first.** The agent calls the tool with the exact final content; the bot posts the whole call in the agent's topic (`🆘 Needs your OK: slack · send message`, then every argument, nested ones as compact JSON) with **Send** and **Cancel**. Nothing is cut: a long call comes as several messages, with the buttons under the last. A call over 12 000 characters is too large to review on a phone: the bot shows its start and a note, and offers **Cancel** only. Characters that draw nothing (zero-width, bidirectional overrides, tag characters, variation selectors, other controls) appear as their code point, `⟨U+202E⟩`, instead of disappearing (an emoji's variation selector shows too), and links are not previewed. Nothing leaves until you tap Send, and a call you cancel is not retried unless you ask.
  - **The message tells how it ended.** At your tap a line is added and the buttons go: `✅ Approved, sending now…` (the call has not run yet) or `✅ Cancelled, nothing was sent`. Once an approved call has ended its gate tells the bot, and that line becomes `✅ Sent`, or `⚠ Failed: the tool returned an error`. A bot restarted in between leaves the message at `✅ Approved, sending now…`.
  - **When in doubt, it asks.** A tool whose name starts with anything but a read verb (`write_query`, `execute_query`, `save_issue`), that goes on to write (`get_or_insert_row`, `find_and_replace`, `list_add_task`), or whose server says it is not read-only asks, even when its name sounds like a read: Linear's `whoami` and Slack's `get_file_upload_url` ask for that last reason. When omp gives no description of a tool, its registered name is read the same way, its first word taken for the server's, and any doubt asks.
  - **A web address asks too.** omp's `read` fetches `http://`, `https://` and `www.` addresses, and other schemes (`ssh://`, …) reach beyond plain files; an address can carry data out. A `read`, `grep` or `glob` of anything that is not a local path waits for Send like a send, with the address in the request.
  - **Nothing else runs.** Any other tool is refused without a question. That includes omp's `report_issue`, the upload of its Auto-QA to a remote service, which is also switched off in the agent's omp settings.
  - **No answer means no.** A request waits 30 minutes, then the call is refused and the agent says nothing was sent; tapping later adds `⚠ Expired: nobody answered in time, nothing was sent`. The bot has to be running to ask: without it, or if anything goes wrong, nothing is sent.
  - **No gate, no work.** omp starts even when an extension fails to load, with all your MCP tools open, so the task is not on its command line: it is typed into the tab once the gate has written its `<agent>.ready` file. If that has not happened after 30 seconds, `start_agent` closes the tab and fails. A later message is typed only when that file is there and belongs to the process running in the tab; otherwise the session is resumed in a new tab first.
  - **A web search is not asked about.** Its query goes to a search provider. The agent is told to keep private details out of it, but a hostile page or message could still try to make it put what it read into one.
- **forge's inbox.** [forge](https://github.com/merlinh0/forge) leaves what it wants you to read or decide (a checklist item or an eval case that `forge learn` proposes from a fix, a model role that `forge scout` proposes, a report, an alert) as files in the `inbox/` folder of its state directory: `~/.local/state/forge/inbox/`, or under `$XDG_STATE_HOME/forge` when that is set (the bot looks where forge writes). The bot posts each item once in a **forge** topic, created like the agents' topics: its title as one line (`📋 Add checklist item: money in floats`; ⚠ for an alert, 💬 for a report), with **Approve** and **Reject** when the item has actions and **Details** when it has a body. **Details** posts the body as plain text under the title (hidden characters show as `⟨U+XXXX⟩`, links are not previewed).
  - **A tap is an answer; forge applies it.** The bot checks that the item still holds what it posted (its title and its body: forge may rewrite an unanswered item; if it changed, nothing is done and the new version is posted for you to decide on), writes `<id>.answer` (`approve` or `reject`), runs `forge inbox apply <id>` on the Mac from your home directory (the `forge` on PATH, or `AGENT_BRIDGE_FORGE`; failing both, `~/.local/bin/forge`), and edits the message: `✅` with what forge says, or `⚠ forge could not apply it:` with forge's explanation, its exit code and the last line it wrote to stderr. Only a result that says it worked, with an exit code that says so too, counts as done; anything else is a `⚠`. The message says `🤖 Applying…` at once and forge runs in the background, up to 10 minutes (past that, it is stopped with everything it started): the bot keeps answering everything else, and no item is applied twice at the same time. If the bot is stopped meanwhile (Ctrl-C, `kill`, a closed terminal), forge is stopped with it; when the bot starts again, the message shows forge's result if it wrote one, else a `⚠` that says how to retry, and its buttons come back (`forge inbox apply` is idempotent). If the bot is killed outright (`kill -9`, a crash), forge keeps running: the next bot finds it by its command line (`pgrep -f 'inbox apply <id>'`), keeps `🤖 Applying…` on the message and refuses taps until forge ends, then shows its result, or the `⚠` and the buttons if it left none. Where `pgrep` is missing the bot cannot tell, says so in its log and brings the buttons back at once: do not tap before forge has ended. A forge that hangs is stopped on the Mac (`pkill -f 'inbox apply <id>'`): the buttons come back at the next check.
  - **Nothing is applied twice, and nothing is lost.** An item that is answered and applied shows its outcome again instead of running forge again. One that was answered but not applied (forge missing or stopped) keeps its buttons, and the same button applies it; the other button is refused, as is a button the item does not offer. The posted items are kept in `telegram.json` (with a fingerprint of what you were shown: kind, title, body and actions) until forge prunes their files. A file that is not an item (a wrong name, a link, malformed, over 64 KiB) is never trusted; a malformed item is said once in the topic.
- **Speak.** A voice note is transcribed on your Mac with [whisper.cpp](https://github.com/ggml-org/whisper.cpp): the recording never leaves the machine. The bot reacts 👀 and treats it as typed text. One-time setup:
  ```sh
  brew install whisper-cpp ffmpeg
  agent-bridge voice setup          # downloads the speech models (~575 MB, SHA-256 checked) into ~/.agent-bridge/models
  agent-bridge voice test note.ogg  # optional: transcribe a local file
  ```
  Notes up to 5 minutes; silence is skipped. The language is detected automatically. To force one, set `"voice_language": "fr"` in `~/.agent-bridge/config.json`.

Security:

- **The paired account drives your agents.** Agents run commands on your Mac as their approval settings allow. The orchestrator itself is locked down:
  - read-only built-in tools only: no shell, no file edits;
  - no MCP server other than agent-bridge;
  - `press_keys` and `stop_agent` denied, so a phone message can't approve an agent's prompt or delete its work. Do those at the Mac.
- **Pushing needs your say-so.** The orchestrator never asks an agent to push or open a pull request on its own initiative. A push follows only your tap on Ship, Fix, Fix CI or Merge base, your telling the orchestrator to ship, or Auto, which you switched on for that pull request; the pull request Ship opens is a draft.
- **Auto is a trust decision.** With Auto on, the agent reads CI logs and merges the base branch without your tap, so it runs what came from outside your own commits: what CI printed, and whatever anyone who can land on the base branch wrote. List a repository in `steward_auto` only if everyone who can merge into its base branch is someone you trust; nothing is listed by default, the list is read each time (take a repository off it and Auto turns itself off on its pull requests, with a line saying so), and an unreadable `config.json` turns everything automatic off. Taps never need the list.
- **A desk agent sends or changes nothing without your tap.** Its built-in tools are `read`, `grep`, `glob` and `web_search`. Every MCP call that is not a read, and every `read`, `grep` or `glob` of something that is not a local path, waits for Send; any other tool is refused. The gate blocks a call when you cancel, when 30 minutes pass, when its settings are missing, and on any error, and an agent whose gate did not load is never given work (its tab is closed). Only the paired account can answer. The bot shows the whole call as it will be sent, so that a long message cannot hide its recipient: nothing is cut, hidden characters appear as `⟨U+XXXX⟩`, and a call too large to read on a phone can only be cancelled.
- **forge's proposals change nothing without your tap.** The bot writes an answer only for an item it posted, only while the file still holds what it posted (title and body, the body being one tap away on **Details**), and only for the paired account; the one thing it runs is `forge inbox apply <id>`, from your home directory. Forge's files are read as untrusted input: exact names, no links, bounded sizes, every field checked, hidden characters shown.
- **Nothing listens on the network.** The bot uses long polling.
- **Only the paired account counts.** Messages from any other account and from group chats are ignored. Pairing closes after 5 wrong codes.
- **One bot at a time.** The running bot holds a lock (`flock` on `~/.agent-bridge/telegram.pid`, which also holds its pid, for you to read) and a second one refuses to start while it does; `--unpair` refuses to run too. The system drops the lock however the bot ends (Ctrl-C, `kill -9`, a crash, a power cut), so a pid left in the file can never be taken for a running bot, nor keep the next start from happening.
- **The token stays secret.** Its format is checked before use, and it never appears in logs or errors, including those of photo uploads.
- **Screenshots come from the agent's own directory only.** The directory and each file in it are opened without following links and checked once open; files that are not PNG or JPEG are ignored.
- `auto_approve` keeps its terminal-only switch.
- Text and voice messages are supported; other media get a short explanation.

## Agent ledger and weekly digest

Every agent the bridge runs gets one line in `~/.agent-bridge/ledger.jsonl`, written when it is stopped or forgotten (`stop_agent`, adopted sessions included: the line comes before its session files and record go, and a line that cannot be written (an adopted session whose transcript is gone, a ledger file that does not parse) is logged and said in the result as `ledger: not written: <why>`, never a reason not to stop the agent) and again when its pull request opens, merges or closes. A line holds the agent's name, repository, branch, engine, models, start and end, wall seconds, and what its omp session files record as cost (USD) and tokens, subagents and side calls included, plus the outcome: `merged` or `closed` (its pull request), `shipped` (pull request open), `abandoned` (no pull request), `desk`, or `unknown` (gh could not be read; the bot reads it again). Only a pull request the bridge shipped counts as the agent's (Ship, `ship_agent`: they record `shipped_at`); an agent that was never shipped is `abandoned`, whatever pull request its branch name finds (a `dev` → `main` release, an earlier agent of the same name). The pull request's number, URL and title are kept, and `fix` is true when the title starts with `fix` (`fix:`, `fix(scope):`). Writing an agent again replaces its line. A stopped agent whose pull request is still open is read again by the bot every 30 minutes until it ends. Claude Code transcripts carry no cost: those agents show `n/a`, not `$0`.

```sh
agent-bridge ledger --since 2026-12-01            # Markdown: per agent, per merged PR, totals
agent-bridge ledger --since 2026-12-01 --until 2026-12-08 --format json
```

It reads only. Days are Europe/Paris and the window is `[since, until)`; an agent counts on the day its pull request merged or closed, else on the day it was last stopped. Totals: spend, merged pull requests, **cost per merged PR** (all spend in the window, abandoned agents included, over the merged pull requests), the **share of merged PRs titled fix**, and the agents abandoned.

The bot posts a one-line digest once per ISO week in the main thread, `🤖 Last week: 4 PRs merged, $12.40 spent; 2 agents wait for you`, with a **Details** button for the figures: from Monday 09:00 Europe/Paris, at its first check, or at the first start later that week if it was down (the week is remembered in `telegram.json`). The figures cover the last full week against the one before: merged PRs, cost per merged PR, fix share, spend, the three costliest agents, and the agents waiting on you (idle or stalled); **Details** shows the week the digest was posted for, whenever you tap it. If the ledger cannot be read the bot says so once and tries again at the next check. The ledger is written by the MCP server and the bot, with no bot needed to read it.

## Daily brief

Every weekday morning, one Telegram message with what waits on you: your pull requests, the reviews asked of you, red CI, the Slack messages and Linear issues that need you, and your agents. A job that launchd starts sends it, so it needs neither the bot nor Tern to be running.

```sh
agent-bridge brief install         # writes ~/.agent-bridge/brief.json if it is missing, then schedules the job
agent-bridge brief status          # will it come? what did the last run do?
agent-bridge brief run --dry-run   # prints the brief; sends nothing and writes no state
agent-bridge brief run             # posts it now (once per date)
agent-bridge brief remove          # unschedules it; brief.json and the state are kept
```

It needs the bot paired once (`agent-bridge telegram`), its token in the Keychain (read at each run, the way the bot reads it), `gh` logged in to each account you list, and omp logged in to the Slack and Linear MCP servers you list.

**What you choose: `~/.agent-bridge/brief.json`.** It is yours alone: the job never writes it. `install` writes this template when the file is missing, and never overwrites it; edit it, then run `install` again so that launchd follows. A missing or invalid file is never replaced by defaults: the run says so in Telegram (once a day) and stops.

```json
{
  "time": "08:30",
  "days": ["mon", "tue", "wed", "thu", "fri"],
  "timezone": "Europe/Paris",
  "max_lines": 15,
  "max_cost": 0.5,
  "model": "auto:fast",
  "sources": {
    "github": { "accounts": ["merlin-naboo", "sashabriffaux-png", "merlinh0"] },
    "slack": { "mcp_server": "slack", "lookback_days": 7 },
    "linear": { "mcp_server": "linear" },
    "agents": {}
  }
}
```

- `time`, `days`, `timezone`: when launchd starts the job. launchd runs on the Mac's clock, so `install` refuses when the Mac is set to another zone. A run missed because the Mac slept happens once when it wakes; a day it was off is not made up.
- `max_lines`: at most this many lines in the message, the blank lines included (at least 6). What does not fit goes in this order: what moved without you, the top three (from the last), the first item, the agents' line, the blank lines; the line of each source that could not be read always stays.
- `max_cost`: required. USD for the whole brief, passed to `omp --max-cost`: the Linear read gets what the Slack read left. 0.50 is a ceiling, not a measurement.
- `model`: the model of the Slack and Linear reads and of the layout (an omp selector, or `auto:fast`, `auto:balanced`, `auto:frontier`); left out, omp's own default (the model policy's pick, when `config.json` has an allowlist). Three dry runs on 2026-12-12 cost $0.02 to $0.08 in all on `auto:fast`, of which the layout was $0.002 and 6.4 s over 73 items (`brief run --dry-run` prints what the layout run cost); the Slack read alone went past $0.50 on `auto:balanced` at medium thinking on 2026-12-11.
- `sources`: which of `github` (`accounts`), `slack` (`mcp_server`, and `lookback_days`: how far back a mention or a direct message still counts), `linear` (`mcp_server`) and `agents` to read. A source that is not listed is not read.

**What it says.** One message to the paired chat's main thread, in plain English, in this shape (a part with nothing to say is left out):

```text
☀️ Friday Dec 12 · mostly reviews today, nothing of yours is broken.

👉 First: review Add CSV export by Claire, CI green, waiting since yesterday.

Top 3
• Refresh token race on logout, CI red: unit
• Marc asks about the refund cap, mentioned you
• Login redirect loop, blocked

Moved without you
• Retry policy docs, approved
• CSV export of reports, in progress

🤖 1 agent needs you · $0.83 yesterday
+8 more · /brief
```

Each title is a link: the phone shows the words and never the address, and a pull request is its title, not `owner/repo#12`. After it come the author's first name when GitHub has one and a phone would not make it tappable (for a review asked of you; `secure-login.com` or `@helpdesk` as a profile name is left out), one status phrase (`CI red: lint`, `approved`, `mentioned you`, `blocked`) and, for what waited yesterday and still does, `waiting since yesterday` or `waiting 3 days`.
- **GitHub** is read with `gh`, each account with its own token, by plain code: your open pull requests, those you are asked to review by name (not through a team), and the CI of each. A review asked of you waits on you, and so does red CI on your own pull request.
- **Slack** (mentions of you, and direct messages you have not answered) and **Linear** (your issues In Progress or Blocked) are read by an omp run each.
- **Agents** come from agent-bridge's own state: each agent's last report, its pull request (state, CI, conflicts), what it cost since the last brief, and whether it waits for you (its turn ended, and its pull request is not merged or closed; a desk agent that has answered waits for nothing). They are one line, not items: how many need you, and what they cost since the last brief (`yesterday`, `since Fri`, or `in total` for the first brief).
- An item earns a place when it is new, when its status is not the one the last brief gave it (for an agent: when it did something since), or when it waits on you today. What is known, unchanged and not waiting earns none, and what closed (merged, answered, done) is dropped.
- **First** is the one item to do now, **Top 3** the next three that wait on you (`Next` when fewer), **Moved without you** what changed, or is new, and does not wait on you. What does not fit is `+8 more · /brief`, and the bot's `/brief` shows all of it: every item that earned a place, what waits on you first, then what moved, with its links, as it was read when the brief went out (pull requests not on the brief's lines are not read again), in as many messages as Telegram's length needs. Only the latest brief keeps its list.
- A source that could not be read is not "nothing": the brief ends with `⚠ Slack could not be read: <reason>`, keeps that source's bookmark and ledger, and never says "nothing new" about it. A source that was read, but with a call that failed on the way (a search that was rate limited), is `⚠ Slack was only partly read: 1 of 24 slack tool calls failed (search_public: ratelimited)`: the items it found are shown, but a short or empty list proves nothing, so its ledger and bookmark stay as they were and nothing is said to be closed or new about the rest. A GitHub account that could not be read, or a pull request that could not be read again, is said the same way. A call the read-only gate refuses (a tool its server does not vouch for as a read, such as Linear's `whoami`) is not a lost read and says nothing in the brief: it is kept in the run record (`refused`), in `brief status` and in the dry run's footer, and the prompts give the identity such a call would have fetched (assignee "me" for Linear; the user id in the Slack tools' descriptions).
- Just before it is sent, every pull request on a line is read again, live: one that merged or was reviewed since is dropped, the line says what is true now, and one that cannot be read again is left out and named. Nothing is asserted that was not verified.

**What a model does: the layout, and nothing else.** One omp run, over the items already read, under the same `model` and `max_cost` as the reads (what they left): it chooses the first item, the top three and the items worth a look among what moved, writes a shorter title for each (70 characters at most, no jargon) and one line on the day (the standfirst). It has no tool of any kind (`--no-tools --tools ""`: no built-in, MCP or extension tool, no memory), so it can neither read nor write anything; it is given the titles, status phrases and who wrote them, never an address, and the agents are not among its items. Its answer is strict JSON and is used only if it is exactly what was asked: every id one of the items and used once, the first and the top three among those that wait on you, what moved among those that do not, each text one line within its limit with no emoji, hidden character, address, @name, domain or file name (anything a phone would make tappable; a link is always the item's own). Anything else, or no answer (no omp, a model that cannot be used, a spent budget, a failed run), gives the same sections ranked by the rules that decided the places before (one line of each source in turn, each source's most pressing first), without the standfirst: the brief is never held back for want of a model. Which of the two it was, and why, is in `brief.log` (`layout by the model` or `layout plain, because …`), in the run record and in `brief status`. When a live read drops or changes a pull request the model chose, the next of its choices, then the rules, take the place.

**What it remembers: `brief-state.json`**, in the state directory, written only by the job:
- a **bookmark** per source: the time of the newest item read when a brief last went out. It moves only after Telegram confirmed the brief, and only when no line of that source was cut; a source that failed keeps it. It is the "since" of the agents' report; GitHub, Slack and Linear are read as they are now, so for them it is a record.
- a **ledger** of what the brief reported (not the agent ledger above), per source: a stable id (`owner/repo#12`, a Slack `channel:ts`, a Linear identifier, an agent's name), its last status, the first and last date. Only what a brief said enters it, and it changes only after Telegram confirmed.
- a **run record** per date: `sending` before the call, then `sent` with Telegram's message id, how the brief was laid out (`by the model`, or `plain, because <why>`), the calls the read-only gate refused (`refused`), the sources asked twice (`asked_again`), the items dropped for an id that cannot be verified (`dropped`) and, for the latest brief only, its full list (what `/brief` shows).

**Sending is idempotent per date.** A run that finds `sent` for today does nothing. One that finds `sending` with no id cannot know whether the brief went out (it ended inside Telegram's call), so it posts a short note and no second brief. When Telegram answers with an error (a 4xx), or the request never left the Mac (no network: DNS, a refused or timed-out connection, TLS), nothing was posted: the record says `failed` and the next run tries again (launchd starts the job once a day: run `agent-bridge brief run` yourself once the network is back). When the request was sent and no answer came (a timeout waiting for it, a dropped connection), or Telegram answers with a 5xx, the brief may be in the chat, so the next run posts the note. Two runs at once cannot both send (`brief.lock`). `brief run` prints one line to launchd's `brief.log`, never the brief.

**How Slack and Linear are read without being able to write.** One omp run in print mode per source, with: no built-in tool (`--tools ""`), only that MCP server (`--only-mcp`), no approval to answer, no skills, rules or context files, a session in a temporary directory that is deleted afterwards, and the desk agents' gate (`confirm_gate.ts`) in read-only mode, loaded with `--trusted-extension`, which stops omp before the model is called when the gate cannot load (`-e` would go on without it). In that mode the gate runs the MCP tools it can tell are reads, refuses everything else at once, and asks nobody (`AGENT_BRIDGE_GATE_MODE=read-only`). The prompt asks for a strict JSON list of `{source, id, title, url, status, waiting_on_user, at}`; one element that is not exactly that (an `https` link on `slack.com` or `linear.app` with a plain ASCII host and no backslash, since a browser reads `\` as `/` and would open another host; a time with its offset; the id of that source) makes the whole read unusable, and what the tools return is data, cleaned to one visible line. A Slack id whose message time is not Slack's own (ten digits, a dot, six digits that are not all zeros) is not an unusable answer but a message the brief cannot link to: the model cut the time short or padded it (on 2026-12-12 it padded 24 ids with `.000000` when only asked to answer again), and a link made from it points at no message. That item is dropped and counted (`dropped` in the run record, `brief status`, `dropped: id not verifiable` in the dry run's footer), the brief says nothing of it, the read is not taken for whole (nothing is closed, the bookmark stays), and only when every item of the answer is dropped is the read unusable (`⚠ Slack could not be read: every item of the answer was dropped: id not verifiable`). An answer counts only if a call of that server's tools worked (omp answers even when it could not connect), and one that came with a failed call is a partial read, never a complete one; an answer that cannot be used is asked for once more in the same session (`omp --continue`, with the same tools, gate and cap: `--max-cost` counts the whole session, as measured on 2026-12-12), with what was wrong with it and a way out (if its findings are not complete it says what is missing rather than answering `[]` or guessing: on 2026-12-12 a plain "answer again" had the model pad 24 Slack message ids with `.000000`), when a call worked and the cap leaves room, and one that still cannot be used names the failed calls too, since a rate-limited search leaves the model nothing to answer with. The prompts say that the user's identity needs no call (Linear: assignee "me"; Slack: the user id is in the tool descriptions), name the fields Linear's issue list accepts, and say that no file or attachment is to be opened (`read_file` takes an argument the model gets wrong).

**Limits.** Slack and Linear are read by a model: it can overlook an item (it comes back as new the day it finds it again) or answer with invalid JSON (it is then asked once more in the same session, with what was wrong; if that answer is not valid either, the source is unavailable that day). A call that failed and was retried successfully still makes the read partial: the brief cannot tell a retry that covered the failure from one that did not (on 2026-12-11, 1 of 6 healthy reads had one, and on 2026-12-12 4 of 8 Linear reads: `list_issues`, whose `fields` held a name the tool does not know, rejected by omp and sent again by the model; with the prompt naming the fields to ask for, 0 of 8, and each read took 6 s instead of 11). A read tool that fetches an address could be made to fetch it, as for desk agents.

The layout's words are checked for what they may not contain, not for being faithful: a rewritten title can be vaguer than the original, a standfirst says only what the model read in the items, and a rewrite that describes another item than the one it is linked to is not detected (the words are the model's, the link is the item's).

## Configuration

| Environment variable | Default |
|---|---|
| `AGENT_BRIDGE_HOME` | `~/.agent-bridge` (tasks, worktrees, sessions, the desk agents' directory and their confirmation requests, `config.json`, the daily brief's `brief.json`, `brief-state.json` and `brief.log`) |
| `AGENT_BRIDGE_ISOLATION` | ovnfs when installed, else git worktrees; `worktree` forces git worktrees |
| `AGENT_BRIDGE_TERN_SESSION` | `agents` |
| `AGENT_BRIDGE_TERN` / `AGENT_BRIDGE_OMP` / `AGENT_BRIDGE_CLAUDE` / `AGENT_BRIDGE_OVNFS` / `AGENT_BRIDGE_GH` / `AGENT_BRIDGE_FORGE` | auto-detected |
| `AGENT_BRIDGE_OMP_SESSIONS` | `~/.omp/agent/sessions` |
| `AGENT_BRIDGE_TELEGRAM_TOKEN` | read from the macOS Keychain (`agent-bridge-telegram`) |

**GitHub account per repository.** gh uses one active account for every repository. An agent instead pushes and opens pull requests as its repository's account, and the bot reads its pull request as that account too. The account is taken from:

1. `github_accounts` in `config.json`: `"owner/repo"` or `"owner"` → login, with `""` keeping gh's active account;
2. otherwise, the repository's commit email, when it is a GitHub noreply address (`<id>+<login>@users.noreply.github.com`).

The agent's tab gets that account's token in `GH_TOKEN`, fetched inside the tab so it never shows in a command line, and git is made to ask gh for credentials. If gh has no login for the account, the agent does not start: run `gh auth login`.

**Auto per repository.** `steward_auto` in `config.json` lists the repositories where the Telegram bot offers the `Auto` button, as `owner/repo`: `"steward_auto": ["merlinh0/agent-bridge"]`. Unset or empty, Auto exists nowhere. An entry that is not `owner/repo`, or a value that is not a list, is an error that turns Auto off everywhere (the bot logs it once), never a repository quietly left out. Read the security notes under [Telegram](#telegram) ("Auto is a trust decision") before listing one.

## FAQ

**How do I run several Claude Code or AI coding agents in parallel without conflicts?**
Each agent works in its own copy of the repository on its own branch, so file edits and commits never collide. Merge the branches you accept (`git merge agent/<name>` or a PR), then call `stop_agent(cleanup=True)`. With ovnfs, an agent's commits stay in its checkout until you bring them in: `ovnfs apply agent-bridge-<name> --branch agent/<name>` (`get_agent` prints the exact command).

**Can agents use GPT, Codex, local or other non-Anthropic models?**
Yes. The omp engine uses every model omp exposes on your machine. `list_models` shows them all, and the auto tiers mix vendors by price.

**Does it work with claude.ai in the browser?**
No. claude.ai only reaches public HTTPS MCP servers, which would mean exposing control of your terminal to the internet. Use Claude Desktop or Claude Code.

**What about tool approvals?**
Claude's own prompts before each tool call are covered in [Fewer approval prompts in Claude](#fewer-approval-prompts-in-claude). Inside an agent's session, agents follow your normal approval settings. When one is waiting, `capture_screen` shows it and `press_keys` answers it. `auto_approve=true` (`omp --auto-approve` / `claude --dangerously-skip-permissions`) removes the stops. It is refused until you run `agent-bridge auto-approve on` yourself; see [Security](#security).

**How is this different from Claude Code subagents?**
Subagents live inside one session and one checkout. agent-bridge agents are full, independent sessions you can watch and type into, each on its own branch and its own model, and they survive restarts. Existing sessions can be adopted.

**Claude Code asks "Do you trust this folder?"**
It asks once per repository. The agent stays in `starting` with a warning, and `press_keys(["Down", "Enter"])` answers yes.

## Security

The orchestrator reads text written by the agents (reports, diffs, terminal screens), so a hostile repository or web page could try to steer it through them. The server is built with that in mind:

- **Tool arguments are treated as untrusted.** Agent names are validated, session files must be real transcripts from the omp / Claude Code session stores, and nothing is passed through a shell or parsed as a command-line option.
- **`auto_approve` is off until you enable it** with `agent-bridge auto-approve on` in a terminal. No MCP tool can flip that switch.
- **Nothing is typed into a pane that no longer runs the agent.** If an adopted session exits and leaves your shell behind, the next message resumes the session in a new tab instead.
- **Cleanup never guesses.** `stop_agent(cleanup=True)` refuses when the agent's copy has uncommitted files or unmerged commits, or when it cannot check. Adopted sessions are never deleted.
- **State is private.** `~/.agent-bridge` is created with owner-only permissions.

What it does not protect against:

- **Agents run as you.** An agent can do whatever its engine's approval settings allow, in the repository you point it at. Only start agents on repositories you trust.
- **The model policy is a rule for the orchestrator, not a sandbox.** The orchestrator can change it with `set_model_policy`, and an adopted session keeps the model it already runs on.
- **Approving a prompt with `press_keys` runs that command.** Read the screen first.
- **A desk agent reads local files freely, and its web search is not confirmed.** It can read files on your Mac, and a web search sends its query to a search provider: a hostile page or message could try to make it put what it read (a file, a message) into a search. Confirmation covers MCP tools and what `read` can fetch, and goes by omp's description of each tool and by its name: a server that marks a write as read-only (`readOnlyHint: true`) under a read-looking name would not ask.

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button on the repository's Security tab.

## Limitations

- **ovnfs isolates files, not processes.** Like a git worktree, it is not a sandbox. Files git ignores, such as `.env`, are visible to the agent; what it writes there stays in its checkout.
- **Claude Code as an engine is less tested than omp.** Starting, reading state and sending keys were checked live; a full Claude Code turn was not.
- **A live Claude Code pane does not say which session it runs.** The bridge takes the session id from the command line when there is one, otherwise the most recent transcript of that directory, and refuses when several were active recently.
- **State is read from the transcript.** An agent waiting on a dialog stays `working`; the warning after 90 s without activity is the signal to look at its screen.
- **Auto tiers rank models by price.** Price is a proxy for capability, not a benchmark; pin a model per tier when you disagree.

## Troubleshooting

Run `agent-bridge doctor` first.

| Symptom | Fix |
|---|---|
| Tools missing in Claude Desktop | Quit (⌘Q) and reopen Claude Desktop; check `agent-bridge doctor` |
| `tern CLI not found` / Tern errors | Open Tern |
| `Tern has no window open, so a new tab would be shown nowhere` | Open a Tern window. From a Tern pane, tabs open in that pane's window. From outside one (Claude Desktop, a launchd job) the bridge names the window itself: the open one that holds the `agents` session, else the first open one. Tern's own default is the first window, and once you have closed it Tern keeps its sessions and shows them nowhere: an agent started there runs, and nothing could list it |
| Agent stuck in `starting` | `capture_screen`: a login, trust or startup dialog |
| Agent `working` with a warning | `capture_screen`: probably an approval, which `press_keys` answers |
| `not allowed by the model policy` | `get_model_policy`, then pick an allowed model or change the policy |
| `auto_approve is disabled` | Run `agent-bridge auto-approve on` in a terminal, if you want agents to run tools without asking |
| `wait_for_agents` timed out | Expected: it returns within the MCP call limit; call it again |
| A desk agent waits for you and nothing reaches the phone | The Telegram bot is not running: start `agent-bridge telegram`. After 30 minutes the call is refused and nothing is sent |
| A desk agent fails to start with "confirmation gate did not load" | omp could not load `confirm_gate.ts`: run `omp -e <the path in the error>` in a terminal to see why. The tab was closed and nothing was typed into it |
| No `Auto` button on a pull request's lines | Its repository is not in `steward_auto` in `config.json`, or the list cannot be read (the bot logs why, once): see [Auto per repository](#configuration) |
| Nothing arrives in the `forge` topic | `agent-bridge doctor` says whether forge is found; the bot and forge must see the same `$XDG_STATE_HOME` (else both use `~/.local/state/forge`), and the bot must have been restarted since this feature |
| A forge item says `⚠ … To retry, run on the Mac: forge inbox apply <id>` | forge failed, or was stopped: the message says why, with its exit code. Fix that, then run the command (forge tries a failure again, and never a success twice), or tap the same button again when the buttons are still there |
| No brief this morning | `agent-bridge brief status` says whether launchd has the job and how the last run ended; `~/.agent-bridge/brief.log` has what it printed. `Brief … not sent: …` in the chat says what to fix in `brief.json` |
| `Slack unavailable this run: no slack tool call worked …` | omp's login to that MCP server is no longer valid: log in to it again in omp. The brief names the source every day until it reads again |
| `agent-bridge brief install` refuses: "this Mac is set to …" | launchd runs on the Mac's clock: set the Mac to the `timezone` of `brief.json`, or change that |

## Development

```sh
uv run --group dev pytest
uv run --group dev ruff check src tests
node --test tests/ts/*.test.ts   # the desk agents' confirmation gate (Node 22+)
uv run agent-bridge serve      # stdio MCP server
```

Issues and pull requests are welcome.

## License

[MIT](LICENSE)
