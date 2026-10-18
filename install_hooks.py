"""Add (or with --uninstall, remove) the AI Notify Hook entries in ~/.claude/settings.json.

User-level hooks fire for every Claude Code session on this machine.
A backup is written to settings.json.ai-notify-hook.bak first.
The installed app runs this itself: `AINotifyHook.exe --install` / `--uninstall`.
"""

import json
import pathlib
import shutil
import sys

URL = "http://127.0.0.1:47821/event"
# Hook JSON arrives on stdin; curl forwards it. "|| true" keeps the hook quiet
# when the overlay isn't running.
COMMAND = f"curl -s -m 2 -H 'Content-Type: application/json' --data-binary @- {URL} >/dev/null 2>&1 || true"

EVENTS = {
    "Stop": None,
    "Notification": None,
    "UserPromptSubmit": None,
    "SessionEnd": None,
    "SessionStart": None,         # records the session's window (you just opened it)
    "PreToolUse": "AskUserQuestion|ExitPlanMode",
}


def launch_target():
    """How a session start should run the overlay: the built .exe, or pythonw + the script."""
    if getattr(sys, "frozen", False):
        return f'"{pathlib.Path(sys.executable).as_posix()}"'
    pythonw = pathlib.Path(sys.executable).with_name("pythonw.exe").as_posix()
    script = (pathlib.Path(__file__).resolve().parent / "ai_notify_hook.py").as_posix()
    return f'"{pythonw}" "{script}"'


def update(uninstall=False):
    path = pathlib.Path.home() / ".claude" / "settings.json"
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if path.exists():
        shutil.copy(path, path.with_name("settings.json.ai-notify-hook.bak"))

    hooks = settings.setdefault("hooks", {})
    # Drop any previous entries (from AI Notify Hook or its old name, FocusPing) so this is idempotent.
    for event in list(hooks):
        hooks[event] = [g for g in hooks[event]
                        if not any("127.0.0.1:47821" in h.get("command", "") for h in g.get("hooks", []))]
        if not hooks[event]:
            del hooks[event]

    if not uninstall:
        for event, matcher in EVENTS.items():
            group = {"hooks": [{"type": "command", "command": COMMAND, "timeout": 5}]}
            if matcher:
                group = {"matcher": matcher, **group}
            hooks.setdefault(event, []).append(group)
        # On session start: launch the overlay unless it's already listening. It quits by
        # itself once no Claude Code process is left.
        launch = f"curl -s -m 1 http://127.0.0.1:47821/ >/dev/null 2>&1 || ({launch_target()} >/dev/null 2>&1 &)"
        hooks.setdefault("SessionStart", []).append(
            {"hooks": [{"type": "command", "command": launch, "timeout": 5}]})

    if not hooks:
        del settings["hooks"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return ("Removed" if uninstall else "Installed") + f" AI Notify Hook entries in {path}"


if __name__ == "__main__":
    print(update("--uninstall" in sys.argv))
