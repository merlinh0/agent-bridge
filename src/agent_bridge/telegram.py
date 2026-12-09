"""Telegram Bot API over HTTPS, with long polling: no webhook, so nothing on this machine listens on the network.

The bot token is read from the macOS Keychain (or AGENT_BRIDGE_TELEGRAM_TOKEN) and never appears in
errors or logs: the request URL, which contains it, is never formatted into a message.
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

API = "https://api.telegram.org"
KEYCHAIN_SERVICE = "agent-bridge-telegram"
MAX_TEXT = 4096  # Telegram's limit for one message
HTTP_TIMEOUT = 30

Transport = Callable[[str, dict], object]  # (method, params) -> the "result" field


class TelegramError(RuntimeError):
    def __init__(self, method: str, detail: str, status: int | None = None) -> None:
        super().__init__(f"Telegram {method} failed: {detail}")
        self.status = status


def read_token(env: Mapping[str, str]) -> str:
    if token := env.get("AGENT_BRIDGE_TELEGRAM_TOKEN", "").strip():
        return token
    store_it = f'  security add-generic-password -U -a "$USER" -s {KEYCHAIN_SERVICE} -w'
    if sys.platform == "darwin":
        found = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"], capture_output=True, text=True, check=False
        )
        if found.returncode == 0 and found.stdout.strip():
            return found.stdout.strip()
        if found.returncode == 0:
            raise RuntimeError(
                f"the Keychain item {KEYCHAIN_SERVICE} exists but is empty. Store the token again with\n{store_it}"
            )
    raise RuntimeError(
        f"no Telegram bot token. Create a bot with @BotFather, then store its token with\n{store_it}\n"
        "(or set AGENT_BRIDGE_TELEGRAM_TOKEN)"
    )


def http_transport(token: str) -> Transport:
    def call(method: str, params: dict) -> object:
        request = urllib.request.Request(
            f"{API}/bot{token}/{method}", data=json.dumps(params).encode(), headers={"Content-Type": "application/json"}
        )
        timeout = HTTP_TIMEOUT + int(params.get("timeout", 0))  # long polls hold the request open
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.load(response)
        except urllib.error.HTTPError as e:
            raise TelegramError(method, f"HTTP {e.code}: {_description(e.read())}", e.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = e.reason if isinstance(e, urllib.error.URLError) else e
            raise TelegramError(method, f"{type(reason).__name__}: {reason}") from None
        if not isinstance(data, dict) or not data.get("ok"):
            raise TelegramError(method, _description(json.dumps(data).encode()))
        return data["result"]

    return call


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
