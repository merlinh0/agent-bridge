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
        self.settings_calls: list[dict] = []
        self.live_threads: dict[int, str] = {}  # topics that exist: thread id → name
        self.topic_ids: dict[str, int] = {}  # the latest topic created for each name
        self.next_thread = 1000

    def __call__(self, method: str, params: dict) -> object:
        if method in self.failing:
            raise TelegramError(method, "HTTP 502: Bad Gateway", 502)
        if method == "sendMessage" and "message_thread_id" in params and params["message_thread_id"] not in self.live_threads:
            raise TelegramError(method, "HTTP 400: Bad Request: message thread not found", 400)
        self.calls.append((method, params))
        if method == "getFile":
            return {"file_id": params["file_id"], "file_path": f"voice/{params['file_id']}.oga"}
        if method == "getUpdates":
            pending, self.updates = [u for u in self.updates if u["update_id"] >= params["offset"]], []
            return pending
        if method == "setMySettings":
            self.settings_calls.append(params)
        if method == "createForumTopic":
            thread = self.next_thread = self.next_thread + 1
            self.live_threads[thread] = params["name"]
            self.topic_ids[params["name"]] = thread
            return {"message_thread_id": thread, "name": params["name"]}
        return True

    def sent(self) -> list[str]:
        return [p["text"] for m, p in self.calls if m == "sendMessage"]

    def thread_of_last(self) -> int | None:
        return next(p for m, p in reversed(self.calls) if m == "sendMessage").get("message_thread_id")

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

    assert json.loads(settings.read_text()) == {"user_id": ME, "chat_id": ME, "offset": 4, "topics": {}}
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


def callback_update(update_id: int, data: str, thread: int | None = None) -> dict:
    message = {"chat": {"id": ME, "type": "private"}}
    if thread is not None:
        message["message_thread_id"] = thread
    return {"update_id": update_id, "callback_query": {"id": "cb", "from": {"id": ME}, "data": data, "message": message}}


def in_topic(update: dict, thread: int) -> dict:
    update["message"]["message_thread_id"] = thread
    update["message"]["is_topic_message"] = True
    return update


def test_a_voice_note_is_transcribed_and_sent_to_the_orchestrator_with_only_a_reaction(api, agents, settings):
    b = bridge(api, agents, paired(settings))

    receive(b, api, voice_update(1, file_id="AwAD", file_size=12_000, duration=4))

    assert ("getFile", {"file_id": "AwAD"}) in api.calls
    assert agents.downloaded == ["voice/AwAD.oga"]
    assert agents.to_orchestrator == ["ajoute un export CSV"]
    assert api.reactions() == [(101, "👀")] and api.sent() == []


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


def test_finished_turn_posts_one_line_in_its_topic_with_buttons(api, agents, settings):
    agents.set("fix-cache", "working", branch="agent/fix-cache")
    b = bridge(api, agents, paired(settings))
    agents.set("fix-cache", "idle", branch="agent/fix-cache")
    agents.reports["fix-cache"] = {
        "last_message": "Done the cache fix.\n\n## Report\n- Fixed the stale cache key on logout. More text.\n\nDetails…",
        "diffstat_vs_base": " 3 files changed, 40 insertions(+), 2 deletions(-)",
    }

    b.tick()
    b.tick()

    (message,) = api.sent()
    assert message == "✅ fix-cache: Fixed the stale cache key on logout. More text. · 3 files +40 −2"
    assert api.thread_of_last() == api.topic_ids["fix-cache"]
    assert api.last_buttons() == ["report:fix-cache", "diff:fix-cache", "screen:fix-cache"]


def test_summary_falls_back_to_the_first_sentence_and_is_capped(api, agents, settings):
    assert remote.summary("**Bold** start. Second sentence.\nthird") == "Bold start."
    assert remote.summary("- first item without period\nmore") == "first item without period"
    long = remote.summary("## Report\n" + "word " * 100)
    assert len(long) == 200 and long.endswith("…")
    assert remote._changes("1 file changed, 1 insertion(+)") == "1 file +1"
    assert remote._changes("") == ""


def test_exited_and_closed_agents_get_a_stop_line(api, agents, settings):
    agents.set("a", "working")
    agents.set("b", "working")
    b = bridge(api, agents, paired(settings))
    agents.set("a", "exited")
    agents.set("b", "closed")
    agents.reports["a"] = {"last_message": "It crashed."}

    b.tick()

    assert api.sent() == ["⏹ a exited: It crashed.", "⏹ b tab closed"]


