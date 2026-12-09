"""The Telegram bridge, against a fake Bot API and fake agents."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from agent_bridge import remote
from agent_bridge.remote import NOT_PAIRED, PAIRING_ATTEMPTS, Backend, Bridge
from agent_bridge.telegram import TelegramError

ME, STRANGER = 111, 999


class FakeApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.updates: list[dict] = []
        self.failing: set[str] = set()  # methods that raise like a Telegram outage

    def __call__(self, method: str, params: dict) -> object:
        if method in self.failing:
            raise TelegramError(method, "HTTP 502: Bad Gateway", 502)
        self.calls.append((method, params))
        if method == "getFile":
            return {"file_id": params["file_id"], "file_path": f"voice/{params['file_id']}.oga"}
        if method == "getUpdates":
            pending, self.updates = [u for u in self.updates if u["update_id"] >= params["offset"]], []
            return pending
        return True

    def sent(self) -> list[str]:
        return [p["text"] for m, p in self.calls if m == "sendMessage"]

    def reactions(self) -> list[tuple[int, str]]:
        return [(p["message_id"], p["reaction"][0]["emoji"]) for m, p in self.calls if m == "setMessageReaction"]

    def last_buttons(self) -> list[str]:
        markup = next(p for m, p in reversed(self.calls) if m == "sendMessage")["reply_markup"]
        return [b["callback_data"] for row in markup["inline_keyboard"] for b in row]


class FakeAgents:
    def __init__(self) -> None:
        self.states: dict[str, dict] = {}
        self.reports: dict[str, dict] = {}
        self.to_orchestrator: list[str] = []
        self.to_agent: list[tuple[str, str]] = []
        self.downloaded: list[str] = []
        self.speech: str | Exception = "ajoute un export CSV"

    def backend(self) -> Backend:
        return Backend(
            statuses=lambda: [{"model": "m", **s} for s in self.states.values()],
            report=self._report,
            diff_stat=lambda name: f"{name}: 2 files changed",
            screen=lambda name: f"{name} screen",
            message_agent=lambda name, text: self.to_agent.append((name, text)) or "typed into live session",
            message_orchestrator=lambda text: self.to_orchestrator.append(text) or "typed into live session",
            download=lambda path: self.downloaded.append(path) or b"OggS-audio",
            transcribe=self._transcribe,
        )

    def _transcribe(self, audio: bytes) -> str:
        assert audio == b"OggS-audio"
        if isinstance(self.speech, Exception):
            raise self.speech
        return self.speech

    def _report(self, name: str) -> dict:
        if name not in self.states:
            raise ValueError(f"unknown agent {name!r}")
        return {**self.states[name], **self.reports.get(name, {})}

    def set(self, name: str, state: str, **fields) -> None:
        self.states[name] = {"name": name, "state": state, **fields}


def text_update(update_id: int, text: str, sender: int = ME, chat_type: str = "private") -> dict:
    chat = {"id": sender, "type": chat_type}
    return {
        "update_id": update_id,
        "message": {"message_id": 100 + update_id, "from": {"id": sender}, "chat": chat, "text": text},
    }


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
def agents() -> FakeAgents:
    return FakeAgents()


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    return tmp_path / "telegram.json"


def paired(settings: Path) -> Path:
    settings.write_text(json.dumps({"user_id": ME, "chat_id": ME, "offset": 0}))
    return settings


def bridge(api: FakeApi, agents: FakeAgents, settings: Path, log: list[str] | None = None) -> Bridge:
    b = Bridge(api, agents.backend(), settings, (log if log is not None else []).append, clock=lambda: 0.0)
    b.start()
    return b


def receive(b: Bridge, api: FakeApi, *updates: dict) -> None:
    api.updates = list(updates)
    b.poll(timeout=0)


# ---------------------------------------------------------------- pairing and access


def test_pairing_needs_the_printed_code_and_persists(api, agents, settings):
    log: list[str] = []
    b = bridge(api, agents, settings, log)
    code = b.pairing_code
    assert code and any(code in line for line in log)

    receive(b, api, text_update(1, "/start"), text_update(2, "/status"), text_update(3, code))

    assert json.loads(settings.read_text()) == {"user_id": ME, "chat_id": ME, "offset": 4}
    sent = api.sent()
    assert sent[:2] == [NOT_PAIRED, NOT_PAIRED] and sent[2].startswith("Paired.")
    assert b.pairing_failures == 0  # commands are not guesses
    assert Bridge(api, agents.backend(), settings, log.append).settings.user_id == ME


def test_pairing_closes_after_too_many_wrong_codes(api, agents, settings):
    b = bridge(api, agents, settings)
    code = b.pairing_code
    assert code
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    receive(b, api, *(text_update(i, wrong) for i in range(1, PAIRING_ATTEMPTS + 1)))

    receive(b, api, text_update(10, code))

    assert b.settings.user_id is None and api.sent() == []


def test_strangers_and_group_chats_are_ignored(api, agents, settings):
    b = bridge(api, agents, paired(settings))

    receive(b, api, text_update(1, "delete everything", sender=STRANGER), text_update(2, "ship it", chat_type="group"))

    assert agents.to_orchestrator == [] and api.sent() == []


def test_offset_is_saved_before_handling_so_a_failing_update_is_not_replayed(api, agents, settings):
    b = bridge(api, agents, paired(settings))
    b.backend = dataclasses.replace(b.backend, message_orchestrator=lambda text: 1 / 0)

    with pytest.raises(ZeroDivisionError):
        receive(b, api, text_update(7, "hello"))

    assert json.loads(settings.read_text())["offset"] == 8


# ---------------------------------------------------------------- commands


def test_plain_text_goes_to_the_orchestrator_and_is_acknowledged_with_a_reaction(api, agents, settings):
    b = bridge(api, agents, paired(settings))

    receive(b, api, text_update(1, "Add CSV export to the reports page"))

    assert agents.to_orchestrator == ["Add CSV export to the reports page"]
    assert api.reactions() == [(101, "👀")] and api.sent() == []


def test_without_reactions_the_delivery_is_confirmed_in_text(api, agents, settings):
    api.failing.add("setMessageReaction")
    b = bridge(api, agents, paired(settings))

    receive(b, api, text_update(1, "Add CSV export"))

    assert agents.to_orchestrator == ["Add CSV export"] and api.sent() == ["✓ typed into live session"]


def test_to_messages_one_agent(api, agents, settings):
    b = bridge(api, agents, paired(settings))

    receive(b, api, text_update(1, "/to fix-cache use the existing helper"), text_update(2, "/to fix-cache"))

    assert agents.to_agent == [("fix-cache", "use the existing helper")]
    assert api.reactions() == [(101, "👀")] and api.sent() == ["⚠ Usage: /to <agent> <message>"]


def test_status_and_errors_are_readable(api, agents, settings):
    agents.set("fix-cache", "working", branch="agent/fix-cache", warning="may be waiting on an approval")
    b = bridge(api, agents, paired(settings))

    receive(b, api, text_update(1, "/status@merlinn_forge_bot"), text_update(2, "/report nope"), text_update(3, "/frobnicate"))

    assert api.sent() == [
        "fix-cache · working · m · agent/fix-cache\n  ⚠ may be waiting on an approval",
        "⚠ unknown agent 'nope'",
        "Unknown command /frobnicate. Send /help for the list.",
    ]


def test_buttons_run_the_matching_command(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))
    press = {
        "update_id": 1,
        "callback_query": {
            "id": "cb",
            "from": {"id": ME},
            "data": "diff:fix-cache",
            "message": {"chat": {"id": ME, "type": "private"}},
        },
    }

    receive(b, api, press)

    assert ("answerCallbackQuery", {"callback_query_id": "cb"}) in api.calls
    assert api.sent() == ["fix-cache: 2 files changed"]


def voice_update(update_id: int, **voice: object) -> dict:
    message = {"message_id": 100 + update_id, "from": {"id": ME}, "chat": {"id": ME, "type": "private"}, "voice": voice}
    return {"update_id": update_id, "message": message}


def test_a_voice_note_is_transcribed_echoed_and_sent_to_the_orchestrator(api, agents, settings):
    b = bridge(api, agents, paired(settings))

    receive(b, api, voice_update(1, file_id="AwAD", file_size=12_000, duration=4))

    assert ("getFile", {"file_id": "AwAD"}) in api.calls
    assert agents.downloaded == ["voice/AwAD.oga"]
    assert api.sent() == ["🎙 ajoute un export CSV"] and api.reactions() == [(101, "👀")]
    assert (
        "sendMessage",
        {
            "chat_id": ME,
            "text": "🎙 ajoute un export CSV",
            "reply_parameters": {"message_id": 101, "allow_sending_without_reply": True},
        },
    ) in api.calls
    assert agents.to_orchestrator == ["ajoute un export CSV"]


def test_a_voice_note_that_cannot_be_transcribed_explains_why(api, agents, settings):
    agents.speech = RuntimeError("voice notes need local transcription on the Mac: whisper.cpp: `brew install whisper-cpp`")
    b = bridge(api, agents, paired(settings))

    receive(
        b,
        api,
        voice_update(1, file_id="AwAD"),
        voice_update(2, file_id="big", file_size=25 * 1024 * 1024),
        voice_update(3, file_id="long", duration=3600),
    )

    assert api.sent() == [
        "⚠ voice notes need local transcription on the Mac: whisper.cpp: `brew install whisper-cpp`",
        "⚠ this recording is larger than the 20 MB a bot can download",
        "⚠ this recording is longer than 5 minutes; split it or type it",
    ]
    assert agents.to_orchestrator == [] and agents.downloaded == ["voice/AwAD.oga"]


def test_other_media_get_an_explanation(api, agents, settings):
    b = bridge(api, agents, paired(settings))
    sticker = {
        "update_id": 1,
        "message": {"from": {"id": ME}, "chat": {"id": ME, "type": "private"}, "sticker": {"file_id": "x"}},
    }

    receive(b, api, sticker)

    assert api.sent() == ["Only text and voice messages are supported."] and agents.to_orchestrator == []


# ---------------------------------------------------------------- notifications


def test_finished_turn_posts_an_excerpt_with_buttons(api, agents, settings):
    agents.set("fix-cache", "working", branch="agent/fix-cache")
    b = bridge(api, agents, paired(settings))
    agents.set("fix-cache", "idle", branch="agent/fix-cache")
    agents.reports["fix-cache"] = {"last_message": "x" * 5000, "diffstat_vs_base": "2 files changed"}

    b.tick()
    b.tick()

    (message,) = api.sent()
    assert message.startswith("fix-cache: finished its turn · agent/fix-cache\n2 files changed\n\nxxx")
    assert message.endswith("…") and len(message) < 1700
    assert api.last_buttons() == ["report:fix-cache", "diff:fix-cache", "screen:fix-cache"]


def test_orchestrator_reply_is_posted_in_full(api, agents, settings):
    agents.set("orchestrator", "idle")
    b = bridge(api, agents, paired(settings))
    agents.set("orchestrator", "working")
    b.tick()
    agents.set("orchestrator", "idle")
    agents.reports["orchestrator"] = {"last_message": "Plan:\n" + "line\n" * 1200}

    b.tick()

    sent = api.sent()
    assert len(sent) == 2 and sent[0].startswith("Plan:") and all(len(s) <= 4096 for s in sent)


def test_agent_created_after_start_is_reported_when_done(api, agents, settings):
    agents.set("already-idle", "idle")
    b = bridge(api, agents, paired(settings))
    agents.set("new-one", "idle")

    b.tick()

    assert [s.split(":")[0] for s in api.sent()] == ["new-one"]


def test_warning_is_posted_once(api, agents, settings):
    agents.set("fix-cache", "working")
    b = bridge(api, agents, paired(settings))
    agents.set("fix-cache", "working", warning="may be waiting on an approval")

    b.tick()
    b.tick()

    assert api.sent() == ["⚠ fix-cache: may be waiting on an approval"]
    assert api.last_buttons() == ["screen:fix-cache"]


def test_invalid_token_stops_the_loop(api, agents, settings):
    def unauthorized(method, params):
        raise TelegramError(method, "HTTP 401: Unauthorized", 401)

    b = Bridge(unauthorized, agents.backend(), paired(settings), [].append)

    with pytest.raises(TelegramError, match="401"):
        b.run_forever()


# ---------------------------------------------------------------- failures found in review


def test_non_ascii_digits_do_not_crash_pairing(api, agents, settings):
    b = bridge(api, agents, settings)

    receive(b, api, text_update(1, "١٢٣٤٥٦"))

    assert api.sent() == [NOT_PAIRED] and b.pairing_failures == 0


def test_a_failed_send_is_retried_on_the_next_check(api, agents, settings):
    agents.set("fix-cache", "working")
    b = bridge(api, agents, paired(settings))
    agents.set("fix-cache", "idle")
    api.failing.add("sendMessage")

    with pytest.raises(TelegramError):
        b.tick()
    api.failing.clear()
    b.tick()

    assert [s.split(":")[0] for s in api.sent()] == ["fix-cache"]


def test_a_reply_finished_before_a_new_message_is_still_posted(api, agents, settings):
    agents.set("orchestrator", "working")
    b = bridge(api, agents, paired(settings))
    agents.set("orchestrator", "idle")
    agents.reports["orchestrator"] = {"last_message": "Plan ready. Go?"}

    def busy_again(text: str) -> str:
        agents.set("orchestrator", "working")
        return "typed into live session"

    b.backend = dataclasses.replace(b.backend, message_orchestrator=busy_again)
    receive(b, api, text_update(1, "go"))

    assert api.sent() == ["Plan ready. Go?"] and api.reactions() == [(101, "👀")]


def test_button_still_runs_when_telegram_refuses_the_acknowledgement(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))
    api.failing.add("answerCallbackQuery")
    press = {
        "update_id": 1,
        "callback_query": {
            "id": "old",
            "from": {"id": ME},
            "data": "diff:fix-cache",
            "message": {"chat": {"id": ME, "type": "private"}},
        },
    }

    receive(b, api, press)

    assert api.sent() == ["fix-cache: 2 files changed"]


def test_loop_survives_an_agent_check_failure(api, agents, settings, monkeypatch):
    log: list[str] = []
    b = Bridge(api, agents.backend(), paired(settings), log.append)
    calls = iter([[]])  # start() succeeds, then Tern is gone

    def statuses() -> list[dict]:
        for value in calls:
            return value
        raise RuntimeError("tern: connection refused")

    b.backend = dataclasses.replace(b.backend, statuses=statuses)

    def stop(seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(remote.time, "sleep", stop)
    with pytest.raises(KeyboardInterrupt):
        b.run_forever()

    assert any("checking the agents failed: tern: connection refused" in line for line in log)
