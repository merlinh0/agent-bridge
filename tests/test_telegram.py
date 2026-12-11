"""Telegram transport helpers and the orchestrator session."""

from __future__ import annotations

import http.client
import io
import json
import ssl
import struct
import urllib.error
import urllib.request
from email import policy
from email.parser import BytesParser

import pytest
from conftest import say

from agent_bridge import orchestrator, server, store, telegram

TOKEN = "123456789:AAF-secret_token_0123456789abcdef"


def test_http_errors_never_reveal_the_token(monkeypatch):
    def refuse(request, timeout):
        body = io.BytesIO(json.dumps({"ok": False, "description": "Unauthorized"}).encode())
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, body)

    monkeypatch.setattr(urllib.request, "urlopen", refuse)

    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("getMe", {})

    assert caught.value.status == 401
    assert "Unauthorized" in str(caught.value)
    assert TOKEN not in str(caught.value) and caught.value.__cause__ is None and caught.value.__suppress_context__


def test_network_errors_never_reveal_the_token(monkeypatch):
    def offline(request, timeout):
        raise urllib.error.URLError(OSError("nodename nor servname provided"))

    monkeypatch.setattr(urllib.request, "urlopen", offline)

    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("getUpdates", {"timeout": 10})

    assert TOKEN not in str(caught.value) and "nodename" in str(caught.value)


def test_token_from_environment_first(monkeypatch):
    assert telegram.read_token({"AGENT_BRIDGE_TELEGRAM_TOKEN": f" {TOKEN} "}) == TOKEN


def test_a_malformed_token_is_refused_without_being_shown():
    bad = "123456789:AAF secret pasted with a space"
    with pytest.raises(RuntimeError, match="does not look like one from @BotFather") as caught:
        telegram.read_token({"AGENT_BRIDGE_TELEGRAM_TOKEN": bad})
    assert bad not in str(caught.value)


def test_protocol_errors_never_reveal_the_token(monkeypatch):
    def invalid(request, timeout):
        raise http.client.InvalidURL(f"URL can't contain control characters. {request.full_url!r}")

    monkeypatch.setattr(urllib.request, "urlopen", invalid)

    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("getMe", {})

    assert TOKEN not in str(caught.value) and "InvalidURL" in str(caught.value)


def fail_with(monkeypatch, raised: BaseException) -> telegram.TelegramError:
    def fail(request, timeout):
        raise raised

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("sendMessage", {"chat_id": 1, "text": "hi"})
    return caught.value


@pytest.mark.parametrize(
    "reason",
    [
        OSError(8, "nodename nor servname provided, or not known"),  # no DNS: no network
        ConnectionRefusedError(61, "Connection refused"),
        TimeoutError("timed out"),  # no connection within the timeout (urlopen wraps this one: see the next test)
        ssl.SSLCertVerificationError(1, "certificate verify failed"),
    ],
)
def test_a_request_that_could_not_connect_never_reached_telegram(monkeypatch, reason):
    # urlopen raises URLError only while it connects and writes the request: what Telegram got, if anything, is not a request
    error = fail_with(monkeypatch, urllib.error.URLError(reason))

    assert error.reached is False and error.status is None and TOKEN not in str(error)


@pytest.mark.parametrize(
    "raised",
    [
        TimeoutError(
            "timed out"
        ),  # the same exception, waiting for the answer: urlopen does not wrap it, and Telegram may have posted
        ConnectionResetError(54, "Connection reset by peer"),
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        http.client.BadStatusLine("''"),
    ],
)
def test_a_request_that_was_sent_and_not_answered_may_have_reached_telegram(monkeypatch, raised):
    error = fail_with(monkeypatch, raised)

    assert error.reached is True and error.status is None and TOKEN not in str(error)


def test_an_answer_from_telegram_has_reached_it_and_a_hand_made_error_is_taken_to_have(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"ok": false, "description": "no"}'))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_transport(TOKEN)("sendMessage", {})

    assert caught.value.reached is True and caught.value.status == 400
    assert telegram.TelegramError("sendMessage", "answered without a message id").reached is True  # unless it says otherwise


def test_chunks_split_at_line_breaks_within_the_limit():
    text = "\n".join(f"line {i}" for i in range(2000))

    parts = telegram.chunks(text, size=1000)

    assert all(len(p) <= 1000 for p in parts)
    assert "\n".join(parts) == text
    assert telegram.chunks("x" * 2500, size=1000) == ["x" * 1000, "x" * 1000, "x" * 500]


