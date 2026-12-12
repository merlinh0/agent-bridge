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
  Messages are short: a finished agent is one line (`✅` and the first line of its Report) with Report / Diff /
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
- `ship_agent` (MCP tool), the Ship button on a finished agent's Telegram line and `/ship [agent]`: the agent pushes
  its branch and opens a draft pull request (`gh pr create --draft`, in the repository's PR conventions), then ends its
  turn with the PR's URL. Refused while the agent works, without a git branch of its own, and on the repository's main
  branch; the orchestrator ships only when the user asks.
- Each agent pushes and opens pull requests as its repository's GitHub account, not gh's active one: `github_accounts`
  in `config.json` ("owner/repo" or "owner" → login), else the login in the repository's noreply commit email. The
  token is fetched inside the agent's tab (never on a command line) and git is made to use it; the bot reads the
  pull request as the same account. Without a gh login for the account, the agent does not start.
- Telegram follows a shipped agent's pull request, reading the newest one of its branch in the repository (not a
  fork's, not one closed before the last shipping) with `gh`: one agent per check, once a minute each, every five
  minutes while `gh` keeps failing. It posts one line in the agent's topic per change: opened (`🔀 Draft PR opened: <title>`
  with a Preview button), preview ready, CI passed or failed (Fix CI), new comments from Cursor Bugbot or Naboo's AI Review (Fix), merged or closed. Fix and Fix
  CI type the findings into the agent's session as review findings to weigh, with a request to fix what is real and
  push to the same branch. What was announced is kept in `telegram.json`, so a restart does not repeat it.
- Screenshots for front-end work: each agent saves PNGs of the views it changed, at desktop and mobile width, in
  `~/.agent-bridge/screenshots/<agent>/` (outside its checkout) and names in its Report the views it could not reach.
  The bot sends the new ones after the finished line, as one album of up to 10, through a multipart upload whose
  errors never contain the bot token. What Telegram would not take as a photo (over 10 MB, or too big or too long a
  shape) is named in a warning, and a photo it refuses does not sink the others of its album. The directory and its
  files are opened without following links.
- Desk agents: `start_agent(repo=None)` starts an omp agent with no repository, for the MCP servers you configured
  (Slack, Linear, HubSpot, …) and web search, with four built-in tools (`read`, `grep`, `glob`, `web_search`) and no
  shell. `confirm_gate.ts`, an omp extension, judges every call. An MCP tool runs at once only when omp's own
  description of it says it does not write (read-only hint not `false`) and its name starts with a read verb (or is
  HubSpot's `tool_guidance`); an unknown first word, a read that goes on to write (`get_or_insert_row`) and a name
  with no description to go by ask.
  Every other MCP call waits until you tap **Send** in Telegram, and so does a `read`, `grep` or `glob` of a web
  address or any other non-local target. Any other tool is refused, omp's `report_issue` (Auto-QA upload) included,
  which is also switched off. A web search runs at once, and its query leaves the machine.
- The bot posts the whole call in the agent's topic with Send / Cancel buttons: nothing is cut (long calls come
  as several messages, the buttons under the last), nested arguments and those past the twentieth included. Over
  12 000 characters only Cancel is offered. Characters that draw nothing (zero-width, bidirectional, tag, variation
  selector, controls) show as `⟨U+XXXX⟩`, and links are not previewed. The headline is `🆘 Needs your OK: slack · send
  message`; at your tap a line says ✅ Approved, sending now… or ✅ Cancelled, nothing was sent, then ✅ Sent or ⚠ Failed once
  the call has ended (the gate records it in `<id>.result`), or ⚠ Expired. A
  cancelled call is not retried; no answer in 30 minutes, a stopped bot or any error refuses the call.
- A desk agent gets its task only once its gate has loaded: the task is typed into the tab after the gate wrote
  `<agent>.ready`, never put on the command line, and a gate that does not load within 30 seconds closes the tab and
  fails `start_agent`. A message to a running desk agent is typed only when that file belongs to the process in the
  tab; otherwise the session is resumed in a new tab first.
