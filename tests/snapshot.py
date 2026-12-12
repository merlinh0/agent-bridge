"""Snapshots of the messages: the exact text each kind of message renders to, in tests/fixtures/messages/<name>.txt.

A snapshot is the review artifact. It shows a message as the phone does: bold words as **bold**, linked words as
[words](address), and one `buttons:` line per row of buttons under it (a button that opens an address shows it too).
`UPDATE_SNAPSHOTS=1 pytest` rewrites them; without it a snapshot that differs, or is missing, fails the test.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path

from agent_bridge.style import EMOJI, LINE_MAX

FIXTURES = Path(__file__).parent / "fixtures" / "messages"
ALLOWED = {c for c in "".join(EMOJI.values()) if unicodedata.category(c) == "So"} | {"👀"}  # 👀 is a reaction, named in the help
JARGON = (
    "finished its turn",
    "waiting_on_user",
    "typed into",
    "capture_screen",
    "transcript",
    "idle",
    "envoyer",
    "annuler",
    "approuv",
)


def render(params: dict) -> str:
    """A `sendMessage` or `editMessageText` call's text, entities and keyboard, as a snapshot reads."""
    raw = params["text"].encode("utf-16-le")  # entities count UTF-16 code units
    out, at = [], 0
    for e in sorted(params.get("entities", ()), key=lambda e: e["offset"]):
        start, end = e["offset"] * 2, (e["offset"] + e["length"]) * 2
        assert start >= at and end <= len(raw), f"entity {e} overlaps another or leaves the text"
        words = raw[start:end].decode("utf-16-le")
        out.append(raw[at:start].decode("utf-16-le"))
        if e["type"] == "bold":
            out.append(f"**{words}**")
        elif e["type"] == "text_link":
            out.append(f"[{words}]({e['url']})")
        else:
            raise AssertionError(f"an entity the snapshots do not draw: {e}")
        at = end
    out.append(raw[at:].decode("utf-16-le"))
    for row in (params.get("reply_markup") or {}).get("inline_keyboard", ()):
        out.append("\nbuttons: " + " ".join(f"[{b['text']}]" + (f"({b['url']})" if "url" in b else "") for b in row))
    return "".join(out) + "\n"


def check(name: str, params: dict) -> str:
    """Compare the message with its snapshot (or write it when UPDATE_SNAPSHOTS is set); returns what was rendered."""
    shown, path = render(params), FIXTURES / f"{name}.txt"
    if os.environ.get("UPDATE_SNAPSHOTS"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(shown, encoding="utf-8")
    assert path.exists(), f"no snapshot {path.name}: run with UPDATE_SNAPSHOTS=1 to write it, then read it"
    assert shown == path.read_text(encoding="utf-8"), f"{path.name} changed: run with UPDATE_SNAPSHOTS=1 and read the diff"
    return shown


def contract(shown: str) -> list[str]:
    """What a rendered message breaks of the contract in style.py: nothing, for an empty list.

    It starts with one of the nine emoji and its first sentence (up to the first link) fits LINE_MAX; no address is written out
    (a link rides on words); no emoji outside the set; none of the words a phone reader should never meet; no `owner/repo#N`.
    """
    lines = [line for line in shown.splitlines() if not line.startswith("buttons: ")]
    text = re.sub(r"\]\([^)]*\)", "]", "\n".join(lines))  # the address behind a link is not read
    first = text.split("\n")[0]
    sentence = first.replace("**", "").split("[")[0]
    problems = []
    if not first.startswith(tuple(EMOJI.values())):
        problems.append("does not start with one of the nine emoji")
    if len(sentence) > LINE_MAX:
        problems.append(f"its first sentence is {len(sentence)} characters, over {LINE_MAX}")
    if re.search(r"https?://", text):
        problems.append("writes an address out instead of putting the link on words")
    if outside := {c for c in text if unicodedata.category(c) == "So"} - ALLOWED:
        problems.append(f"uses emoji outside the set: {''.join(sorted(outside))}")
    problems += [f"uses the jargon {word!r}" for word in JARGON if word in text.lower()]
    if re.search(r"[\w.-]+/[\w.-]+#\d+", text):
        problems.append("names a pull request with its owner")
    return problems
