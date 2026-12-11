"""Command line: `agent-bridge serve | install | uninstall | doctor | models | status | diff | ledger | auto-approve | notify | telegram | voice | brief`."""

from __future__ import annotations

import argparse
import contextlib
import importlib.resources
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from . import __version__, store

SERVER_NAME = "agent-bridge"
# omp loads every hook in this directory when a session starts.
OMP_HOOKS = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".omp/agent") / "hooks/post"
NOTIFY_HOOK = OMP_HOOKS / "agent-bridge-notify.ts"
REPOSITORY = "git+https://github.com/merlinh0/agent-bridge"
STOP_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))


def desktop_config_path() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "Claude/claude_desktop_config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Claude/claude_desktop_config.json"


def server_command() -> list[str]:
    """The command Claude should launch: this very installation, by absolute path."""
    launcher = Path(sys.argv[0]).absolute()
    if launcher.name == SERVER_NAME and launcher.is_file():
        return [str(launcher), "serve"]
    return [sys.executable, "-m", "agent_bridge", "serve"]


def _read_desktop_config(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        sys.exit(f"{path} is not valid JSON ({e}); fix it and run this command again.")
    if not isinstance(config, dict) or not isinstance(config.get("mcpServers", {}), dict):
        sys.exit(f"{path} does not look like a Claude Desktop config; nothing was changed.")
    return config


def _write_desktop_config(path: Path, config: dict) -> None:
    """Replace the config atomically, keeping one private backup of the previous version."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        shutil.copyfile(path, backup)
        backup.chmod(0o600)  # the config can hold other servers' tokens
    store.write_json(path, config)


def _install_desktop(command: list[str], dry_run: bool) -> str:
    path = desktop_config_path()
    config = _read_desktop_config(path)
    entry = {"command": command[0], "args": command[1:]}
    if config.get("mcpServers", {}).get(SERVER_NAME) == entry:
        return f"Claude Desktop: already registered ({path})"
    if dry_run:
        return f"Claude Desktop: would add '{SERVER_NAME}' to {path}"
    config.setdefault("mcpServers", {})[SERVER_NAME] = entry
    _write_desktop_config(path, config)
    return f"Claude Desktop: registered in {path} (previous version saved as {path.name}.bak). Quit and reopen Claude Desktop."


def _claude_code(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["claude", "mcp", *args], check=False, capture_output=True, encoding="utf-8", errors="replace")


def _install_claude_code(command: list[str], dry_run: bool) -> str:
    if not shutil.which("claude"):
        return "Claude Code: not installed, skipped"
    if dry_run:
        return f"Claude Code: would run `claude mcp add --scope user {SERVER_NAME} -- {' '.join(command)}`"
    _claude_code("remove", "--scope", "user", SERVER_NAME)
    added = _claude_code("add", "--scope", "user", SERVER_NAME, "--", *command)
    if added.returncode != 0:
        return f"Claude Code: registration failed: {(added.stderr or added.stdout).strip()}"
    return "Claude Code: registered for every project (user scope)"


def cmd_install(args: argparse.Namespace) -> None:
    command = server_command()
    if not args.no_desktop:
        print(_install_desktop(command, args.dry_run))
    if not args.no_claude_code:
        print(_install_claude_code(command, args.dry_run))
    print("\nNext: `agent-bridge doctor` checks Tern, omp and Claude Code.")


def cmd_uninstall(args: argparse.Namespace) -> None:
    path = desktop_config_path()
    config = _read_desktop_config(path)
    if config.get("mcpServers", {}).pop(SERVER_NAME, None) is not None:
        _write_desktop_config(path, config)
        print(f"Claude Desktop: removed from {path}")
    if shutil.which("claude") and _claude_code("remove", "--scope", "user", SERVER_NAME).returncode == 0:
        print("Claude Code: removed")
    print(f"Agent state and worktrees in {store.STATE} are kept; delete them yourself once merged.")


def _report(ok: bool, label: str, detail: str = "", fix: str = "") -> bool:
    line = f"{'✓' if ok else '✗'} {label}"
    if detail:
        line += f": {detail}"
    if fix and not ok:
        line += f"\n    fix: {fix}"
    print(line)
    return ok


def cmd_doctor(args: argparse.Namespace) -> None:
    from . import models, server, tern

    required = [
        _report(
            bool(tern.EXE),
            "Tern CLI",
            tern.EXE or "not found",
            "install Tern (https://docs.stencil.so/tern) or set AGENT_BRIDGE_TERN",
        )
    ]
    if tern.EXE:
        try:
            tern.tern("ls", "--json")
            required.append(_report(True, "Tern running"))
        except RuntimeError as e:
            required.append(_report(False, "Tern running", str(e), "open Tern"))
    required.append(
        _report(
            bool(models.OMP),
            "omp",
            models.OMP or "not found",
            "install omp (https://github.com/can1357/oh-my-pi) or set AGENT_BRIDGE_OMP",
        )
    )
    if models.OMP:
        try:
            catalog = models.Models().catalog()
            providers = ", ".join(sorted({m["provider"] for m in catalog}))
            required.append(
                _report(
                    bool(catalog),
                    "omp models",
                    f"{len(catalog)} chat models from {providers}",
                    "run `omp` and log in to a provider",
                )
            )
        except (RuntimeError, ValueError) as e:
            required.append(_report(False, "omp models", str(e), "run `omp models` to see the error"))
    required.append(_report(shutil.which("git") is not None, "git", shutil.which("git") or "not found"))
    from . import checkouts

    if tern.EXE:
        listed = subprocess.run([tern.EXE, "plugin", "list"], check=False, capture_output=True, text=True).stdout
        _report(
            "agent-bridge" in listed,
            "Tern plugin (optional: Agents panel)",
            "",
            "tern plugin install github.com/merlinh0/agent-bridge/tern-plugin",
        )
    if checkouts.BACKEND == "ovnfs":
        _report(True, "agent isolation", f"ovnfs checkouts ({checkouts.OVNFS})")
    else:
        detail = "git worktrees" + (
            "" if checkouts.OVNFS else "; install ovnfs to keep node_modules, .env and caches in agents' copies"
        )
        _report(True, "agent isolation", detail)

    _report(bool(server.CLAUDE), "Claude Code (optional, engine=claude)", server.CLAUDE or "not found")
    desktop = desktop_config_path()
    registered = SERVER_NAME in _read_desktop_config(desktop).get("mcpServers", {})
    _report(registered, "Claude Desktop registration", str(desktop), "agent-bridge install")
    if shutil.which("claude"):
        _report(_claude_code("get", SERVER_NAME).returncode == 0, "Claude Code registration", "", "agent-bridge install")
    allowed = store.read_config().get("allow_auto_approve")
    print(f"  auto_approve: {'allowed' if allowed else 'refused (enable with `agent-bridge auto-approve on`)'}")
    print(f"  notifications: {'on' if NOTIFY_HOOK.exists() else 'off (enable with `agent-bridge notify on`)'}")
    from . import agents, inbox, voice

    print(f"  voice notes: {'ready (local whisper.cpp)' if voice.find() else 'off: ' + '; '.join(voice.missing())}")
    print(f"  ship and PR follow-up: {'ready (gh)' if agents.GH else 'off: install the GitHub CLI (gh), then `gh auth login`'}")
    forge = inbox.find_forge()
    print(
        f"  forge's inbox on the phone: {'ready (' + forge + ')' if forge else 'off: install forge, or set AGENT_BRIDGE_FORGE'}"
    )
    print("\nAll required checks passed." if all(required) else "\nSome required checks failed.")
    sys.exit(0 if all(required) else 1)


def cmd_models(args: argparse.Namespace) -> None:
    from . import server

    print(json.dumps(server.list_models(filter=args.filter, refresh=args.refresh), indent=2))


def cmd_status(args: argparse.Namespace) -> None:
    """Every agent with its state, model, branch and report: what the Tern plugin shows."""
    from . import agents, tern

    blocks = tern.scan()
    reports = [{**agents.report(t, blocks), "tern_block": t.get("block")} for t in store.all_tasks()]
    if args.json:
        print(json.dumps(reports))
        return
    if not reports:
        print("No agents.")
    for r in reports:
        line = f"{r['name']:<24} {r['state']:<12} {r['model']} · {r['thinking']}"
        print(line + (f"  [{r['branch']}]" if r.get("branch") else "") + (f"\n    ! {r['warning']}" if r.get("warning") else ""))


def cmd_diff(args: argparse.Namespace) -> None:
    from . import agents

    print(agents.diff(store.load(args.name), args.path, args.stat))


def cmd_ledger(args: argparse.Namespace) -> None:
    """Cost, wall time and outcome of every agent the bridge ran, and the totals per merged pull request. Reads only."""
    from . import ledger

    since = ledger.parse_day(args.since) if args.since else None
    until = ledger.parse_day(args.until) if args.until else None
    chosen = ledger.select(ledger.load(), since, until)
    print((ledger.render_json if args.format == "json" else ledger.render_md)(chosen, since, until))


def cmd_auto_approve(args: argparse.Namespace) -> None:
    """The one switch no MCP tool can flip: whether agents may be started with auto_approve."""
    config = store.read_config()
    config["allow_auto_approve"] = args.state == "on"
    store.write_config(config)
    print(f"auto_approve is now {'allowed' if config['allow_auto_approve'] else 'refused'} ({store.CONFIG})")


def cmd_notify(args: argparse.Namespace) -> None:
    """Install or remove the omp hook that shows a notification when a session finishes its turn."""
    if args.state == "off":
        NOTIFY_HOOK.unlink(missing_ok=True)
        print("Notifications off.")
        return
    OMP_HOOKS.mkdir(parents=True, exist_ok=True)
    NOTIFY_HOOK.write_text(importlib.resources.files("agent_bridge").joinpath("notify_hook.ts").read_text(encoding="utf-8"))
    print(f"Notifications on ({NOTIFY_HOOK}). omp sessions started from now on will notify you when they finish a turn.")


def _now() -> datetime:
    return datetime.now().astimezone()


def _log(line: str) -> None:
    """One line of the bot's output. A terminal shows it as it is. A file or a pipe (launchd's log) is read later: the line starts
    with the time and its UTC offset."""
    if sys.stdout.isatty():
        print(line, flush=True)
    else:
        text = line.lstrip("\n")
        print(f"{_now().isoformat(timespec='seconds')} {text}", flush=True)


def _why_stopped(code: object) -> str:
    signum = code - 128 if isinstance(code, int) else 0
    return f"Stopped by {signal.Signals(signum).name}." if signum in STOP_SIGNALS else f"Stopped (exit {code})."


def cmd_telegram(args: argparse.Namespace) -> None:
    """Run the Telegram bot in the foreground (messages go to the orchestrator, agents report back), or manage the launchd job that
    runs it without a terminal (`install`, `remove`, `status`)."""
    from . import bot_schedule, botlock, launchd, remote, telegram

    if args.action:
        if args.unpair:
            raise ValueError("--unpair belongs to `agent-bridge telegram`, not to its job")
        scheduler = bot_schedule.live(server_command()[:-1])  # this installation's launcher, without `serve`
        if code := getattr(scheduler, args.action)():
            sys.exit(code)
        return
    settings = store.STATE / "telegram.json"
    if args.unpair:
        if (running := botlock.holder()) is not None:
            # The running bot keeps the paired account in memory and would write it back.
            raise RuntimeError(
                f"the bot is running ({running}); stop it with Ctrl-C in its tab, or with `agent-bridge telegram remove` when "
                "launchd runs it, then unpair"
            )
        settings.unlink(missing_ok=True)
        print("Unpaired. The next `agent-bridge telegram` prints a new pairing code.")
        return
    if launchd.rotate_log(bot_schedule.log_path()):  # under launchd stdout is that file: it is moved aside when it has grown
        _log(
            f"{bot_schedule.log_path().name} was over {launchd.LOG_MAX_BYTES} bytes: its earlier lines are in {bot_schedule.log_path().name}.1"
        )
    _log(f"Starting the bot (pid {os.getpid()})")  # in a log, the line an error follows says when it happened
    with botlock.hold():  # before anything else: two bots starting together must not both get as far as polling
        if remote.Settings.load(settings).user_id is None and not sys.stdin.isatty():
            raise RuntimeError(
                "the bot is not paired yet, and no terminal is attached to show its pairing code (it would go to a log nobody reads, "
                "and pairing closes after 10 minutes): run `agent-bridge telegram` in a terminal, send the code it prints to your bot, "
                "stop it with Ctrl-C, then start it again"
            )
        token = telegram.read_token(os.environ)
        api = telegram.http_transport(token)
        bot = api("getMe", {})
        _log(f"Telegram bot @{bot['username']} (https://t.me/{bot['username']})")
        try:
            backend = remote.live_backend(server_command(), telegram.http_download(token), telegram.http_upload(token))
            with _ends_on_signals():
                remote.Bridge(api, backend, settings, _log).run_forever()
        except KeyboardInterrupt:
            _log("\nStopped.")
        except SystemExit as e:  # a stop signal: _ends_on_signals turned it into one
            _log(_why_stopped(e.code))
            raise


@contextlib.contextmanager
def _ends_on_signals() -> Iterator[None]:
    """Let SIGTERM (kill, launchd, a shutdown) and SIGHUP (the terminal was closed) end the bot as Ctrl-C does: by raising in
    the main thread, so that its `finally` blocks run and stop the forge applies it started. Left to their default action they
    end the process on the spot, and forge (which has a session of its own) goes on with nobody to say how it ended.

    A second signal while the bot cleans up gets the default action back, and ends the process at once. A signal that was
    ignored at start (`nohup` does that to SIGHUP) stays ignored.
    """
    handled: list[int] = []

    def stop(signum: int, _frame: object) -> None:
        for number in handled:
            signal.signal(number, signal.SIG_DFL)
        raise SystemExit(128 + signum)

    before = {}
    for number in STOP_SIGNALS:
        if signal.getsignal(number) is not signal.SIG_IGN:
            before[number] = signal.signal(number, stop)
            handled.append(number)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def cmd_brief(args: argparse.Namespace) -> None:
    """The daily brief on Telegram: `run` it now, or have launchd run it each morning (`install`, `remove`, `status`)."""
    from . import brief, brief_schedule, launchd

    if args.dry_run and args.action != "run":
        raise ValueError("--dry-run belongs to `agent-bridge brief run`")
    if args.action == "run":
        if launchd.rotate_log(brief.log_path()):  # under launchd stdout is brief.log: it is moved aside when it has grown
            print(
                f"{brief.log_path().name} was over {launchd.LOG_MAX_BYTES} bytes: its earlier lines are in {brief.log_path().name}.1"
            )
        brief.run(brief.live(), dry_run=args.dry_run)
        return
    scheduler = brief_schedule.live(server_command()[:-1])  # this installation's launcher, without `serve`
    if code := getattr(scheduler, args.action)():
        sys.exit(code)


def cmd_voice(args: argparse.Namespace) -> None:
    """Set up local transcription of Telegram voice notes, or try it on an audio file."""
    from . import voice

    if args.action == "test":
        if not args.file:
            raise ValueError("usage: agent-bridge voice test <audio file>")
        transcriber = voice.find(str(store.read_config().get("voice_language") or "auto"))
        if transcriber is None:
            raise RuntimeError("voice notes are not set up: " + "; ".join(voice.missing()))
        try:
            audio = Path(args.file).read_bytes()
        except OSError as e:
            raise RuntimeError(f"cannot read {args.file}: {e.strerror}") from e
        print(transcriber(audio))
        return
    tools = [need for need in voice.missing() if "speech models" not in need]
    if tools:
        raise RuntimeError("install these first, then run `agent-bridge voice setup` again: " + "; ".join(tools))
    shown: dict[str, int] = {}

    def progress(name: str, done: int, total: int) -> None:
        percent = done * 100 // total
        if percent >= shown.get(name, -10) + 10:
            shown[name] = percent
            print(f"  {name}: {percent}% of {total / 1_000_000:.1f} MB", flush=True)

    print(f"Downloading the speech models into {voice.model_path(voice.SPEECH).parent} (once, checked by SHA-256)...")
    voice.download_models(progress)
    print("Voice notes are ready. Send one to your bot; `agent-bridge voice test <file>` tries a local file.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog=SERVER_NAME, description="Orchestrate coding agents in Tern from Claude.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the MCP server on stdio (what Claude launches)")
    p = sub.add_parser("install", help="register the server in Claude Desktop and Claude Code")
    p.add_argument("--no-desktop", action="store_true", help="skip Claude Desktop")
    p.add_argument("--no-claude-code", action="store_true", help="skip Claude Code")
    p.add_argument("--dry-run", action="store_true", help="show what would change")
    sub.add_parser("uninstall", help="unregister from Claude Desktop and Claude Code")
    sub.add_parser("doctor", help="check Tern, omp, Claude Code and the registrations")
    p = sub.add_parser("models", help="print available models and the current auto tiers")
    p.add_argument("--filter", help="only models whose name contains this text")
    p.add_argument("--refresh", action="store_true", help="re-fetch provider catalogs first")
    p = sub.add_parser("status", help="every agent with its state, model and branch")
    p.add_argument("--json", action="store_true", help="the full reports, as JSON")
    p = sub.add_parser("diff", help="what an agent changed since its base commit")
    p.add_argument("name")
    p.add_argument("path", nargs="?", help="only this file or directory")
    p.add_argument("--stat", action="store_true", help="only the per-file summary")
    p = sub.add_parser("ledger", help="cost, time and outcome per agent and per merged pull request (reads only)")
    p.add_argument("--since", metavar="DAY", help="first day counted, YYYY-MM-DD in Europe/Paris")
    p.add_argument("--until", metavar="DAY", help="first day not counted, YYYY-MM-DD in Europe/Paris")
    p.add_argument("--format", choices=["md", "json"], default="md")
    p = sub.add_parser("auto-approve", help="allow or refuse agents that run tools without asking (refused by default)")
    p.add_argument("state", choices=["on", "off"])
    p = sub.add_parser("notify", help="desktop notification when an omp session finishes its turn")
    p.add_argument("state", choices=["on", "off"])
    p = sub.add_parser("telegram", help="drive your agents from Telegram: run the bot, or keep it running with launchd")
    p.add_argument(
        "action",
        nargs="?",
        choices=["install", "remove", "status"],
        help="install, remove, status: the launchd job that runs the bot at login; without one, the bot runs in the foreground",
    )
    p.add_argument("--unpair", action="store_true", help="forget the paired Telegram account")
    p = sub.add_parser("brief", help="the daily brief on Telegram: run it, or schedule it with launchd")
    p.add_argument(
        "action",
        choices=["run", "install", "remove", "status"],
        help="run: post it now; install, remove, status: the launchd job",
    )
    p.add_argument("--dry-run", action="store_true", help="run: print the brief; send nothing and write no state")
    p = sub.add_parser("voice", help="local transcription of Telegram voice notes (whisper.cpp)")
    p.add_argument("action", choices=["setup", "test"], help="setup: download the model; test: transcribe a file")
    p.add_argument("file", nargs="?", help="audio file for `test`")
    args = parser.parse_args(argv)
    commands = {
        "install": cmd_install,
        "uninstall": cmd_uninstall,
        "doctor": cmd_doctor,
        "models": cmd_models,
        "status": cmd_status,
        "diff": cmd_diff,
        "ledger": cmd_ledger,
        "auto-approve": cmd_auto_approve,
        "notify": cmd_notify,
        "telegram": cmd_telegram,
        "voice": cmd_voice,
        "brief": cmd_brief,
    }
    if args.cmd not in commands:
        from .server import run

        run()
        return
    try:
        commands[args.cmd](args)
    except (RuntimeError, ValueError) as e:
        sys.exit(f"agent-bridge: {e}")


if __name__ == "__main__":
    main()