- The orchestrator sends anything outside a repository (Slack, Linear, HubSpot, the web) to one desk agent named
  `desk`. Node tests for the gate run in CI (`node --test tests/ts/*.test.ts`).
- Steward, on the pull request follow-up: a `⚠ Conflicts with main` line with a **Merge base** button when GitHub reports
  a conflict with the base branch (unknown, while GitHub works it out, is not "no conflict"), then `✅ No conflicts with main
  any more`. Merge base types into the agent's session: fetch and merge the base (never rebase, never force-push), resolve the
  conflicts keeping the intent of both sides, run the repository's checks, push to the same branch; if the two intents cannot both
  hold the agent aborts and says what clashes.
- Steward Auto: a per-pull-request switch (the `Auto: off` button, off by default, off again on a new pull request) offered only
  for repositories listed in `steward_auto` in `config.json`: a conflict, red CI and new Bugbot or AI Review comments are then handed
  to an idle agent without a tap, as the buttons do, one request per check (conflict, then CI, then comments), and a conflict or CI
  failure once per head commit (a base branch that moves on does not ask again for the same head commit). Each issue (conflict by base commit, check by name, finding by reviewer, file and title) is handed
  over three times at most, taps counted and never reset, then one `🆘 Needs you: CI lint, tried 3×` line; a tap after that says how
  many times it was tried. Taking a repository off `steward_auto`, or an unreadable list, turns Auto off. When the agent's checkout
  has `.claude/skills/steward/SKILL.md`, every request tells the agent to read it first. The switch, attempts and hand-overs are
  kept in `telegram.json` and dropped with the agent. `pr_status` also reports the pull request's head, base and conflict state.
- forge's inbox on the phone: the items forge leaves in `inbox/` of its state directory (`$XDG_STATE_HOME/forge`, else
  `~/.local/state/forge`: where forge writes it) are posted once each in a `forge` topic as one title line (`📋 Add checklist
  item: money in floats`; ⚠ for an alert, 💬 for a report), with **Approve** and **Reject** when the item has actions and
  **Details** when it has a body, which posts the body as plain text (hidden characters shown as `⟨U+XXXX⟩`, links not previewed).
  A tap checks the item still holds what was posted (a rewritten one is posted again and nothing is
  applied), writes `<id>.answer`, runs `forge inbox apply <id>` from the home directory in the background (the message says 🤖 Applying… and the bot keeps
  answering; one apply per item, 10 minutes at most, then it is stopped with what it started) and edits the message with ✅
  and forge's message, or ⚠ with its message, exit code and last stderr line. A bot stopped meanwhile (Ctrl-C, SIGTERM, SIGHUP) stops forge with it, and
  the next one shows forge's result if it wrote one, else ⚠ with how to retry, and the buttons come back; a bot killed outright leaves
  forge running, which the next one finds with `pgrep` and waits for instead of starting a second apply. An applied item shows its outcome again, an answered but unapplied one keeps its buttons for a retry, and items are read
  as untrusted files (exact names, no links, bounded sizes, every field checked). Posted items are kept in `telegram.json` until
  forge prunes them. `agent-bridge doctor` reports whether forge is found; `AGENT_BRIDGE_FORGE` points at it.
