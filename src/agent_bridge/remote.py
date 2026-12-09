"""Drive the agents from a phone: a Telegram bot in front of the orchestrator.

- Plain text, and voice notes transcribed on this machine, go to the orchestrator session
  (orchestrator.py), which plans and starts agents. Replies longer than 500 characters are cut, with a
  More button for the rest.
- Each agent has its own forum topic in the private chat (created when the bot first sees it; if Telegram
  refuses topics, everything stays in the main chat). Text and voice written in a topic go to that agent,
  and /report, /diff, /screen there need no argument.
- Commands read or message one agent directly: /status, /report, /diff, /screen, /to.
- When an agent finishes its turn the bot posts one line in its topic (✅ name: summary · changes), with
  buttons for the full report, the diff and the screen.

Only one Telegram account controls the bot: the one that sends the pairing code printed in the
terminal. Messages from anyone else, and from group chats, are ignored.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import store
from .agents import BUSY
from .telegram import MAX_FILE, TelegramError, Transport, chunks
from .voice import MAX_SECONDS

POLL_SECONDS = 10  # long-poll length; also how often agents' states are checked
RETRY_SECONDS = 5
PAIRING_SECONDS = 600
PAIRING_ATTEMPTS = 5
SUMMARY_MAX = 200  # a finished agent's one-line summary
REPLY_MAX = 500  # an orchestrator reply longer than this is cut; the More button posts all of it
MAX_TOPIC_NAME = 128  # Telegram's limit
TOPIC_SETTINGS = {"has_topics_enabled": True, "allows_users_to_create_topics": False, "has_topic_sidebar": True}
MAX_VOICE_SECONDS = MAX_SECONDS  # longer notes are refused before download: transcription blocks the poll loop
DELIVERED = "👀"  # reaction on a message the orchestrator or an agent received; its reply follows
ORCHESTRATOR = "orchestrator"
FATAL_STATUSES = (401, 404)  # the token is wrong or revoked: retrying cannot help

COMMANDS = [
    ("status", "Every agent and its state"),
    ("report", "[agent] Its full report"),
    ("diff", "[agent] Files it changed"),
    ("screen", "[agent] What its tab shows"),
    ("to", "<agent> <message> Message one agent"),
    ("help", "How to use this bot"),
]

HELP = """Write anything to talk to the orchestrator: give it a goal, approve its plan, ask for changes.
Each agent has its own topic: write there to talk to that agent.

/status – every agent and its state
/report [agent] – its full report
/diff [agent] – the files it changed
/screen [agent] – what its tab shows (approvals, dialogs)
/to <agent> <message> – message one agent directly
In an agent's topic, /report, /diff and /screen need no agent name.