def test_orchestrator_starts_once_with_its_own_rules_and_tools(state, fake_tern):
    command = ["/opt/bin/agent-bridge", "serve"]

    first = orchestrator.send("Plan the CSV export", command)

    t = store.load("orchestrator")
    argv = fake_tern.spawned[-1]
    assert first == "started the orchestrator with this message"
    assert t["role"] == "orchestrator" and t["cwd"] == str(orchestrator.home())
    assert server.ORCHESTRATOR_RULES in argv and server.AGENT_RULES not in argv
    assert argv[argv.index("--tools") + 1] == "read,grep,glob"
    assert argv[argv.index("--only-mcp") + 1] == "agent-bridge"
    assert argv[argv.index("--approval-mode") + 1] == "write"
    assert argv[-2:] == ["--", "Plan the CSV export"]
    mcp = json.loads((orchestrator.home() / ".omp/mcp.json").read_text())
    assert mcp == {"mcpServers": {"agent-bridge": {"command": "/opt/bin/agent-bridge", "args": ["serve"]}}}
    config = (orchestrator.home() / ".omp/config.yml").read_text()
    assert "mcp__agent_bridge_press_keys: deny" in config and "mcp__agent_bridge_stop_agent: deny" in config

    with pytest.raises(RuntimeError, match="starting"):  # no transcript yet: it may show a startup dialog
        orchestrator.send("Go", command)
    say(t, "user", text="Plan the CSV export")
    say(t, "assistant", "stop", "Plan: one agent on reports. Go?")

    second = orchestrator.send("Go", command)

    assert second == "typed into live session"
    assert fake_tern.submitted == [(t["block"], "Go")]
    assert len(fake_tern.spawned) == 1


def test_orchestrator_refuses_an_empty_message(state, fake_tern):
    with pytest.raises(ValueError, match="empty"):
        orchestrator.send("  ", ["agent-bridge", "serve"])
    assert fake_tern.spawned == []


def test_no_agent_can_take_the_orchestrators_name(state, fake_tern, repo):
    started = server.start_agent(repo=str(repo), task="x", name="orchestrator")

    assert started["name"] == "orchestrator-2"


def test_a_foreign_record_named_orchestrator_is_refused(state, fake_tern):
    store.save({"name": "orchestrator", "engine": "omp", "cwd": "/tmp", "created_at": 0})

    with pytest.raises(RuntimeError, match="is not the orchestrator"):
        orchestrator.send("hello", ["agent-bridge", "serve"])
    assert fake_tern.submitted == [] and fake_tern.spawned == []


def test_unpair_is_refused_while_the_bot_runs(state, capsys):
    from agent_bridge import botlock, cli

    (store.STATE / "telegram.json").write_text('{"user_id": 1, "chat_id": 1, "offset": 0}')

    with botlock.hold(), pytest.raises(SystemExit, match="the bot is running"):  # a bot is a process that holds the lock
        cli.main(["telegram", "--unpair"])
    assert (store.STATE / "telegram.json").exists()

    (store.STATE / "telegram.pid").write_text("999999999")  # what a crash leaves: a pid, and nobody holds the lock
    cli.main(["telegram", "--unpair"])
    assert not (store.STATE / "telegram.json").exists()


def test_file_download_never_reveals_the_token_and_caps_the_size(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b'{"description": "Not Found"}'))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_download(TOKEN)("voice/file_1.oga")
    assert TOKEN not in str(caught.value) and "404" in str(caught.value)

    class Huge(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: Huge(b"x" * (telegram.MAX_FILE + 10)))
    with pytest.raises(telegram.TelegramError, match="larger than the 20 MB"):
        telegram.http_download(TOKEN)("voice/file_1.oga")


def test_voice_reports_what_is_missing(state, monkeypatch):
    from agent_bridge import voice

    monkeypatch.setattr(voice.shutil, "which", lambda name: None)

    assert voice.find() is None
    assert [need.split(":")[0] for need in voice.missing()] == ["whisper.cpp", "ffmpeg", "the speech models"]


