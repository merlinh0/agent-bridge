"""Telegram Bot API over HTTPS, with long polling: no webhook, so nothing on this machine listens on the network.

The bot token is read from the macOS Keychain (or AGENT_BRIDGE_TELEGRAM_TOKEN) and never appears in
errors or logs: the request URL, which contains it, is never formatted into a message.
"""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

API = "https://api.telegram.org"
KEYCHAIN_SERVICE = "agent-bridge-telegram"
MAX_TEXT = 4096  # Telegram's limit for one message
MAX_FILE = 20 * 1024 * 1024  # the largest file the Bot API lets a bot download
HTTP_TIMEOUT = 30

Transport = Callable[[str, dict], object]  # (method, params) -> the "result" field
TOKEN_SHAPE = re.compile(r"[0-9]{5,}:[A-Za-z0-9_-]{30,}")  # what @BotFather issues


class TelegramError(RuntimeError):
    def __init__(self, method: str, detail: str, status: int | None = None) -> None:
        super().__init__(f"Telegram {method} failed: {detail}")
        self.status = status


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
        body = _fetch(method, request, HTTP_TIMEOUT + int(params.get("timeout", 0)))  # long polls hold the request open
        try:
            data = json.loads(body)
        except ValueError:
            raise TelegramError(method, "unreadable response") from None
        if not isinstance(data, dict) or not data.get("ok"):
            raise TelegramError(method, _description(body))
        return data["result"]

    return call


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
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = e.reason if isinstance(e, urllib.error.URLError) else e
        raise TelegramError(what, f"{type(reason).__name__}: {reason}") from None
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