- Agent ledger: one JSON line per agent in `~/.agent-bridge/ledger.jsonl` (cost and tokens from its omp session files,
  subagents and side calls included, wall time, models, outcome `merged` / `closed` / `shipped` / `abandoned` / `desk` /
  `unknown`, pull request number, URL, title and `fix`; only a pull request the bridge shipped is an agent's: one never shipped is
  `abandoned`, whatever its branch name finds), written when an agent is stopped or forgotten (a line that cannot be written, say an adopted session whose transcript is
  gone, is logged and reported in `stop_agent`'s result as `ledger: not written: …`, and never keeps the agent from being stopped)
  and when its pull
  request changes state, and kept up to date by the bot for stopped agents whose pull request is still open.
  `agent-bridge ledger [--since DAY] [--until DAY] [--format md|json]` prints per-agent and per-merged-PR cost and time,
  cost per merged PR, the fix share of merged PRs and the agents abandoned (Europe/Paris days, `[since, until)`).
- Telegram: a weekly digest in the main thread, once per ISO week (Monday from 09:00 Europe/Paris, or the first start that
  week): one line (`🤖 Last week: 4 PRs merged, $12.40 spent; 2 agents wait for you`) and a **Details** button for merged PRs,
  cost per merged PR against the week before, fix share, the three costliest agents, agents waiting
  on you. `pr_status` now also returns the pull request's `title` and `closed_at`.
- `agent-bridge brief run | install | remove | status`: a daily brief on Telegram, from a launchd job that needs neither the bot
  nor Tern. Weekdays at 08:30 (Europe/Paris) by the template `install` writes to `~/.agent-bridge/brief.json` (which the job never
  writes, and which is never replaced by defaults: when it is missing or invalid the run says so in Telegram and stops): your
  open pull requests, the reviews asked of you and red CI across your gh accounts (plain code, each account with its own token),
  the Slack mentions and direct messages you have not answered, your Linear issues In Progress or Blocked (one omp run each:
  no built-in tool, one MCP server, the desk gate in read-only mode loaded with `--trusted-extension`, strict JSON whose links must
  be `https` on slack.com or linear.app with a plain ASCII host and no backslash, an answer
  counted only when a call of the server's tools worked, and one that came with a failed call (a rate-limited search, a call the gate
  refused) shown as `partly unavailable`, never as nothing, with its ledger and bookmark kept), and your agents (last report, pull request, cost since the last
  brief, whether they wait for you), in at most `max_lines` lines. An item earns a line when it is new, changed or waits on you
  (`still waiting, day N`); closed items are dropped; every source gets lines in turn and the rest is a count line; a source
  that could not be read keeps its bookmark and ledger and is named in a last line, never read as "nothing". Pull requests are
  read again, live, just before sending. One brief per date: the run record says `sending` before the call and `sent` with
  Telegram's message id after, the ledger and bookmarks change only then, a run that finds `sending` without an id posts a note
  instead of a second brief, except after a send that never left the Mac (no network), which is recorded `failed` so that the next
  run sends the brief (`TelegramError.reached` is False only for a failure while connecting). `max_cost` (USD, required) caps the omp reads of a whole brief. `--dry-run` prints the brief and
  writes nothing. `install` refuses when the Mac is not set to the zone of `brief.json`.
- The daily brief reads on a phone in the shape the user chose, in plain English: `☀️ Friday Dec 12 · the day in a line`, then
  `👉 First:` one item, `Top 3`, `Moved without you` (what changed while you were away and does not wait on you), one line for the
  agents (`🤖 1 agent needs you · $0.83 yesterday`) and `+8 more · /brief`. A title is the link (no address, no `owner/`), with the
  author's first name when GitHub has one and one status phrase; a source that could not be read ends the brief with its `⚠` line
  (`could not be read`, or `was only partly read`). `max_lines` counts the blank lines too. One omp run with no tool at all
  (`--no-tools --tools ""`), under the same `model` and `max_cost` as the reads, chooses the first item, the top three and what
  moved, and writes the standfirst and shorter titles (70 characters at most), as strict JSON checked against the items: every id
  one of them and used once, first and top three wait on you, what moved does not, one line of words with no emoji, hidden
  character or address. A link is always the item's, and the model never sees one. Any other answer, or none (no model, no budget,
  a failed run), is the same sections ranked by the rules that were already there, without the standfirst: the brief is never held
  back, and the reason is in `brief.log`, the run record and `brief status`. A pull request that the live read drops or changes is
  replaced from the model's other choices, then from the rules. `/brief` in the bot shows today's full list, from the run record
  (which keeps it for the latest brief only), in messages under Telegram's length; `--dry-run` also prints where each link goes.
  The bookmark, ledger, idempotent send, named failures, live re-read and read-only gate are as they were. `Item.detail` is gone:
  an agent's cost is `Item.cost`, and what a line says is `phrase`, `who` and `review` (never part of the ledger's `status`).
- `confirm_gate.ts` has a read-only mode (`AGENT_BRIDGE_GATE_MODE=read-only`) for runs nobody can answer: an MCP tool that reads
  runs, every other call is refused at once, and no request file is ever written.