def test_short_orchestrator_reply_is_posted_as_is(api, agents, settings):
    agents.set("orchestrator", "idle")
    b = bridge(api, agents, paired(settings))
    agents.set("orchestrator", "working")
    b.tick()
    agents.set("orchestrator", "idle")
    agents.reports["orchestrator"] = {"last_message": "Plan ready. Go?"}

    b.tick()

    assert api.sent() == ["Plan ready. Go?"] and "reply_markup" not in api.calls[-1][1]
    assert "message_thread_id" not in api.calls[-1][1]


def test_long_orchestrator_reply_is_cut_and_more_posts_it_in_full(api, agents, settings):
    agents.set("orchestrator", "idle")
    b = bridge(api, agents, paired(settings))
    agents.set("orchestrator", "working")
    b.tick()
    full = "Plan:\n" + "- a step of the plan that is fairly long\n" * 60
    agents.set("orchestrator", "idle")
    agents.reports["orchestrator"] = {"last_message": full}

    b.tick()

    (short,) = api.sent()
    assert short.startswith("Plan:") and short.endswith("…") and len(short) <= 500
    assert short[:-1] == full[: len(short) - 1].rstrip() and full[len(short) - 1] == "\n"  # cut at a line end
    assert api.last_buttons() == ["more:orchestrator"]

    receive(b, api, callback_update(2, "more:orchestrator"))

    assert api.sent()[1:] == [full.strip()]


def test_long_reply_without_line_breaks_is_cut_at_a_sentence(api, agents, settings):
    agents.set("orchestrator", "working")
    b = bridge(api, agents, paired(settings))
    agents.set("orchestrator", "idle")
    agents.reports["orchestrator"] = {"last_message": "Sentence number one is here. " * 40}

    b.tick()

    (short,) = api.sent()
    assert len(short) <= 500 and short.endswith("here.…")


def test_agent_created_after_start_is_reported_when_done(api, agents, settings):
    agents.set("already-idle", "idle")
    b = bridge(api, agents, paired(settings))
    agents.set("new-one", "idle")

    b.tick()

    assert [s.split(":")[0] for s in api.sent()] == ["✅ new-one"]
    assert set(api.topic_ids) == {"already-idle", "new-one"}


# ---------------------------------------------------------------- topics


def test_each_agent_but_the_orchestrator_gets_a_topic_once_and_it_is_stored(api, agents, settings):
    agents.set("orchestrator", "idle")
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))
    b.tick()
    b.tick()

    assert [(m, p["name"]) for m, p in api.calls if m == "createForumTopic"] == [("createForumTopic", "fix-cache")]
    assert api.settings_calls == [{"has_topics_enabled": True, "allows_users_to_create_topics": False, "has_topic_sidebar": True}]
    assert json.loads(settings.read_text())["topics"] == {"fix-cache": api.topic_ids["fix-cache"]}
    # A restart reuses the stored topic.
    api.calls.clear()
    bridge(api, agents, settings)
    assert [m for m, _ in api.calls if m == "createForumTopic"] == []


def test_no_topic_before_pairing(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, settings)
    b.tick()
    assert api.topic_ids == {}


def test_agents_that_already_ended_get_no_topic_until_a_message_needs_one(api, agents, settings):
    agents.set("old-fix", "closed")
    agents.set("gone", "exited")
    b = bridge(api, agents, paired(settings))
    b.tick()
    assert api.topic_ids == {}

    receive(b, api, text_update(1, "/report old-fix"))

    assert api.topic_ids == {}  # asked from the main chat, answered there


def test_a_bad_request_other_than_a_deleted_topic_does_not_recreate_the_topic(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))

    def refuse(method: str, params: dict) -> object:
        if method == "sendMessage":
            raise TelegramError(method, "HTTP 400: Bad Request: can't parse entities", 400)
        return FakeApi.__call__(api, method, params)

    b.api = refuse
    with pytest.raises(TelegramError, match="parse entities"):
        b.send("hello", agent="fix-cache")
    assert [n for m, p in api.calls if m == "createForumTopic" for n in [p["name"]]] == ["fix-cache"]


