"""Telegram Bot API over HTTPS, with long polling: no webhook, so nothing on this machine listens on the network.

The bot token is read from the macOS Keychain (or AGENT_BRIDGE_TELEGRAM_TOKEN) and never appears in
errors or logs: the request URL, which contains it, is never formatted into a message. That holds for
JSON requests, file downloads and multipart uploads alike: they all fail through `_fetch`.
"""

from __future__ import annotations

import http.client
import json
import mimetypes
import re
import secrets
import struct
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

API = "https://api.telegram.org"
KEYCHAIN_SERVICE = "agent-bridge-telegram"
MAX_TEXT = 4096  # Telegram's limit for one message
MAX_FILE = 20 * 1024 * 1024  # the largest file the Bot API lets a bot download
MAX_PHOTO = 10 * 1024 * 1024  # the largest photo it accepts as a photo
MAX_ALBUM = 10  # photos in one sendMediaGroup
MAX_PHOTO_SIDES = 10_000  # a photo's width plus its height, in pixels, at most
MAX_PHOTO_RATIO = 20  # and its longer side over its shorter, at most
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JPEG_SIGNATURE = b"\xff\xd8\xff"
HTTP_TIMEOUT = 30
UPLOAD_TIMEOUT = 120  # seconds without progress while photos go up a slow link

Transport = Callable[[str, dict], object]  # (method, params) -> the "result" field
Uploader = Callable[
    [str, dict, Mapping[str, tuple[str, bytes]]], object
]  # (method, params, {field: (file name, bytes)}) -> "result"
TOKEN_SHAPE = re.compile(r"[0-9]{5,}:[A-Za-z0-9_-]{30,}")  # what @BotFather issues


class TelegramError(RuntimeError):
    def __init__(self, method: str, detail: str, status: int | None = None, *, reached: bool = True) -> None:
        super().__init__(f"Telegram {method} failed: {detail}")
        self.status = status
        # False only when the request provably never left this machine (no connection could be made): Telegram cannot have
        # acted on it, whatever it asked. True is "it may have been received": a timeout waiting for the answer, a dropped
        # connection, an answer that cannot be read. A caller that must not send twice treats True as unknown.
        self.reached = reached


def read_token(env: Mapping[str, str]) -> str:
    """The bot token, checked for shape: a mis-pasted token would otherwise surface in an HTTP library error."""
    store_it = f'  security add-generic-password -U -a "$USER" -s {KEYCHAIN_SERVICE} -w'
    token = env.get("AGENT_BRIDGE_TELEGRAM_TOKEN", "").strip()
    if not token and sys.platform == "darwin":
        found = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"], capture_output=True, text=True, check=False
        )
        if found.returncode == 0 and not found.stdout.strip():
            raise RuntimeError(
                f"the Keychain item {KEYCHAIN_SERVICE} exists but is empty. Store the token again with\n{store_it}"
            )
        token = found.stdout.strip() if found.returncode == 0 else ""
    if not token:
        raise RuntimeError(
            f"no Telegram bot token. Create a bot with @BotFather, then store its token with\n{store_it}\n"
            "(or set AGENT_BRIDGE_TELEGRAM_TOKEN)"
        )
    if not TOKEN_SHAPE.fullmatch(token):
        raise RuntimeError(f"the stored Telegram token does not look like one from @BotFather. Store it again with\n{store_it}")
    return token


def http_transport(token: str) -> Transport:
    def call(method: str, params: dict) -> object:
        request = urllib.request.Request(
            f"{API}/bot{token}/{method}", data=json.dumps(params).encode(), headers={"Content-Type": "application/json"}
        )
        # Long polls hold the request open.
        return _result(method, _fetch(method, request, HTTP_TIMEOUT + int(params.get("timeout", 0))))

    return call


def http_upload(token: str) -> Uploader:
    """The same call for the methods that carry files (sendPhoto, sendMediaGroup), as multipart/form-data."""

    def call(method: str, params: dict, files: Mapping[str, tuple[str, bytes]]) -> object:
        body, content_type = _multipart(params, files)
        request = urllib.request.Request(f"{API}/bot{token}/{method}", data=body, headers={"Content-Type": content_type})
        return _result(method, _fetch(method, request, UPLOAD_TIMEOUT))

    return call