- Tern from outside a pane (Claude Desktop, a launchd job): the `tern` CLI then takes the first window, which is not open once
  the user has closed it: Tern keeps its sessions and no window shows them, so a tab made there ran and `scan` never listed it
  (and with one open window other than the first, `scan` read the closed one and saw no agent). `spawn_tab` now names the open
  window (the one that holds the session, else the first open one; none open is an error) and `scan` reads each window by its
  key. Inside a pane nothing changes.
- One bot at a time is now a lock the running bot holds (`flock` on `telegram.pid`, `botlock.py`), not a pid checked with
  `kill -0`: after a crash or a power cut the file kept a pid that some other live process could have taken by the next start
  (likely at login), and the bot then refused to start, and `--unpair` to run, until someone deleted the file. The kernel drops
  the lock however the bot ends, and the old check also depended on a `finally` that `kill -9` never runs.
- The bot started with no terminal (what launchd does): an unpaired bot refuses to start and says why (its pairing code would
  only reach a log nobody reads, and pairing closes after 10 minutes), after taking the lock, so a second bot is still told that
  one runs. When its output is a file or a pipe every line starts with the time (ISO 8601, UTC offset), and it logs `Starting the
  bot (pid …)` and what stopped it (`Stopped by SIGTERM.`). On a terminal nothing changes but the first line.