def test_text_in_a_topic_goes_to_that_agent(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))
    thread = api.topic_ids["fix-cache"]

    receive(b, api, in_topic(text_update(1, "run the tests too"), thread))

    assert agents.to_agent == [("fix-cache", "run the tests too")] and agents.to_orchestrator == []
    assert api.reactions() == [(101, "👀")] and api.sent() == []


def test_voice_in_a_topic_goes_to_that_agent(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))

    receive(b, api, in_topic(voice_update(1, file_id="AwAD", file_size=12_000, duration=4), api.topic_ids["fix-cache"]))

    assert agents.to_agent == [("fix-cache", "ajoute un export CSV")] and agents.to_orchestrator == []
    assert api.reactions() == [(101, "👀")]


def test_report_diff_screen_without_argument_in_a_topic_mean_that_agent(api, agents, settings):
    agents.set("fix-cache", "idle", branch="agent/fix-cache")
    agents.set("other", "idle")
    agents.reports["fix-cache"] = {"last_message": "Full report text"}
    b = bridge(api, agents, paired(settings))
    thread = api.topic_ids["fix-cache"]

    receive(b, api, in_topic(text_update(1, "/report"), thread))
    assert api.sent()[-1].startswith("fix-cache: finished its turn") and api.sent()[-1].endswith("Full report text")
    assert api.thread_of_last() == thread
    receive(b, api, in_topic(text_update(2, "/diff"), thread), in_topic(text_update(3, "/screen"), thread))
    assert api.sent()[-2:] == ["fix-cache: 2 files changed", "fix-cache screen"]
    receive(b, api, text_update(4, "/report"))  # main chat: still needs an agent
    assert api.sent()[-1] == "Usage: /report <agent>" and api.thread_of_last() is None


def test_buttons_work_from_inside_a_topic(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))
    thread = api.topic_ids["fix-cache"]

    receive(b, api, callback_update(1, "diff:fix-cache", thread=thread))

    assert api.sent() == ["fix-cache: 2 files changed"] and api.thread_of_last() == thread


def test_main_chat_and_unknown_topics_still_reach_the_orchestrator(api, agents, settings):
    agents.set("fix-cache", "idle")
    b = bridge(api, agents, paired(settings))

    receive(b, api, text_update(1, "plan something"), in_topic(text_update(2, "from a stray topic"), 424242))

    assert agents.to_orchestrator == ["plan something", "from a stray topic"] and agents.to_agent == []


def test_a_deleted_topic_is_recreated_and_the_message_retried(api, agents, settings):
    agents.set("fix-cache", "working")
    b = bridge(api, agents, paired(settings))
    old = api.topic_ids["fix-cache"]
    del api.live_threads[old]  # the user deleted it in Telegram
    agents.set("fix-cache", "idle")
    agents.reports["fix-cache"] = {"last_message": "All done."}

    b.tick()

    new = api.topic_ids["fix-cache"]
    assert new != old and api.sent() == ["✅ fix-cache: All done."] and api.thread_of_last() == new
    assert json.loads(settings.read_text())["topics"] == {"fix-cache": new}


def test_when_telegram_refuses_topics_everything_stays_in_the_main_chat(api, agents, settings):
    api.failing.add("setMySettings")
    agents.set("fix-cache", "working")
    log: list[str] = []
    b = bridge(api, agents, paired(settings), log)
    agents.set("fix-cache", "idle")
    agents.reports["fix-cache"] = {"last_message": "All done."}

    b.tick()
    receive(b, api, in_topic(text_update(1, "hello"), 7))

    assert api.topic_ids == {} and api.sent() == ["✅ fix-cache: All done."] and api.thread_of_last() is None
    assert agents.to_orchestrator == ["hello"] and len([line for line in log if "Topics are not available" in line]) == 1


def test_settings_without_topics_load_and_bad_topics_are_refused(settings):
    settings.write_text(json.dumps({"user_id": ME, "chat_id": ME, "offset": 3}))
    assert remote.Settings.load(settings).topics == {}
    settings.write_text(json.dumps({"user_id": ME, "chat_id": ME, "offset": 3, "topics": {"a": "x"}}))
    with pytest.raises(RuntimeError, match="unexpected values"):
        remote.Settings.load(settings)
    settings.write_text(json.dumps({"user_id": ME, "chat_id": ME, "offset": 3, "topics": ["a"]}))
    with pytest.raises(RuntimeError, match="unexpected values"):
        remote.Settings.load(settings)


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

    assert [s.split(":")[0] for s in api.sent()] == ["✅ fix-cache"]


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