def _multipart(params: dict, files: Mapping[str, tuple[str, bytes]]) -> tuple[bytes, str]:
    """(body, Content-Type) of a multipart/form-data request.

    What is not text (a list of `media`, a chat id) is sent as JSON, as the Bot API expects. A file's name comes
    from whoever saved the file, so only plain characters of it reach the headers.
    """
    boundary = secrets.token_hex(16)
    parts = []
    for key, value in params.items():
        text = value if isinstance(value, str) else json.dumps(value)
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{text}\r\n'.encode())
    for field, (filename, content) in files.items():
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "file"
        kind = mimetypes.guess_type(safe)[0] or "application/octet-stream"
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{safe}"\r\nContent-Type: {kind}\r\n\r\n'
        )
        parts += [head.encode(), content, b"\r\n"]
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _result(method: str, body: bytes) -> object:
    try:
        data = json.loads(body)
    except ValueError:
        raise TelegramError(method, "unreadable response") from None
    if not isinstance(data, dict) or not data.get("ok"):
        raise TelegramError(method, _description(body))
    return data["result"]


def http_download(token: str) -> Callable[[str], bytes]:
    """Fetch a file `getFile` returned (voice notes). The Bot API serves files up to 20 MB."""

    def fetch(file_path: str) -> bytes:
        body = _fetch("file download", urllib.request.Request(f"{API}/file/bot{token}/{file_path}"), HTTP_TIMEOUT, MAX_FILE)
        if len(body) > MAX_FILE:
            raise TelegramError("file download", "the file is larger than the 20 MB the Bot API serves")
        return body

    return fetch


def _fetch(what: str, request: urllib.request.Request, timeout: float, limit: int = -1) -> bytes:
    """The response body. Errors never quote the request URL, which holds the token."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(limit + 1 if limit >= 0 else -1)
            # A bounded read stops quietly when the connection closes early; a body shorter than the
            # announced length must not pass for the whole file.
            if getattr(response, "length", None) and (limit < 0 or len(body) <= limit):
                raise http.client.IncompleteRead(body)
            return body
    except urllib.error.HTTPError as e:
        raise TelegramError(what, f"HTTP {e.code}: {_description(e.read())}", e.code) from None
    except urllib.error.URLError as e:
        # urlopen raises URLError only while it connects and writes the request (DNS, a refused or timed-out connection, TLS):
        # nothing Telegram could act on was sent. A failure while waiting for the answer is a bare OSError, below.
        raise TelegramError(what, f"{type(e.reason).__name__}: {e.reason}", reached=False) from None
    except (TimeoutError, OSError) as e:
        raise TelegramError(what, f"{type(e).__name__}: {e}") from None
    except (http.client.HTTPException, ValueError) as e:
        # Only the type: some of these (InvalidURL) quote the request URL.
        raise TelegramError(what, f"{type(e).__name__} (connection dropped or unreadable response)") from None


def _description(body: bytes) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return "no details"
    return str(data.get("description") or "no details") if isinstance(data, dict) else "no details"


def chunks(text: str, size: int = MAX_TEXT) -> list[str]:
    """Split text into messages Telegram accepts, at line breaks when possible."""
    text = text.strip() or "(empty)"
    parts: list[str] = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > size // 2 else size
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    return [*parts, text]


def image_size(image: bytes) -> tuple[int, int] | None:
    """(width, height) from the header of a PNG or a JPEG; None for anything else, or a header that is cut short."""
    if image.startswith(PNG_SIGNATURE):
        # The first chunk is IHDR: its length (4 bytes), "IHDR", then the width and the height, 4 bytes each.
        return struct.unpack(">II", image[16:24]) if image[12:16] == b"IHDR" and len(image) >= 24 else None
    if not image.startswith(JPEG_SIGNATURE):
        return None
    i = 2
    while i + 4 <= len(image):  # walk the segments up to the first start-of-frame
        if image[i] != 0xFF:
            return None
        marker = image[i + 1]
        if marker == 0xFF:  # padding
            i += 1
        elif marker == 0x01 or 0xD0 <= marker <= 0xD9:  # no length: restart, start and end of image
            i += 2
        elif 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # a frame: length, precision, height, width
            if i + 9 > len(image):
                return None
            height, width = struct.unpack(">HH", image[i + 5 : i + 9])
            return width, height
        else:
            i += 2 + struct.unpack(">H", image[i + 2 : i + 4])[0]
    return None


def photo_shape_refusal(image: bytes) -> str | None:
    """Why Telegram would not take this PNG or JPEG as a photo, whatever its size in bytes: its width and height may add up
    to 10000 pixels at most, and the longer must not be over 20 times the shorter. None when it should, or when the header cannot be read."""
    size = image_size(image)
    if size is None:
        return None
    width, height = size
    if width + height > MAX_PHOTO_SIDES:
        return f"{width}×{height} px, over {MAX_PHOTO_SIDES} for width plus height"
    if max(width, height) > MAX_PHOTO_RATIO * min(width, height):
        return f"{width}×{height} px, longer than {MAX_PHOTO_RATIO} times its shorter side"
    return None