Messages are one line: when an agent finishes you get ✅ name: summary · files changed, with buttons for Report, Diff and Screen. Long orchestrator replies are cut: tap More for the rest.
Voice notes work too: they are transcribed on the Mac. 👀 on your message means it was delivered."""

NOT_PAIRED = "This bot is not paired yet. Send the 6-digit code shown in the terminal where `agent-bridge telegram` runs."


@dataclass(frozen=True)
class Backend:
    """What the bot can do on this machine. The live one is in `live_backend`; tests pass fakes."""

    statuses: Callable[[], list[dict]]
    report: Callable[[str], dict]
    diff_stat: Callable[[str], str]
    screen: Callable[[str], str]
    message_agent: Callable[[str, str], str]
    message_orchestrator: Callable[[str], str]
    download: Callable[[str], bytes]  # a Telegram file path → its bytes
    transcribe: Callable[[bytes], str]  # a voice note → text; raises RuntimeError naming what is missing


def live_backend(server_command: list[str], download: Callable[[str], bytes]) -> Backend:
    from . import agents, orchestrator, server, tern, voice

    def transcribe(audio: bytes) -> str:
        # Looked up on each note, so `agent-bridge voice setup` takes effect without restarting the bot.
        transcriber = voice.find(str(store.read_config().get("voice_language") or "auto"))
        if transcriber is None:
            raise RuntimeError("voice notes need local transcription on the Mac: " + "; ".join(voice.missing()))
        return transcriber(audio)

    return Backend(
        statuses=lambda: agents.statuses(None),
        report=lambda name: agents.report(store.load(name), tern.scan()),
        diff_stat=lambda name: agents.diff(store.load(name), stat_only=True),
        screen=lambda name: server.capture_screen(name, lines=40),
        message_agent=lambda name, text: server.send_message(name, text)["delivered"],
        message_orchestrator=lambda text: orchestrator.send(text, server_command),
        download=download,
        transcribe=transcribe,
    )


@dataclass
class Settings:
    user_id: int | None = None
    chat_id: int | None = None
    offset: int = 0
    topics: dict[str, int] = field(default_factory=dict)  # agent name → message_thread_id of its topic

    @classmethod
    def load(cls, path: Path) -> Settings:
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            settings = cls(data.get("user_id"), data.get("chat_id"), data.get("offset", 0), data.get("topics", {}))
        except (ValueError, AttributeError) as e:
            raise RuntimeError(f"{path} is corrupt ({e}); delete it and pair again") from e
        if (
            not all(isinstance(v, int) or v is None for v in (settings.user_id, settings.chat_id))
            or not isinstance(settings.offset, int)
            or not isinstance(settings.topics, dict)
            or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in settings.topics.items())
        ):
            raise RuntimeError(f"{path} has unexpected values; delete it and pair again")
        return settings

    def save(self, path: Path) -> None:
        store.write_json(path, {"user_id": self.user_id, "chat_id": self.chat_id, "offset": self.offset, "topics": self.topics})


class Bridge:
    def __init__(
        self,
        api: Transport,
        backend: Backend,
        settings_path: Path,
        log: Callable[[str], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.api, self.backend, self.settings_path, self.log, self.clock = api, backend, settings_path, log, clock
        self.settings = Settings.load(settings_path)
        self.pairing_code: str | None = None
        self.pairing_deadline = 0.0
        self.pairing_failures = 0
        self.seen: dict[str, str] = {}
        self.warned: set[str] = set()
        self.topics_enabled = True  # False once Telegram refuses topics: everything then goes to the main chat

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self.settings.user_id is None:
            self.pairing_code = f"{secrets.randbelow(10**6):06d}"
            self.pairing_deadline = self.clock() + PAIRING_SECONDS
            self.log(
                f"Pairing code: {self.pairing_code}. Send it to your bot from Telegram within {PAIRING_SECONDS // 60} minutes."
            )
        self.api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]})
        try:
            self.api("setMySettings", TOPIC_SETTINGS)
        except TelegramError as e:
            if e.status in FATAL_STATUSES:
                raise
            self.topics_enabled = False
            self.log(f"Topics are not available ({e}); every message goes to the main chat.")
        statuses = self.backend.statuses()
        self._sync_topics(statuses)
        for status in statuses:
            self.seen[status["name"]] = status["state"]
            if status.get("warning"):
                self.warned.add(status["name"])

    def run_forever(self) -> None:
        self.start()
        self.log("Listening. Stop with Ctrl-C.")
        while True:
            try:
                self.poll()
                self.tick()
            except TelegramError as e:
                if e.status in FATAL_STATUSES:
                    raise
                self._pause(str(e))
            except (RuntimeError, ValueError, OSError) as e:
                # Tern restarting or an unreadable agent record must not take the phone's only link down.
                self._pause(f"checking the agents failed: {e}")

    def _pause(self, why: str) -> None:
        self.log(f"{why}; retrying in {RETRY_SECONDS}s")
        time.sleep(RETRY_SECONDS)

    def poll(self, timeout: int = POLL_SECONDS) -> None:
        updates = self.api(
            "getUpdates", {"offset": self.settings.offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        )
        if not isinstance(updates, list) or not updates:
            return
        # Post what finished before acting on new messages: a message to the orchestrator would make it
        # busy again and hide the reply it just finished.
        self.tick()
        for update in updates:
            # Acknowledge first: an update that makes a handler fail is not replayed forever,
            # and a command that acts (a message to an agent) is never run twice.
            self.settings.offset = update["update_id"] + 1
            self.settings.save(self.settings_path)
            self.handle(update)

    # ------------------------------------------------------------ incoming

    def handle(self, update: dict) -> None:
        callback, message = update.get("callback_query"), update.get("message")
        source = callback or message
        if not source:
            return
        origin = callback["message"] if callback else message  # the message the button sits on
        chat = origin.get("chat", {})
        sender = source.get("from", {}).get("id")
        if chat.get("type") != "private":
            return  # in a group, other members would see the agents' reports
        if self.settings.user_id is None:
            self._pair(sender, chat.get("id"), None if callback else message.get("text"))
            return
        if sender != self.settings.user_id:
            self.log(f"Ignored a message from Telegram user {sender}: not the paired account.")
            return
        here = self._agent_in(origin.get("message_thread_id"))
        if callback:
            try:
                self.api("answerCallbackQuery", {"callback_query_id": callback["id"]})
            except TelegramError as e:  # too old after a restart: the button press itself still counts
                self.log(f"Could not acknowledge a button press ({e}); running it anyway.")
            action, _, name = str(callback.get("data", "")).partition(":")
            self._run(action, name, here=here)
        elif isinstance(text := message.get("text"), str):
            self._text(text, message.get("message_id"), here)
        elif isinstance(media := message.get("voice") or message.get("audio"), dict):
            self._voice(media, message.get("message_id"), here)
        else:
            self.send("Only text and voice messages are supported.", agent=here)

    def _voice(self, media: dict, message_id: int | None, here: str | None) -> None:
        """Transcribe on this Mac, then treat it as typed text: the 👀 reaction is the only acknowledgement."""
        try:
            if int(media.get("duration") or 0) > MAX_VOICE_SECONDS:
                raise RuntimeError(f"this recording is longer than {MAX_VOICE_SECONDS // 60} minutes; split it or type it")
            if int(media.get("file_size") or 0) > MAX_FILE:
                raise RuntimeError("this recording is larger than the 20 MB a bot can download")
            file = self.api("getFile", {"file_id": media["file_id"]})
            text = self.backend.transcribe(self.backend.download(file["file_path"]))
        except (RuntimeError, OSError, ValueError, KeyError, TypeError) as e:
            self.send(f"⚠ {e}", agent=here)
            return
        self._plain_text(text, message_id, here)

    def _pair(self, sender: int | None, chat_id: int | None, text: str | None) -> None:
        code = self.pairing_code
        if sender is None or chat_id is None:
            return
        if code is None or self.clock() > self.pairing_deadline:
            self.log("A pairing message arrived but no code is valid; restart `agent-bridge telegram` for a new one.")
            return
        attempt = (text or "").strip()
        if not re.fullmatch(r"[0-9]{6}", attempt):
            # /start, /status and the like are not guesses: explain instead of spending an attempt.
            self.api("sendMessage", {"chat_id": chat_id, "text": NOT_PAIRED})
            return
        if not secrets.compare_digest(attempt, code):
            self.pairing_failures += 1
            self.log(f"Wrong pairing code ({self.pairing_failures}/{PAIRING_ATTEMPTS}).")
            if self.pairing_failures >= PAIRING_ATTEMPTS:
                self.pairing_code = None
                self.log("Too many wrong pairing codes: pairing is closed. Restart `agent-bridge telegram` for a new code.")
            return
        self.settings.user_id, self.settings.chat_id = sender, chat_id
        self.settings.save(self.settings_path)
        self.pairing_code = None
        self.log(f"Paired with Telegram user {sender}.")
        self.send("Paired. " + HELP)
        self._sync_topics(self.backend.statuses())

    def _text(self, text: str, message_id: int | None, here: str | None) -> None:
        if not text.startswith("/"):
            self._plain_text(text, message_id, here)
            return
        command, _, rest = text[1:].partition(" ")
        self._run(command.split("@", 1)[0].lower(), rest.strip(), message_id, here)

    def _plain_text(self, text: str, message_id: int | None, here: str | None) -> None:
        """In an agent's topic the message is for that agent; anywhere else, for the orchestrator."""
        if here:
            self._run("to", f"{here} {text}", message_id, here)
        else:
            self._run("orchestrator", text, message_id)

    def _run(self, action: str, argument: str, message_id: int | None = None, here: str | None = None) -> None:
        try:
            self._dispatch(action, argument, message_id, here)
        except (RuntimeError, ValueError, PermissionError) as e:
            self.send(f"⚠ {e}", agent=here)

    def _dispatch(self, action: str, argument: str, message_id: int | None, here: str | None) -> None:
        if action in ("report", "diff", "screen") and not argument and here:
            argument = here  # in an agent's topic, no argument means that agent
        if action in ("start", "help"):
            self.send(HELP, agent=here)
        elif action == "status":
            self.send(self._status_text(), agent=here)
        elif action == "orchestrator":
            self._delivered(message_id, f"✓ {self.backend.message_orchestrator(argument)}")
        elif action in ("report", "diff", "screen", "to", "more") and not argument:
            self.send(f"Usage: /{action} <agent>{' <message>' if action == 'to' else ''}", agent=here)
        elif action == "report":
            self._send_report(argument, self.backend.report(argument), here)
        elif action == "more":
            self.send(self.backend.report(argument).get("last_message") or "(no message)", agent=here)
        elif action == "diff":
            self.send(self.backend.diff_stat(argument) or "No changes.", agent=here)
        elif action == "screen":
            self.send(self.backend.screen(argument), agent=here)
        elif action == "to":
            name, _, text = argument.partition(" ")
            if not text.strip():
                raise ValueError("Usage: /to <agent> <message>")
            self._delivered(message_id, f"✓ {name}: {self.backend.message_agent(name, text.strip())}", here)
        else:
            self.send(f"Unknown command /{action}. Send /help for the list.", agent=here)

    def tick(self) -> None:
        """Post what changed since the last check: finished turns and new warnings.

        A change is recorded only once its message is sent, so a failed send is retried on the next check.
        """
        statuses = self.backend.statuses()
        self._sync_topics(statuses)
        for status in statuses:
            name, state = status["name"], status["state"]
            # An agent unknown at start-up was created since: it counts as busy until seen finished.
            before = self.seen.get(name, "starting")
            if before in BUSY and state not in BUSY:
                self._finished(name, state)
            self.seen[name] = state
            if warning := status.get("warning"):
                if name not in self.warned:
                    self.send(f"⚠ {name}: {_clip(' '.join(warning.split()), SUMMARY_MAX)}", _buttons(name, ("screen",)), name)
                    self.warned.add(name)
            else:
                self.warned.discard(name)

    def _finished(self, name: str, state: str) -> None:
        try:
            report = self.backend.report(name)
        except (RuntimeError, ValueError) as e:
            self.send(f"{name} is {state}, but its report could not be read: {e}", agent=name)
            return
        message = report.get("last_message") or ""
        if name == ORCHESTRATOR:
            reply = message.strip() or "(the orchestrator ended its turn without a message)"
            short = _shorten(reply, REPLY_MAX)
            self.send(short, _buttons(name, ("more",)) if short != reply else None)
            return
        what = summary(message)
        if report["state"] == "idle":
            line = f"✅ {name}: {what or 'finished its turn'}"
        elif report["state"] in ("exited", "closed"):
            verb = "exited" if report["state"] == "exited" else "tab closed"
            line = f"⏹ {name} {verb}" + (f": {what}" if what else "")
        else:
            line = f"{name} is {report['state']}" + (f": {what}" if what else "")
        if changes := _changes(report.get("diffstat_vs_base")):
            line += f" · {changes}"
        self.send(line, _buttons(name, ("report", "diff", "screen")), name)

    def _send_report(self, name: str, report: dict, here: str | None) -> None:
        """The full report, asked for."""
        verb = {"idle": "finished its turn", "exited": "exited", "closed": "tab was closed"}.get(report["state"], report["state"])
        lines = [f"{name}: {verb}" + (f" · {report['branch']}" if report.get("branch") else "")]
        if report.get("diffstat_vs_base"):
            lines.append(report["diffstat_vs_base"])
        if report.get("warning"):
            lines.append(f"⚠ {report['warning']}")
        body = report.get("last_message") or "(no message)"
        self.send("\n".join(lines) + "\n\n" + body, _buttons(name, ("diff", "screen")), here)

    def _status_text(self) -> str:
        statuses = self.backend.statuses()
        if not statuses:
            return "No agents."
        lines = []
        for s in statuses:
            lines.append(f"{s['name']} · {s['state']} · {s['model']}" + (f" · {s['branch']}" if s.get("branch") else ""))
            if s.get("warning"):
                lines.append(f"  ⚠ {s['warning']}")
        return "\n".join(lines)

    def _delivered(self, message_id: int | None, text: str, here: str | None = None) -> None:
        """Mark the user's message as delivered with a reaction rather than one more message in the chat."""
        if message_id is not None and self.settings.chat_id is not None:
            try:
                reaction = [{"type": "emoji", "emoji": DELIVERED}]
                self.api("setMessageReaction", {"chat_id": self.settings.chat_id, "message_id": message_id, "reaction": reaction})
                return
            except TelegramError as e:  # reactions disabled in this chat, or the message is gone
                self.log(f"Could not react to a message ({e}); confirming in text.")
        self.send(text, agent=here)

    def send(self, text: str, buttons: list[list[dict]] | None = None, agent: str | None = None) -> None:
        """Post to the main chat, or to `agent`'s topic when it has one."""
        if self.settings.chat_id is None:
            return
        thread = self._topic(agent) if agent else None
        parts = chunks(text)
        for i, part in enumerate(parts):
            params: dict = {"chat_id": self.settings.chat_id, "text": part}
            if buttons and i == len(parts) - 1:
                params["reply_markup"] = {"inline_keyboard": buttons}
            thread = self._post(params, agent, thread)

    def _post(self, params: dict, agent: str | None, thread: int | None) -> int | None:
        """Send one message; if its topic was deleted, make a new one and retry once. Returns the topic used."""
        if thread is not None:
            params["message_thread_id"] = thread
        try:
            self.api("sendMessage", params)
        except TelegramError as e:
            # Only a deleted topic is recreated: any other bad request would leave orphan topics behind.
            if thread is None or agent is None or e.status != 400 or "thread not found" not in str(e).lower():
                raise
            self.settings.topics.pop(agent, None)
            thread = self._topic(agent)
            if thread is None:
                raise
            params["message_thread_id"] = thread
            self.api("sendMessage", params)
        return thread

    # ------------------------------------------------------------ topics

    def _topic(self, name: str) -> int | None:
        """The topic of an agent, created on first use. None: flat mode, not paired, or creation failed."""
        if not self.topics_enabled or name == ORCHESTRATOR or self.settings.chat_id is None:
            return None
        if (thread := self.settings.topics.get(name)) is not None:
            return thread
        try:
            created = self.api("createForumTopic", {"chat_id": self.settings.chat_id, "name": name[:MAX_TOPIC_NAME]})
            thread = created["message_thread_id"]  # type: ignore[index]
            if not isinstance(thread, int) or isinstance(thread, bool):
                raise TypeError(thread)
        except (KeyError, TypeError):
            self.log(f"Telegram gave no topic for {name}; posting in the main chat.")
            return None
        except TelegramError as e:
            if e.status in FATAL_STATUSES:
                raise
            self.log(f"Could not create a topic for {name} ({e}); posting in the main chat.")
            return None
        self.settings.topics[name] = thread
        self.settings.save(self.settings_path)
        return thread

    def _sync_topics(self, statuses: list[dict]) -> None:
        """A topic for every live agent; one that already exited or was closed gets one only if a message needs it."""
        for status in statuses:
            if status["state"] not in ("exited", "closed"):
                self._topic(status["name"])

    def _agent_in(self, thread: object) -> str | None:
        """The agent whose topic this is; None for the main chat or a topic the bot does not know."""
        if not self.topics_enabled or thread is None:
            return None
        return next((name for name, t in self.settings.topics.items() if t == thread), None)


