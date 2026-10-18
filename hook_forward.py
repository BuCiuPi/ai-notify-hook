"""Forward one agent hook event to the running overlay.

Codex and Antigravity run `AINotifyHook.exe --hook <agent> <event>` for each event, with the
event's JSON on stdin. That command works the same from cmd, PowerShell and bash, which
curl with `|| true` would not. It always exits 0 with no output, so the agent carries on as if
no hook were there. On SessionStart it starts the overlay if it isn't running.
"""

import json
import os
import subprocess
import sys
import time
import urllib.request

URL = "http://127.0.0.1:47821/event"


def read_stdin():
    try:
        if sys.stdin is not None:
            return sys.stdin.buffer.read()
    except (OSError, ValueError, AttributeError):
        pass
    # A windowed exe has no sys.stdin even when the hook pipes JSON in; read the handle itself.
    import ctypes
    import msvcrt
    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    handle = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
    if not handle or handle == ctypes.c_void_p(-1).value:
        return b""
    try:
        with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb") as f:
            return f.read()
    except OSError:
        return b""


def post(body):
    req = urllib.request.Request(URL, body, {"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2).close()


def launch():
    """Start the overlay detached, so it outlives this hook process (and the agent's job object)."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable]
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        cmd = [os.path.join(os.path.dirname(sys.executable), "pythonw.exe"), os.path.join(here, "ai_notify_hook.py")]
    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    for extra in (0x01000000, 0):    # CREATE_BREAKAWAY_FROM_JOB, if the job allows it
        try:
            subprocess.Popen(cmd, creationflags=flags | extra, close_fds=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue


def forward(agent, event=None):
    raw = read_stdin()
    try:
        ev = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return 0
    if not isinstance(ev, dict):
        return 0
    ev["_agent"] = agent
    if event:
        ev.setdefault("hook_event_name", event)
    body = json.dumps(ev).encode()
    try:
        post(body)
    except OSError:
        if ev.get("hook_event_name") != "SessionStart":
            return 0
        launch()
        for _ in range(20):
            time.sleep(0.25)
            try:
                post(body)
                break
            except OSError:
                pass
    return 0
