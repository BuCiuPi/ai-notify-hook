"""Add (or with --uninstall, remove) the AI Notify Hook entries in ~/.claude/settings.json.

User-level hooks fire for every Claude Code session on this machine.
A backup is written to settings.json.ai-notify-hook.bak first.
"""

import json
import pathlib
import shutil
import sys

URL = "http://127.0.0.1:47821/event"
# Hook JSON arrives on stdin; curl forwards it. "|| true" keeps the hook quiet
# when the overlay isn't running.
COMMAND = f"curl -s -m 2 -H 'Content-Type: application/json' --data-binary @- {URL} >/dev/null 2>&1 || true"

# On session start: launch the overlay unless it's already listening. It quits by
# itself once no Claude Code process is left.
PYTHONW = pathlib.Path(sys.executable).with_name("pythonw.exe").as_posix()
SCRIPT = (pathlib.Path(__file__).resolve().parent / "ai_notify_hook.py").as_posix()
LAUNCH = (f"curl -s -m 1 http://127.0.0.1:47821/ >/dev/null 2>&1 || "
          f"(\"{PYTHONW}\" \"{SCRIPT}\" >/dev/null 2>&1 &)")

EVENTS = {
    "Stop": None,
    "Notification": None,
    "UserPromptSubmit": None,
    "SessionEnd": None,
    "SessionStart": None,         # records the session's window (you just opened it)
    "PreToolUse": "AskUserQuestion|ExitPlanMode",
}

path = pathlib.Path.home() / ".claude" / "settings.json"
settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
if path.exists():
    shutil.copy(path, path.with_name("settings.json.ai-notify-hook.bak"))

hooks = settings.setdefault("hooks", {})
# Drop any previous entries (from AI Notify Hook or its old name, FocusPing) so the script is idempotent.
for event in list(hooks):
    hooks[event] = [g for g in hooks[event]
                    if not any("127.0.0.1:47821" in h.get("command", "") for h in g.get("hooks", []))]
    if not hooks[event]:
        del hooks[event]

if "--uninstall" not in sys.argv:
    for event, matcher in EVENTS.items():
        group = {"hooks": [{"type": "command", "command": COMMAND, "timeout": 5}]}
        if matcher:
            group = {"matcher": matcher, **group}
        hooks.setdefault(event, []).append(group)
    hooks.setdefault("SessionStart", []).append(
        {"hooks": [{"type": "command", "command": LAUNCH, "timeout": 5}]})

if not hooks:
    del settings["hooks"]
path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
print(("Removed" if "--uninstall" in sys.argv else "Installed") + f" AI Notify Hook entries in {path}")
