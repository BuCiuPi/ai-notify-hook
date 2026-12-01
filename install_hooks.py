"""Add (or with --uninstall, remove) the AI Notify Hook entries in each agent's hook config:

    Claude Code   ~/.claude/settings.json
    Codex         ~/.codex/hooks.json            (only if ~/.codex exists)
    Antigravity   ~/.gemini/config/hooks.json    (only if Antigravity is installed)

User-level hooks fire for every session on this machine. Each file is backed up to
<name>.ai-notify-hook.bak first. The installed app runs this itself: `AINotifyHook.exe --install`
/ `--uninstall`.
"""

import ctypes
import json
import os
import pathlib
import shutil
import sys

HOME = pathlib.Path.home()
URL = "http://127.0.0.1:47821/event"
# Claude Code runs hooks in bash. Hook JSON arrives on stdin; curl forwards it.
# "|| true" keeps the hook quiet when the overlay isn't running.
COMMAND = f"curl -s -m 2 -H 'Content-Type: application/json' --data-binary @- {URL} >/dev/null 2>&1 || true"

CLAUDE_EVENTS = {
    "Stop": None,
    "Notification": None,
    "UserPromptSubmit": None,
    "SessionEnd": None,
    "SessionStart": None,         # records the session's window (you just opened it)
}
# Live events for the "AI Notify Factory" board (every tool call, so `http` hooks: no process per call).
# PreToolUse also carries AskUserQuestion / ExitPlanMode, which make the decision cards.
CLAUDE_LIVE_EVENTS = {
    "PreToolUse": "*",
    "PostToolUse": "*",
    "PostToolUseFailure": "*",
    "PermissionRequest": "*",
    "SubagentStart": None,
    "SubagentStop": None,
    "PreCompact": None,
    "PostCompact": None,
    "StopFailure": None,
}
CODEX_EVENTS = ["SessionStart", "UserPromptSubmit", "Stop", "PermissionRequest", "SessionEnd"]
ANTIGRAVITY_EVENTS = ["SessionStart", "PreInvocation", "Stop"]
ANTIGRAVITY_NAME = "ai-notify-hook"


def no_spaces(path):
    """The 8.3 short form of a path with spaces, so it needs no quotes in any shell."""
    if " " not in path:
        return path
    buf = ctypes.create_unicode_buffer(1024)
    return buf.value if ctypes.windll.kernel32.GetShortPathNameW(path, buf, 1024) else path


def launch_target():
    """The command that runs the overlay: the built .exe, or pythonw + the script.
    Unquoted with forward slashes, it runs the same from cmd, PowerShell and bash."""
    if getattr(sys, "frozen", False):
        parts = [sys.executable]
    else:
        parts = [str(pathlib.Path(sys.executable).with_name("pythonw.exe")),
                 str(pathlib.Path(__file__).resolve().parent / "ai_notify_hook.py")]
    return " ".join(no_spaces(p).replace("\\", "/") for p in parts)


def hook_command(agent, event):
    return f"{launch_target()} --hook {agent} {event}"


def load(path):
    if not path.exists():
        return {}
    shutil.copy(path, path.with_name(path.name + ".ai-notify-hook.bak"))
    return json.loads(path.read_text(encoding="utf-8") or "{}")


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def ours(group):
    return any("127.0.0.1:47821" in h.get("command", "") or " --hook " in h.get("command", "")
               or "127.0.0.1:47821" in h.get("url", "") for h in group.get("hooks", []))


def strip(hooks):
    """Drop our entries (also those from the old name, FocusPing) from a Claude/Codex hooks map."""
    for event in list(hooks):
        hooks[event] = [g for g in hooks[event] if not ours(g)]
        if not hooks[event]:
            del hooks[event]