- `agent-bridge telegram install | remove | status`: the bot as a launchd job, `caffeinate -s agent-bridge telegram` (the Mac stays
  awake on AC power only; caffeinate execs the bot, so SIGTERM reaches it and its exit code is the job's), started at login and
  again 30 s after a failure, not after a clean stop, `ExitTimeOut` 15 s, log `telegram.log`. `install` refuses when the bot is not
  paired, has no token in the Keychain, or a bot runs outside launchd (`botlock` also recognises a bot of the version before the
  lock, by its command line), then waits until the bot logs that it is connected, or shows the end of its log when it stopped.
  `launchctl bootout` returns before the job is gone and a `bootstrap` then fails, so unloading waits for it (the brief's job too).
  The launchd environment now also carries `AGENT_BRIDGE_TERN`, `_TERN_SESSION`, `_CLAUDE`, `_OVNFS`, `_FORGE`, `_ISOLATION`,
  `_OMP_SESSIONS`, `CLAUDE_CONFIG_DIR` and `XDG_STATE_HOME` when the installing shell sets them, for the brief's job as well.
- The bot no longer stops listening when Tern is not open (a launchd job starts before the user has opened it): `poll()` ran `tick()`
  before handling the updates, `tick()` raised, the offset never advanced and every message, forge tap and Send tap was fetched
  again and dropped until Tern came back, then all ran stale. `tern.scan` and `spawn_tab` raise `TernClosed` when Tern cannot be reached
  or has no window; the bot logs the outage once (and once when it is over), still handles the updates, answers what needs Tern with
  `⚠ Tern is not open: …`, and does not announce the agents it finds when Tern opens (a bot started with Tern closed takes them as its
  starting point). The periodic checks wait for Tern.
- A start that fails once its tab exists (an agent whose record cannot be saved, a desk agent whose task cannot be given) closes that
  tab in the window it is in, looked up like everywhere else: the cleanup passed no window, which outside a Tern pane is the CLI's
  default, not the window `spawn_tab` chose, so the tab stayed. When Tern cannot be read the tab stays and the start's own error is
  the one reported.
- `telegram install` waits for the bot's `Listening.` line after its own `Starting the bot (pid N)` (N is the job's pid), not for
  `Telegram bot @…`: that line is logged right after getMe, before the commands are registered and Tern is read, so a bot that failed
  there was reported as running. A line of another start (the job it replaced, a restart) does not count.
- `telegram install` checks the token the way the job will read it, from the Keychain only: it read `AGENT_BRIDGE_TELEGRAM_TOKEN` from
  the installing shell, which the plist (rightly) never carries, so a bot with its token only there passed the check, was installed,
  and failed to start every 30 s.
- `telegram.log` and `brief.log` are capped when their job starts: over 1 MiB (unmeasured, about 10 000 stamped lines) the log is copied
  to `<log>.1` (one copy is kept) and emptied in place, because launchd holds it open for appending and a rename would send every later
  line to the renamed copy. It happens only when the job's stdout is that file, a log that cannot be copied is left whole, and nothing
  caps it between two starts. `telegram install` now reads only the part of the log written since it began, not the whole file at
  each of its polls.
- Every Telegram message is built to be read on a phone in a second (`style.py`): one emoji from a fixed set of nine (✅ done,
  ⚠ problem, 🆘 needs you, 🔀 pull request, 💬 message, 📋 ticket, 🤖 agent, 👉 first thing, ☀️ brief header) and one short
  English sentence (about 90 characters before a link). Details are behind a button (Report, Details, Prompt), links ride on
  words (never a raw URL), a pull request is its title or `repo#N` (never `owner/repo`), there are no state names, and an agent's
  name is in bold only outside its own topic. `tests/fixtures/messages/` holds the exact text each kind of message renders to,
  and a test holds every one of them to these rules (`UPDATE_SNAPSHOTS=1` rewrites them: read the diff). Wording changes:
  a finished line drops the diffstat (the Diff button has it), Steward lines read `🤖 Auto: fixing CI: lint (try 1 of 3)`,
  desk requests start with `🆘 Needs your OK:` and have Send / Cancel buttons (were Envoyer / Annuler), a forge card is one
  title line with a Details button, and the weekly digest is one line with Details. An agent's status carries a plain `alert`
  next to the technical `warning`.
- A new agent is announced in its topic (`🤖 Started: <goal>`) with a **Prompt** button that sends the whole task as plain
  text, read from the agent's stored record, so it works after a restart. Agents present when the bot starts, the orchestrator
  and adopted sessions are not announced; the announced ones are kept in `telegram.json`. Every brief the orchestrator writes
  begins with `## User request (verbatim)` (the user's own words, every message that shaped the task, untranslated), and
  `start_agent` asks every caller to begin its task that way; an agent whose task has that section checks its final work
  against it, ask by ask, and says in its Report which are done.
- Telegram: a line that has to cut its reason (a report that could not be read, why Auto could not hand something over, any
  error) keeps all of it behind a **Details** button, until the bot restarts, and in the bot's log; the line that says Auto
  gave up on several issues says how many, and **Details** lists them. A forge item whose apply failed or was stopped gets its
  buttons back as the keyboard Telegram takes, **Details** included.
- Brief: a call the read-only gate refuses (a tool its server does not vouch for as a read, such as Linear's `whoami`) is no
  longer a failed read: it is kept apart (`refused` in the run record, `brief status`, the dry run's footer) and no `⚠` line
  follows. The Linear and Slack prompts give the identity they need without such a call.
- Brief: a Slack or Linear answer that cannot be used (not JSON, an item that is not what was asked) is asked for once more in
  the same omp session (`--continue`: same tools, same read-only gate, the same cap, which counts the whole session) with
  what was wrong with it, when a call worked and the cap leaves room; if that answer is no better, the source is unavailable as
  before ("…, even after asking again"). The run record (`asked_again`), `brief status` and the dry run's footer say which
  sources needed it. The Slack prompt says not to open files or attachments (`read_file` failed on its `file_id` argument).
- Brief: the Linear prompt names the fields to ask the issue list for (`title`, `url`, `status`, `statusType`, `labels`,
  `updatedAt`). Without it the model passed a name the tool does not know on 4 of 8 real reads (2026-12-12), and each of those
  ended with "Linear was only partly read"; with it, 0 of 8, and a read takes 6 s instead of 11.
- Brief: a Slack item whose id is not a real message time (`digits.6digits`, not all zeros: the model cut it short or padded it,
  and the link made from it points at no message) is dropped and counted, quietly: `dropped` in the run record, `brief status`
  and `dropped: id not verifiable` in the dry run's footer. The read is then not taken for whole (nothing is closed, the
  bookmark stays), and the brief shows a `⚠` line only when every item of the answer was dropped.