def _buttons(name: str, actions: tuple[str, ...]) -> list[list[dict]]:
    return [[{"text": action.capitalize(), "callback_data": f"{action}:{name}"} for action in actions]]


def _shorten(text: str, limit: int) -> str:
    """At most `limit` characters, cut at a line or sentence end when one is near, with an ellipsis."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    floor = limit // 3
    cut = head.rfind("\n")
    if cut < floor:
        cut = max((m.end() for m in re.finditer(r"[.!?](?=\s)", head)), default=0)
    if cut < floor:
        cut = head.rfind(" ")
    return (head[:cut] if cut >= floor else head).rstrip() + "…"


def _plain(line: str) -> str:
    """A line without its markdown heading, quote or list marker."""
    return re.sub(r"^(?:#+|>|[-*+](?=\s)|\d+[.)])\s*", "", line.strip()).replace("**", "").strip()


def summary(message: str) -> str:
    """One line for a finished agent: the first line of its `## Report`, else the first sentence of its message."""
    lines = message.splitlines()
    start = next((i + 1 for i, line in enumerate(lines) if re.match(r"#{1,6}\s*report\b", line.strip(), re.IGNORECASE)), None)
    if start is not None and (line := next((_plain(x) for x in lines[start:] if _plain(x)), "")):
        return _clip(line, SUMMARY_MAX)
    first = next((_plain(x) for x in lines if _plain(x)), "")
    sentence = re.match(r".+?[.!?](?=\s|$)", first)
    return _clip(sentence.group(0) if sentence else first, SUMMARY_MAX)


def _clip(line: str, limit: int) -> str:
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


def _changes(diffstat: str | None) -> str:
    """`3 files +40 −2` from git's shortstat; empty when there is nothing to count."""
    stat = diffstat or ""
    files, added, removed = (re.search(rf"(\d+) {word}", stat) for word in ("file", "insertion", "deletion"))
    if not files:
        return ""
    count = int(files.group(1))
    parts = [f"{count} file{'' if count == 1 else 's'}"]
    if added:
        parts.append(f"+{added.group(1)}")
    if removed:
        parts.append(f"−{removed.group(1)}")
    return " ".join(parts)
