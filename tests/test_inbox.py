"""forge's inbox, read and answered: files another program wrote, and the command that applies the answer. No real forge."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import threading
import time
from pathlib import Path

import pytest

from agent_bridge import inbox

RID = "ab00000000000001"


def item(**fields) -> dict:
    return {
        "version": 1,
        "id": RID,
        "kind": "checklist-item",
        "title": "Add checklist item: money in floats",
        "body": "Seen in PR #12 and PR #19.",
        "actions": ["approve", "reject"],
        "source": "forge learn",
        "created_at": "2026-12-11T03:00:00Z",
        **fields,
    }


def leave(tmp_path: Path, data: object, name: str = f"{RID}.json") -> Path:
    path = tmp_path / name
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


def script(tmp_path: Path, body: str) -> str:
    path = tmp_path / "forge"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return str(path)


# ---------------------------------------------------------------- where it is, and what is in it


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "/home/me/.local/state/forge/inbox"),
        ({"XDG_STATE_HOME": "/var/state"}, "/var/state/forge/inbox"),
        ({"XDG_STATE_HOME": ""}, "/home/me/.local/state/forge/inbox"),
        (
            {"FORGE_STATE_DIR": "/srv/forge"},
            "/home/me/.local/state/forge/inbox",
        ),  # forge does not read it, so neither does the bot
    ],
)
def test_the_inbox_is_where_forge_puts_it(env, expected):
    assert inbox.directory(env, Path("/home/me")) == Path(expected)


def test_only_regular_files_named_like_an_item_are_listed_oldest_first(tmp_path):
    with pytest.raises(FileNotFoundError):
        inbox.list_items(tmp_path / "nothing yet")  # forge has not made its inbox

    newer, older = "ab00000000000002", "ab00000000000009"
    leave(tmp_path, "{}", f"{newer}.json")
    leave(tmp_path, "{}", f"{older}.json")
    os.utime(tmp_path / f"{older}.json", (time.time() - 100, time.time() - 100))
    (tmp_path / "target").write_text("{}")
    (tmp_path / "ab0000000000000a.json").symlink_to(tmp_path / "target")
    (tmp_path / "ab0000000000000b.json").mkdir()
    for name in ("AB0000000000000C.json", "ab000000000000d.json", "ab0000000000000e.json.tmp", f"{newer}.answer", "notes.json"):
        leave(tmp_path, "{}", name)

    assert inbox.list_items(tmp_path) == [older, newer]


def test_an_item_is_read_with_every_field_checked(tmp_path):
    leave(tmp_path, item(extra="ignored"))

    read = inbox.read_item(tmp_path, RID)

    assert (read.id, read.kind, read.title, read.body, read.actions) == (
        RID,
        "checklist-item",
        "Add checklist item: money in floats",
        "Seen in PR #12 and PR #19.",
        ("approve", "reject"),
    )
    assert len(read.digest) == 16


def test_the_digest_follows_what_is_shown_so_that_a_rewritten_item_is_not_the_one_that_was_shown(tmp_path):
    path = leave(tmp_path, item())
    first = inbox.read_item(tmp_path, RID).digest
    assert inbox.read_item(tmp_path, RID).digest == first

    path.write_text(json.dumps(item(created_at="2026-12-12T03:00:00Z", source="forge scout", payload={"x": 1})))
    assert inbox.read_item(tmp_path, RID).digest == first  # what the user is not shown does not make it another item

    for changed in (
        {"body": "Seen in PR #12, #19 and #23."},
        {"title": "Add checklist item: money in floats and decimals"},
        {"kind": "eval-case"},
        {"actions": ["approve"]},
    ):
        path.write_text(json.dumps(item(**changed)))
        assert inbox.read_item(tmp_path, RID).digest != first, changed


def test_actions_are_offered_in_one_order_whatever_forge_wrote(tmp_path):
    leave(tmp_path, item(actions=["reject", "approve"]))
    assert inbox.read_item(tmp_path, RID).actions == ("approve", "reject")
    leave(tmp_path, item(kind="report", actions=[]))
    assert inbox.read_item(tmp_path, RID).actions == ()
    leave(tmp_path, item(actions=["approve"]))
    assert inbox.read_item(tmp_path, RID).actions == ("approve",)


@pytest.mark.parametrize(
    ("data", "phrase"),
    [
        ("not json", "is not JSON"),
        pytest.param("[" * 50_000, "is not JSON", id="arrays nested deeper than the parser follows"),
        pytest.param('{"a":' * 12_000, "is not JSON", id="objects nested deeper than the parser follows"),
        ("[1]", "is not a JSON object"),
        (item(version=2), "version this agent-bridge does not read"),
        (item(version=True), "version this agent-bridge does not read"),
        (item(version="1"), "version this agent-bridge does not read"),
        (item(id="ab00000000000002"), "another id"),
        (item(kind="poem"), "kind this agent-bridge does not know"),
        (item(title=""), "no usable title"),
        (item(title="   "), "no usable title"),
        (item(title="x" * 121), "no usable title"),
        (item(title="two\nlines"), "no usable title"),
        (item(title=7), "no usable title"),
        (item(body="x" * 3501), "no usable body"),
        (item(body=None), "no usable body"),
        (item(actions="approve"), "actions it cannot offer"),
        (item(actions=["approve", "delete"]), "actions it cannot offer"),
        (item(actions=["approve", "approve"]), "actions it cannot offer"),
        (item(source=None), "does not say what wrote it"),
    ],
)
def test_an_item_that_is_not_what_forge_writes_is_refused_with_the_reason(tmp_path, data, phrase):
    leave(tmp_path, data)

    with pytest.raises(inbox.ItemError, match=phrase):
        inbox.read_item(tmp_path, RID)


def test_the_limits_of_the_contract_are_inside_what_is_accepted(tmp_path):
    leave(tmp_path, item(title="t" * 120, body="b" * 3500))
    assert inbox.read_item(tmp_path, RID).title == "t" * 120
    leave(tmp_path, item(body=""))
    assert inbox.read_item(tmp_path, RID).body == ""


def test_an_item_that_is_gone_a_link_or_too_large_is_not_read(tmp_path):
    with pytest.raises(FileNotFoundError):
        inbox.read_item(tmp_path, RID)

    (tmp_path / "target").write_text(json.dumps(item()))
    (tmp_path / f"{RID}.json").symlink_to(tmp_path / "target")
    with pytest.raises(inbox.ItemError, match="is a link, which is refused"):
        inbox.read_item(tmp_path, RID)

    (tmp_path / f"{RID}.json").unlink()
    leave(tmp_path, json.dumps(item(body="x" * 3500)) + " " * inbox.MAX_FILE)
    with pytest.raises(inbox.ItemError, match="is larger than 64 KiB"):
        inbox.read_item(tmp_path, RID)


def test_an_item_at_the_limits_of_the_contract_fits_the_size_cap_however_it_is_escaped(tmp_path):
    worst = item(title="🚀" * 120, body="🚀" * 1750 + "\u2028" * 1750)  # JSON escapes each one: 12 bytes, 6 bytes
    leave(tmp_path, json.dumps(worst))

    assert len(inbox.read_item(tmp_path, RID).body) == 3500
    assert (tmp_path / f"{RID}.json").stat().st_size < inbox.MAX_FILE


def test_an_item_that_is_not_a_regular_file_is_not_read(tmp_path):
    os.mkfifo(tmp_path / f"{RID}.json")

    with pytest.raises(inbox.ItemError, match="is not a regular file"):
        inbox.read_item(tmp_path, RID)


# ---------------------------------------------------------------- the answer and the result


def test_an_answer_is_written_whole_and_read_back_and_nothing_else_is_an_answer(tmp_path):
    assert inbox.read_answer(tmp_path, RID) is None

    inbox.write_answer(tmp_path, RID, "approve")

    assert inbox.read_answer(tmp_path, RID) == "approve" and os.listdir(tmp_path) == [f"{RID}.answer"]
    assert (tmp_path / f"{RID}.answer").stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="not an answer"):
        inbox.write_answer(tmp_path, RID, "maybe")
    (tmp_path / f"{RID}.answer").write_text("delete everything")
    with pytest.raises(inbox.ItemError, match="neither approve nor reject"):
        inbox.read_answer(tmp_path, RID)


def test_a_result_is_what_forge_wrote_and_anything_else_is_refused(tmp_path):
    assert inbox.read_result(tmp_path, RID) is None

    leave(tmp_path, {"ok": True, "message": "added", "at": "2026-12-11T03:00:00Z"}, f"{RID}.result")
    assert inbox.read_result(tmp_path, RID) == inbox.Result(True, "added")
    leave(tmp_path, {"ok": False, "message": "the profile is dirty"}, f"{RID}.result")
    assert inbox.read_result(tmp_path, RID) == inbox.Result(False, "the profile is dirty")

    for bad in (
        "nonsense",
        "[]",
        {"ok": "yes", "message": "x"},
        {"ok": 1, "message": "x"},
        {"ok": True},
        {"ok": True, "message": 3},
        "[" * 50_000,  # nested deeper than the parser follows: RecursionError, not ValueError
        '{"a":' * 12_000,
    ):
        leave(tmp_path, bad, f"{RID}.result")
        with pytest.raises(inbox.ItemError, match="not what forge writes"):
            inbox.read_result(tmp_path, RID)


# ---------------------------------------------------------------- forge inbox apply


def test_apply_runs_forge_from_the_given_directory_with_its_environment_and_nothing_on_stdin(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    forge = script(tmp_path, 'echo "$@" > args; pwd > cwd; echo "$MARK" > mark; cat > stdin')

    assert inbox.apply(RID, forge=forge, cwd=home, env={**os.environ, "MARK": "kept"}) == (0, "")

    assert (home / "args").read_text() == f"inbox apply {RID}\n" and (home / "mark").read_text() == "kept\n"
    assert Path((home / "cwd").read_text().strip()).resolve() == home.resolve() and (home / "stdin").read_text() == ""


@pytest.mark.parametrize(
    ("body", "code", "last"),
    [
        ("exit 0", 0, ""),
        ('echo "forge: error: the profile is dirty" >&2; exit 1', 1, "forge: error: the profile is dirty"),
        ('echo "Traceback" >&2; echo "ValueError: boom" >&2; echo >&2; echo "  " >&2; exit 3', 3, "ValueError: boom"),
        ('echo "usage: forge inbox apply <id>" >&2; exit 2', 2, "usage: forge inbox apply <id>"),
        ('printf "partial \\377 line" >&2; exit 1', 1, "partial \ufffd line"),
    ],
)
def test_apply_returns_the_exit_code_and_the_last_line_of_stderr(tmp_path, body, code, last):
    assert inbox.apply(RID, forge=script(tmp_path, body), cwd=tmp_path) == (code, last)


def test_apply_stops_a_forge_that_takes_too_long_with_everything_it_started(tmp_path):
    forge = script(tmp_path, f'sleep 60 & echo $! > "{tmp_path}/child"; sleep 60')
    started = time.monotonic()

    with pytest.raises(RuntimeError, match="took more than 1.5 s and was stopped"):
        inbox.apply(RID, forge=forge, cwd=tmp_path, timeout=1.5)

    assert time.monotonic() - started < 10  # not the minute the script sleeps for
    child = int((tmp_path / "child").read_text())
    for _ in range(50):  # the child of the script went with it
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the child of forge is still running")


def test_apply_stops_forge_and_what_it_started_when_told_to(tmp_path):
    forge = script(tmp_path, f'sleep 60 & echo $! > "{tmp_path}/child"; sleep 60')
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    started = time.monotonic()

    with pytest.raises(RuntimeError, match="stopped because the bot is stopping"):
        inbox.apply(RID, forge=forge, cwd=tmp_path, timeout=60, cancel=cancel)

    assert time.monotonic() - started < 10  # not the minute that forge sleeps for, nor the timeout
    child = int((tmp_path / "child").read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the child of forge is still running")


def test_running_finds_an_apply_by_its_command_line_whoever_started_it(tmp_path):
    rid = secrets.token_hex(8)  # nobody else's: the process table is the whole machine's
    gate = tmp_path / "gate"
    forge = script(tmp_path, f'while [ ! -e "{gate}" ]; do sleep 0.05; done')
    started = subprocess.Popen([forge, "inbox", "apply", rid], start_new_session=True)  # as the bot starts it, or a user does
    try:
        for _ in range(100):  # the process exists once Popen returns, but give the table a moment
            if inbox.running(rid):
                break
            time.sleep(0.05)
        assert inbox.running(rid) is True
        assert inbox.running(secrets.token_hex(8)) is False  # another item's apply is not this one
    finally:
        gate.write_text("")
        started.wait(15)
    assert inbox.running(rid) is False


def test_running_cannot_tell_without_pgrep_or_when_it_fails_or_hangs_and_takes_nothing_but_an_item_id(tmp_path, monkeypatch):
    rid = secrets.token_hex(8)
    monkeypatch.setenv("PATH", str(tmp_path))  # no pgrep in it
    assert inbox.running(rid) is None

    monkeypatch.setattr(inbox, "PGREP_SECONDS", 0.3)
    pgrep = tmp_path / "pgrep"
    for body in ("exit 3", "exit 2", "exec /bin/sleep 5"):  # an internal error, a bad call, and no answer in time
        pgrep.write_text(f"#!/bin/sh\n{body}\n")
        pgrep.chmod(0o755)
        assert inbox.running(rid) is None, body

    for bad in ("", "ab", "AB00000000000001", ".*", "ab00000000000001 -x", "ab0000000000000g"):
        with pytest.raises(ValueError, match="not an item id"):
            inbox.running(bad)


def test_apply_stops_forge_when_the_bot_itself_is_interrupted(tmp_path, monkeypatch):
    forge = script(tmp_path, f'echo $$ > "{tmp_path}/pid"; sleep 60')
    real, interrupted = subprocess.Popen.communicate, []

    def communicate(self, *args, **kwargs):
        if not interrupted:
            interrupted.append(True)
            for _ in range(100):  # let the script start
                if (tmp_path / "pid").exists():
                    break
                time.sleep(0.05)
            raise KeyboardInterrupt
        return real(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate)

    with pytest.raises(KeyboardInterrupt):
        inbox.apply(RID, forge=forge, cwd=tmp_path)

    pid = int((tmp_path / "pid").read_text())
    for _ in range(50):  # not left running, with its pipes closed on it
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("forge is still running")


def test_apply_says_when_forge_cannot_be_found_or_run(tmp_path, monkeypatch):
    monkeypatch.setattr(inbox, "find_forge", lambda: None)
    with pytest.raises(RuntimeError, match="forge was not found on PATH.*AGENT_BRIDGE_FORGE"):
        inbox.apply(RID, cwd=tmp_path)

    plain = tmp_path / "forge"
    plain.write_text("#!/bin/sh\nexit 0\n")  # not executable
    with pytest.raises(RuntimeError, match="could not run forge"):
        inbox.apply(RID, forge=str(plain), cwd=tmp_path)


def test_forge_is_found_from_the_environment_then_the_path_then_the_usual_install(tmp_path, monkeypatch):
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    (home / ".local/bin").mkdir(parents=True)
    bin_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.delenv("AGENT_BRIDGE_FORGE", raising=False)
    assert inbox.find_forge() is None

    usual = home / ".local/bin/forge"
    usual.write_text("#!/bin/sh\n")
    usual.chmod(0o755)
    assert inbox.find_forge() == str(usual)  # a bot started with a short PATH still finds forge's usual install

    on_path = bin_dir / "forge"
    on_path.write_text("#!/bin/sh\n")
    on_path.chmod(0o755)
    assert inbox.find_forge() == str(on_path)  # the forge on PATH is the one that is meant

    chosen = tmp_path / "mine"
    chosen.write_text("#!/bin/sh\n")
    chosen.chmod(0o755)
    monkeypatch.setenv("AGENT_BRIDGE_FORGE", str(chosen))
    assert inbox.find_forge() == str(chosen)
    chosen.chmod(0o644)  # not runnable: it is not taken for forge
    assert inbox.find_forge() == str(on_path)