def claude(uninstall):
    path = HOME / ".claude" / "settings.json"
    settings = load(path)
    hooks = settings.setdefault("hooks", {})
    strip(hooks)
    if not uninstall:
        for event, matcher in CLAUDE_EVENTS.items():
            group = {"hooks": [{"type": "command", "command": COMMAND, "timeout": 5}]}
            if matcher:
                group = {"matcher": matcher, **group}
            hooks.setdefault(event, []).append(group)
        for event, matcher in CLAUDE_LIVE_EVENTS.items():
            group = {"hooks": [{"type": "http", "url": URL, "timeout": 2}]}
            if matcher:
                group = {"matcher": matcher, **group}
            hooks.setdefault(event, []).append(group)
        # On session start: launch the overlay unless it's already listening. It quits by
        # itself once no agent process is left.
        launch = f"curl -s -m 1 http://127.0.0.1:47821/ >/dev/null 2>&1 || ({launch_target()} >/dev/null 2>&1 &)"
        hooks.setdefault("SessionStart", []).append(
            {"hooks": [{"type": "command", "command": launch, "timeout": 5}]})
    if not hooks:
        del settings["hooks"]
    save(path, settings)
    return path


# Plan usage (5-hour / weekly limits) only reaches Claude Code's status line command, as
# `rate_limits` in its stdin JSON. We copy that JSON to the overlay with tee + curl and pass it
# on unchanged, so an existing status line keeps working exactly as before.
STATUS_URL = "http://127.0.0.1:47821/statusline"
STATUS_POST = f"curl -s -m 1 -H 'Content-Type: application/json' --data-binary @- {STATUS_URL} >/dev/null 2>&1"
STATUS_PREFIX = f"tee >({STATUS_POST}) | "
STATUS_ONLY = f"{STATUS_POST}; true"


def statusline(uninstall):
    """Wrap (or unwrap) ~/.claude/settings.json's statusLine so the overlay sees rate_limits."""
    path = HOME / ".claude" / "settings.json"
    settings = load(path)
    sl = settings.get("statusLine") or {}
    cmd = sl.get("command", "") if sl.get("type", "command") == "command" else None
    if cmd is None:
        return path  # not a command status line: leave it alone
    original = cmd[len(STATUS_PREFIX):] if cmd.startswith(STATUS_PREFIX) else ("" if cmd == STATUS_ONLY else cmd)
    if uninstall:
        if original:
            settings["statusLine"] = {**sl, "command": original}
        else:
            settings.pop("statusLine", None)
    else:
        settings["statusLine"] = {**sl, "type": "command",
                                  "command": STATUS_PREFIX + original if original else STATUS_ONLY}
    save(path, settings)
    return path


def codex(uninstall):
    if not (HOME / ".codex").is_dir():
        return None
    path = HOME / ".codex" / "hooks.json"
    if uninstall and not path.exists():
        return None
    data = load(path)
    hooks = data.setdefault("hooks", {})
    strip(hooks)
    if not uninstall:
        for event in CODEX_EVENTS:
            hooks.setdefault(event, []).append(
                {"hooks": [{"type": "command", "command": hook_command("codex", event), "timeout": 10}]})
    save(path, data)
    return path


def antigravity(uninstall):
    installed = (pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Antigravity IDE").is_dir() \
        or (HOME / ".gemini" / "antigravity-ide").is_dir() or (HOME / ".gemini" / "antigravity-cli").is_dir()
    path = HOME / ".gemini" / "config" / "hooks.json"
    if not installed and not path.exists():
        return None
    if uninstall and not path.exists():
        return None
    data = load(path)
    data.pop(ANTIGRAVITY_NAME, None)
    if not uninstall:
        data[ANTIGRAVITY_NAME] = {event: [{"type": "command", "command": hook_command("antigravity", event),
                                           "timeout": 10}] for event in ANTIGRAVITY_EVENTS}
    save(path, data)
    return path


def update(uninstall=False):
    claude_path = claude(uninstall)
    statusline(uninstall)
    done = [p for p in (claude_path, codex(uninstall), antigravity(uninstall)) if p]
    return ("Removed" if uninstall else "Installed") + " AI Notify Hook entries in:\n" + \
        "\n".join(f"  {p}" for p in done)


if __name__ == "__main__":
    print(update("--uninstall" in sys.argv))