def test_a_download_cut_short_is_refused(monkeypatch):
    class Short(io.BytesIO):
        length = 600  # the server announced 1000 bytes and closed after 400

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: Short(b"x" * 400))

    with pytest.raises(telegram.TelegramError, match="IncompleteRead"):
        telegram.http_download(TOKEN)("voice/file_1.oga")


def test_model_download_rejects_a_truncated_or_altered_file(state, monkeypatch):
    from agent_bridge import voice

    class Body(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(voice, "MODELS", (voice.Model("m.bin", "https://example.invalid/m.bin", "0" * 64, 10),))
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: Body(b"short"))

    with pytest.raises(RuntimeError, match="incomplete or altered"):
        voice.download_models(lambda *_: None)
    assert list((store.STATE / "models").iterdir()) == []


# ---------------------------------------------------------------- photo uploads

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\r\n--pixels\r\n"  # looks like part of a multipart body: it must still arrive intact


class Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def parse_multipart(headers: dict, body: bytes) -> dict[str, tuple[str | None, str, bytes]]:
    """{field: (file name, content type, content)} of a multipart/form-data request."""
    raw = b"Content-Type: " + headers["Content-type"].encode() + b"\r\n\r\n" + body
    message = BytesParser(policy=policy.default).parsebytes(raw)
    return {
        part.get_param("name", header="content-disposition"): (
            part.get_filename(),
            part.get_content_type(),
            part.get_payload(decode=True),
        )
        for part in message.iter_parts()
    }


def capture_upload(monkeypatch, result: object = True) -> dict:
    seen: dict = {}

    def accept(request, timeout):
        seen.update(url=request.full_url, headers=dict(request.header_items()), body=request.data, timeout=timeout)
        return Reply(json.dumps({"ok": True, "result": result}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", accept)
    return seen


def test_an_album_goes_up_as_multipart_with_json_for_what_is_not_text(monkeypatch):
    seen = capture_upload(monkeypatch, [{"message_id": 9}])
    media = [{"type": "photo", "media": "attach://photo0", "caption": "reports-desktop.png"}]
    params = {"chat_id": 111, "message_thread_id": 7, "media": media}

    result = telegram.http_upload(TOKEN)("sendMediaGroup", params, {"photo0": ("reports-desktop.png", PNG)})

    assert result == [{"message_id": 9}] and seen["url"] == f"{telegram.API}/bot{TOKEN}/sendMediaGroup"
    assert seen["headers"]["Content-type"].startswith("multipart/form-data; boundary=")
    fields = parse_multipart(seen["headers"], seen["body"])
    assert fields["chat_id"][2] == b"111" and fields["message_thread_id"][2] == b"7"
    assert json.loads(fields["media"][2]) == media
    assert fields["photo0"] == ("reports-desktop.png", "image/png", PNG)
    assert seen["timeout"] == telegram.UPLOAD_TIMEOUT


def test_a_file_name_cannot_inject_headers_or_parts(monkeypatch):
    seen = capture_upload(monkeypatch)
    evil = 'x.png"\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n999'

    telegram.http_upload(TOKEN)("sendPhoto", {"chat_id": 111}, {"photo": (evil, PNG)})

    body = seen["body"]
    assert body.count(b"Content-Disposition:") == 2 and body.count(b'name="chat_id"') == 1  # one part each, as sent
    fields = parse_multipart(seen["headers"], body)
    assert set(fields) == {"chat_id", "photo"} and fields["chat_id"][2] == b"111"
    file_name = fields["photo"][0]
    assert file_name and file_name.startswith("x.png") and not {"\r", "\n", '"'} & set(file_name)


@pytest.mark.parametrize(
    "failure",
    [
        lambda request: urllib.error.HTTPError(request.full_url, 413, "Too Large", {}, io.BytesIO(b"<html>too big</html>")),
        lambda request: urllib.error.HTTPError(
            request.full_url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"ok": false, "description": "Bad Request: PHOTO_INVALID_DIMENSIONS"}'),
        ),
        lambda request: urllib.error.URLError(OSError("nodename nor servname provided")),
        lambda request: http.client.InvalidURL(f"URL can't contain control characters. {request.full_url!r}"),
        lambda request: http.client.RemoteDisconnected("Remote end closed connection without response"),
        lambda request: ConnectionResetError(54, "Connection reset by peer"),
        lambda request: TimeoutError("timed out"),
    ],
    ids=["too-big", "bad-image", "offline", "invalid-url", "dropped", "reset", "timeout"],
)
def test_upload_errors_never_reveal_the_token(monkeypatch, failure):
    def refuse(request, timeout):
        raise failure(request)

    monkeypatch.setattr(urllib.request, "urlopen", refuse)

    with pytest.raises(telegram.TelegramError) as caught:
        telegram.http_upload(TOKEN)("sendMediaGroup", {"chat_id": 111}, {"photo0": ("a.png", PNG)})

    assert TOKEN not in str(caught.value) and caught.value.__cause__ is None and caught.value.__suppress_context__
    assert "sendMediaGroup" in str(caught.value)


def test_an_upload_error_carries_telegrams_reason_and_status(monkeypatch):
    def refuse(request, timeout):
        body = io.BytesIO(b'{"ok": false, "description": "Bad Request: PHOTO_INVALID_DIMENSIONS"}')
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, body)

    monkeypatch.setattr(urllib.request, "urlopen", refuse)

    with pytest.raises(telegram.TelegramError, match="PHOTO_INVALID_DIMENSIONS") as caught:
        telegram.http_upload(TOKEN)("sendPhoto", {"chat_id": 111}, {"photo": ("a.png", PNG)})

    assert caught.value.status == 400


