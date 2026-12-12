"""How every message the bot and the daily brief write looks on a phone: one module, so the two cannot drift apart.

The contract:
- One idea per message: one emoji from EMOJI, then one short sentence (LINE_MAX characters before a link). Details go behind a
  button (Details, Report, Prompt), never in the message.
- No bare addresses: a link rides on words (`link`). A pull request is written as its title, or `repo#N` when it has none
  (`pr_label`), never with the owner in front.
- Plain English: no state names, no file paths and no jargon that the user did not ask for.
- The agent's name is in bold only where the message is not already in that agent's own topic.
"""

from __future__ import annotations

from dataclasses import dataclass, field

EMOJI = {
    "done": "✅",
    "problem": "⚠",
    "needs_you": "🆘",
    "pull_request": "🔀",
    "message": "💬",
    "ticket": "📋",
    "agent": "🤖",
    "first": "👉",
    "brief": "☀️",
}  # the whole set: each emoji means one thing everywhere, so nothing else is used
LINE_MAX = 90  # characters of a message's sentence, a link's words and a button's label not counted (a target, not a limit)
PR_TITLE_MAX = 60  # a pull request's title as a link's words
NO_PREVIEW = {"is_disabled": True}  # Telegram's link_preview_options: a link must not fill the screen with a card


def utf16(text: str) -> int:
    """Telegram counts the offsets and lengths of message entities in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def clip(text: str, n: int) -> str:
    """`text` on one line (every run of blanks is one space) and at most `n` characters: cut at a word end when one is near,
    with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= n:
        return text
    head = text[: n - 1]
    cut = head.rfind(" ")
    if cut >= n * 2 // 3:  # a word end close enough: the cut loses less than a third of the room
        head = head[:cut]
    return head.rstrip(" ,;:-") + "…"


def link(text: str, url: str) -> tuple[str, dict]:
    """The words `text` that link to `url`, with the entity that makes them a link; `Message.add` places it."""
    if not text:
        raise ValueError("a link needs words")
    return text, {"type": "text_link", "offset": 0, "length": utf16(text), "url": url}


def bold(text: str) -> tuple[str, dict]:
    """The words `text` in bold, with their entity; `Message.add` places it."""
    if not text:
        raise ValueError("bold needs words")
    return text, {"type": "bold", "offset": 0, "length": utf16(text)}


def pr_label(repo: str | None, number: int, title: str | None) -> str:
    """A pull request as the phone names it: its title (cut to PR_TITLE_MAX), else `repo#N`. Never the owner: `acme/web` is
    `web`. Words for `link`."""
    if title and (shown := clip(title, PR_TITLE_MAX)):
        return shown
    name = (repo or "").rstrip("/").rsplit("/", 1)[-1]
    return f"{name}#{number}" if name else f"#{number}"


@dataclass
class Message:
    """A message as it is sent: its text, the entities over words of it, and the rows of buttons under it."""

    text: str = ""
    entities: list[dict] = field(default_factory=list)
    buttons: list[list[dict]] = field(default_factory=list)

    @classmethod
    def line(cls, kind: str, *parts: str | tuple[str, dict] | Message) -> Message:
        """`<emoji> <parts>`: the emoji of `kind` (a key of EMOJI), a space, then the parts (see `add`)."""
        return cls().add(EMOJI[kind], " ", *parts)

    def add(self, *parts: str | tuple[str, dict] | Message) -> Message:
        """Append, in order: words, the `(words, entity)` of `link` or `bold`, or another message's text and entities."""
        for part in parts:
            if isinstance(part, str):
                text, entities = part, []
            elif isinstance(part, Message):
                text, entities = part.text, part.entities
            else:
                text, entities = part[0], [part[1]]
            shift = utf16(self.text)
            self.entities += [{**e, "offset": e["offset"] + shift} for e in entities]
            self.text += text
        return self

    def row(self, *buttons: dict) -> Message:
        """Add a row of inline buttons under the message; no buttons, no row (Telegram refuses an empty one)."""
        if buttons:
            self.buttons.append(list(buttons))
        return self

    def params(self) -> dict:
        """What `sendMessage` takes besides the chat: the text, its entities and its keyboard, and no link preview."""
        out: dict = {"text": self.text, "link_preview_options": NO_PREVIEW}
        if self.entities:
            out["entities"] = self.entities
        if self.buttons:
            out["reply_markup"] = {"inline_keyboard": self.buttons}
        return out
