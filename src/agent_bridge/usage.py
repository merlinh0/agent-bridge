"""What an omp agent's session files say it spent: USD, tokens and the models it ran on.

The reader is forge bench's (`agent_forge.bench._usages`), ported: every transcript under the given paths counts, the
main session, its subagents and its side calls (titles, captions) alike. A subagent forked from its parent starts with
copies of the parent's entries, under the same id and with the cost zeroed, so each id counts once: the copy that
carries the cost. Claude Code transcripts record no cost: they are not read here.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

TOKEN_KEYS = (("input", "input"), ("output", "output"), ("cache_read", "cacheRead"), ("cache_write", "cacheWrite"))


@dataclass
class Usage:
    cost_usd: float = 0.0
    tokens: dict[str, int] = field(default_factory=lambda: {name: 0 for name, _ in TOKEN_KEYS})
    models: list[str] = field(default_factory=list)  # provider/model of every assistant message, sorted


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _cost(usage: dict) -> float:
    cost = usage.get("cost")
    return _number(cost.get("total")) if isinstance(cost, dict) else 0.0


def files(session_dir: str | None, session_file: str | None) -> list[Path]:
    """Every transcript of one agent: all under its session directory, or an adopted session's file and its subagents' directory."""
    if session_dir:
        return sorted(Path(session_dir).rglob("*.jsonl"))
    if session_file:
        path = Path(session_file)
        return [path, *sorted(path.with_suffix("").rglob("*.jsonl"))] if path.suffix == ".jsonl" else []
    return []


def read(paths: Iterable[Path]) -> Usage:
    """Totals over `paths`. A file that cannot be read is an error (OSError): a partial total would pass for a whole one."""
    by_id: dict[str, tuple[dict, str | None]] = {}
    for path in paths:
        with path.open(encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f):
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                message = entry.get("message")
                if entry.get("type") == "model_usage":
                    usage, model = entry.get("usage"), None
                elif isinstance(message, dict) and message.get("role") == "assistant":
                    usage = message.get("usage")
                    provider, name = message.get("provider"), message.get("model")
                    model = f"{provider}/{name}" if provider and name else name
                else:
                    continue
                if not isinstance(usage, dict):
                    continue
                key = entry["id"] if isinstance(entry.get("id"), str) else f"{path}:{n}"
                if key not in by_id or _cost(usage) > _cost(by_id[key][0]):
                    by_id[key] = (usage, model)
    total = Usage()
    models: set[str] = set()
    for usage, model in by_id.values():
        total.cost_usd += _cost(usage)
        for name, key in TOKEN_KEYS:
            total.tokens[name] += int(_number(usage.get(key)))
        if isinstance(model, str):
            models.add(model)
    total.models = sorted(models)
    return total