def test_an_upload_answered_with_ok_false_or_garbage_is_an_error(monkeypatch):
    for answer in (b'{"ok": false, "description": "Forbidden: bot was blocked"}', b"<html>not json</html>"):
        monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout, answer=answer: Reply(answer))
        with pytest.raises(telegram.TelegramError) as caught:
            telegram.http_upload(TOKEN)("sendPhoto", {"chat_id": 111}, {"photo": ("a.png", PNG)})
        assert TOKEN not in str(caught.value)


# ---------------------------------------------------------------- what Telegram takes as a photo


def png_header(width: int, height: int) -> bytes:
    return (
        telegram.PNG_SIGNATURE
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
        + bytes(4)
    )


def jpeg_header(width: int, height: int, marker: int = 0xC0, before: bytes = b"") -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    frame = bytes([0xFF, marker]) + struct.pack(">HBHHB", 17, 8, height, width, 3) + b"\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + before + app0 + frame


def test_the_size_of_a_png_or_a_jpeg_is_read_from_its_header():
    assert telegram.image_size(png_header(1440, 900)) == (1440, 900)
    assert telegram.image_size(jpeg_header(390, 844)) == (390, 844)
    assert telegram.image_size(jpeg_header(390, 844, marker=0xC2)) == (390, 844)  # progressive
    # Padding comes before a marker, and a segment such as a comment is stepped over by its length.
    comment = b"\xff\xff\xfe" + struct.pack(">H", 7) + b"hello"
    assert telegram.image_size(jpeg_header(1, 2, before=comment)) == (1, 2)


@pytest.mark.parametrize(
    "image",
    [
        b"",
        b"GIF89a, not a photo",
        telegram.PNG_SIGNATURE + bytes(4),
        png_header(1, 1)[:20],  # cut inside its header
        b"\xff\xd8\xff",
        b"\xff\xd8\xff\xe0\x00",
        jpeg_header(5, 5)[:-12],  # cut inside its frame, before the width
        b"\xff\xd8\xff\x00\x00\x00\x00\x00\x00\x00\x00",  # not a segment
    ],
)
def test_the_size_of_what_is_not_an_image_or_has_a_cut_header_is_unknown(image):
    assert telegram.image_size(image) is None
    assert telegram.photo_shape_refusal(image) is None  # Telegram will be the judge of it


@pytest.mark.parametrize(
    ("width", "height", "refused"),
    [
        (1440, 900, False),
        (390, 844, False),
        (5000, 5000, False),  # width plus height: exactly 10000
        (5000, 5001, True),
        (400, 8000, False),  # the longer side exactly 20 times the shorter
        (390, 8000, True),
        (8000, 390, True),
        (0, 100, True),
    ],
)
def test_telegrams_limits_on_the_shape_of_a_photo(width, height, refused):
    assert (telegram.photo_shape_refusal(png_header(width, height)) is not None) is refused
    assert (telegram.photo_shape_refusal(jpeg_header(width, height)) is not None) is refused
