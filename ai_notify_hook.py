"""AI Notify Hook - an always-on-top overlay that tells you when an AI coding agent
session (Claude Code, Codex, Antigravity) is done, needs a decision, or is waiting on a permission.

Agent hooks POST their JSON to http://127.0.0.1:47821/event: Claude Code's through curl,
Codex's and Antigravity's through `--hook <agent> <event>` (hook_forward.py; see install_hooks.py). The overlay shows one card per session on whichever
monitor the mouse is on, and follows the mouse across monitors.

Click a card to jump to its session window (x just dismisses). Right-click the tray icon (or a card) for settings.
Settings are saved to %APPDATA%/AINotifyHook/settings.json.
Run with `pythonw ai_notify_hook.py` (no console window).
"""

__version__ = "1.2.0"

import sys

if __name__ == "__main__" and "--hook" in sys.argv:  # one hook event: forward it and exit, skipping the UI imports
    from hook_forward import forward
    _args = sys.argv[sys.argv.index("--hook") + 1:]
    sys.exit(forward(*_args[:2]))

import ctypes
import json
import math
import os
import queue
import threading
import time
import tkinter as tk
import winsound
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, HTTPServer

# ---- settings (defaults; the tray menu changes and saves the starred ones) ------
PORT = 47821
CORNER = "bottom-right"     # *saved: top-left | top-right | bottom-left | bottom-right
MARGIN = 16                 # px from the screen edge (at 96 DPI)
CARD_WIDTH = 380            # px (at 96 DPI)
BODY_CHARS = 160            # how much of the message to show
REMIND_EVERY = 120          # *saved: seconds; re-beep while a "needs you" card is open (0 = off)
DONE_TTL = 0                # *saved: seconds before a "done" card auto-hides (0 = keep until clicked)
SOUND = True                # *saved
ANIM_MS = 16                # animation frame interval
SLIDE_IN = 0.35             # seconds
SLIDE_OUT = 0.22
PULSE_PERIOD = 1.2          # seconds per glow pulse
DONE_PULSES = 3             # "done" cards pulse this many times; "needs you" cards pulse until handled
SHAKE_TIME = 0.5            # wobble length on reminders
POINTER_TIME = 2.0          # *saved: seconds the mouse ring + dotted line point at a new card (0 = off)
AUTO_EXIT = True            # *saved: quit when no Claude Code process is left (a session start relaunches it)
WINDOW_GLOW = True          # *saved: a glowing frame around the window of a session that needs you
DEVICE_PANEL = False        # *saved: mirror cards + session usage to an ESP32 "AI Notify Panel" over Bluetooth
GLOW_IN = 22                # px (at 96 DPI) the glow reaches in from the window edge
GLOW_LINGER = 5.0           # seconds the glow stays after you click the card or switch to the window
DEBUG_HOTKEY = (0x11, 0x12, 0x50)  # Ctrl+Alt+P shows a test card (virtual-key codes; () = off)

KINDS = {
    #  kind        stripe     title             beep
    "done":       ("#3fb950", "Done",           0x40),  # MB_ICONASTERISK
    "decision":   ("#d29922", "Needs decision", 0x30),  # MB_ICONEXCLAMATION
    "permission": ("#f85149", "Needs permission", 0x30),
    "waiting":    ("#58a6ff", "Waiting for you", 0x40),
}
NEEDS_YOU = {"decision", "permission", "waiting"}
AGENTS = {"claude": "Claude Code", "codex": "Codex", "antigravity": "Antigravity"}

BG = "#1c2128"
FG = "#e6edf3"
MUTED = "#8b949e"
BORDER = "#30363d"
KEY = "#010203"             # transparent key colour for the window background

# ---- Win32 ------------------------------------------------------------------
user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor DPI aware
except Exception:
    user32.SetProcessDPIAware()


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]


user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
user32.GetParent.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]


def own_window(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == os.getpid()


def find_window(project):
    """First visible top-level window (not ours) whose title names the project folder."""
    found = []
    title = ctypes.create_unicode_buffer(512)

    def check(hwnd, _):
        if not own_window(hwnd) and user32.IsWindowVisible(hwnd):
            user32.GetWindowTextW(hwnd, title, 512)
            if project.lower() in title.value.lower():
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(WNDENUMPROC(check), 0)
    return found[0] if found else None


dwmapi = ctypes.windll.dwmapi
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]


def window_rect(hwnd):
    """The window's visible bounds (without the invisible resize border Windows 10/11 adds)."""
    r = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)):  # DWMWA_EXTENDED_FRAME_BOUNDS
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def focus_window(hwnd):
    """Restore and raise a window. Attaching to the current foreground thread's input
    lifts Windows' foreground lock without sending any keys."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    me = kernel32.GetCurrentThreadId()
    attached = fg_thread and fg_thread != me and user32.AttachThreadInput(me, fg_thread, True)
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    if attached:
        user32.AttachThreadInput(me, fg_thread, False)
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020   # click-through
WS_EX_LAYERED = 0x00080000
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOACTIVATE = 0x0010
SWP_NOSIZE, SWP_NOMOVE = 0x0001, 0x0002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


kernel32 = ctypes.windll.kernel32
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def agent_running():
    """True while any agent process is alive: Claude Code (claude.exe, not the Claude desktop app),
    Codex (codex*.exe) or Antigravity (antigravity*.exe)."""
    snap = kernel32.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
    found = False
    ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
    while ok and not found:
        exe = entry.szExeFile.lower()
        if exe.startswith(("codex", "antigravity")) and exe.endswith(".exe"):
            found = True
        elif exe == "claude.exe":
            h = kernel32.OpenProcess(0x1000, False, entry.th32ProcessID)  # QUERY_LIMITED_INFORMATION
            path = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if h and kernel32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                found = "anthropicclaude" not in path.value.lower()  # desktop app install folder
            if h:
                kernel32.CloseHandle(h)
        ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    kernel32.CloseHandle(snap)
    return found


def cursor_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt


def monitor_under_mouse(full=False):
    """Return (handle, rect) of the monitor the cursor is on: its work area,
    or with full=True the whole monitor."""
    hmon = user32.MonitorFromPoint(cursor_pos(), 2)  # MONITOR_DEFAULTTONEAREST
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(hmon, ctypes.byref(info))
    r = info.rcMonitor if full else info.rcWork
    return hmon, (r.left, r.top, r.right, r.bottom)


# ---- event -> card ----------------------------------------------------------
def shorten(text, n=BODY_CHARS):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def tail_lines(transcript_path, size=256 * 1024):
    """The last `size` bytes of a session transcript (JSONL), as lines."""
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            return f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return []


# Hooks installed only for the factory board's live view. They come on every tool call, so they skip the session
# bookkeeping, titles, cards and panel snapshots (and do not bring back a session swiped away on a board).
LIVE_ONLY = {"PostToolUse", "PostToolUseFailure", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact"}


def live_only(ev):
    name = ev.get("hook_event_name")
    if name == "PreToolUse":  # AskUserQuestion and ExitPlanMode still make decision cards
        return ev.get("tool_name") not in ("AskUserQuestion", "ExitPlanMode")
    return name in LIVE_ONLY


def session_title(transcript_path):
    """The session's name: the one given with /rename, else the title Claude Code generated.
    Claude Code re-appends both entries as the session goes on, so the tail has them."""
    found = {}
    for line in reversed(tail_lines(transcript_path)):
        for kind, key in (("custom-title", "customTitle"), ("ai-title", "aiTitle")):
            if kind not in found and f'"type":"{kind}"' in line:
                try:
                    found[kind] = json.loads(line).get(key)
                except ValueError:
                    pass
        if found.get("custom-title"):
            break
    return found.get("custom-title") or found.get("ai-title") or ""


def last_assistant_text(transcript_path):
    """Last assistant text block from a session transcript (JSONL)."""
    for line in reversed(tail_lines(transcript_path)):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, str):
            return content
        for block in reversed(content or []):
            if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                return block["text"]
    return ""


def normalize(ev):
    """Map other agents' hook payloads onto Claude Code's field and event names."""
    agent = ev.get("_agent")
    if agent not in AGENTS:
        ev["_agent"] = "claude"
    if agent == "antigravity":
        paths = ev.get("workspacePaths") or [""]
        ev.update(session_id=ev.get("conversationId"), cwd=paths[0], transcript_path=ev.get("transcriptPath"))
        name = ev.get("hook_event_name")
        if name == "PreInvocation":
            ev["hook_event_name"] = "Working"   # the agent is busy again: clear its card
        elif name == "Stop":
            if ev.get("fullyIdle") is False:     # background tasks still running; it isn't done
                ev["hook_event_name"] = ""
            reason = ev.get("terminationReason")
            ev["last_assistant_message"] = ev.get("error") or (
                "Stopped: hit the step limit." if reason == "max_steps_exceeded" else "Finished its turn.")
    return ev


def to_card(ev):
    """Map a hook payload to (kind, body), "clear", or None (ignore)."""
    name = ev.get("hook_event_name", "")
    if name in ("UserPromptSubmit", "SessionEnd", "Working"):
        return "clear"
    if name == "PermissionRequest" and ev.get("_agent") != "claude":  # Codex asks before running a command
        # (Claude's own permission card comes from its Notification; its PermissionRequest only feeds the factory)
        inp = ev.get("tool_input") or {}
        what = inp.get("description") or inp.get("command") or ev.get("tool_name") or "a tool"
        if isinstance(what, list):
            what = " ".join(map(str, what))
        return "permission", f"Needs your approval: {what}"
    if name == "Stop":
        text = ev.get("last_assistant_message") or last_assistant_text(ev.get("transcript_path"))
        return "done", text or "Finished its turn."
    if name == "Notification":
        msg = ev.get("message", "")
        ntype = ev.get("notification_type", "")
        if "permission" in ntype or "permission" in msg.lower():
            return "permission", msg
        return "waiting", msg or "Waiting for your input."
    if name == "PreToolUse":
        tool = ev.get("tool_name")
        inp = ev.get("tool_input") or {}
        if tool == "AskUserQuestion":
            qs = inp.get("questions") or [{}]
            return "decision", qs[0].get("question", "Has a question for you.")
        if tool == "ExitPlanMode":
            return "decision", "Plan ready for your approval."
    return None


DEMO_EVENTS = [
    {"hook_event_name": "Stop", "session_id": "demo-done",
     "last_assistant_message": "Test: the session finished its task."},
    {"hook_event_name": "PreToolUse", "session_id": "demo-decision", "tool_name": "AskUserQuestion",
     "tool_input": {"questions": [{"question": "Test: which option do you pick?"}]}},
    {"hook_event_name": "Notification", "session_id": "demo-permission",
     "message": "Test: Claude needs your permission to use Bash", "notification_type": "permission_prompt"},
    {"hook_event_name": "Notification", "session_id": "demo-waiting",
     "message": "Test: Claude is waiting for your input", "notification_type": "idle_prompt"},
]


# ---- HTTP listener ------------------------------------------------------------
events = queue.Queue()
# Latest plan usage from Claude Code's status line (rate_limits.five_hour / .seven_day:
# used_percentage, resets_at). Arrives often, so it is kept here, not queued as an event.
LIMITS = {}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.path.startswith("/statusline"):  # status line JSON, see install_hooks.statusline
            try:
                rl = json.loads(raw.decode("utf-8", "replace") or "{}").get("rate_limits")
                if isinstance(rl, dict):
                    LIMITS.update({k: v for k, v in rl.items() if isinstance(v, dict)})
            except (ValueError, AttributeError):
                pass
            self.send_response(204)
            self.end_headers()
            return
        try:
            ev = normalize(json.loads(raw.decode("utf-8", "replace") or "{}"))
            ev["_hwnd"] = user32.GetForegroundWindow()  # read now, while the hook is firing
            events.put(ev)
            self.send_response(204)
        except ValueError:
            self.send_response(400)
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        if self.path.startswith("/limits"):  # debug: the last plan usage seen
            self.wfile.write(json.dumps(LIMITS).encode())
            return
        self.wfile.write(b"ai-notify-hook ok")

    def log_message(self, *args):
        pass


# ---- overlay ------------------------------------------------------------------
def blend(a, b, t):
    """Mix hex colour a toward b by t (0..1)."""
    ca = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


def ease_out(t):
    return 1 - (1 - t) ** 3


def move_window(hwnd, x, y, w, h):
    """Place a window with Win32: Tk's own geometry calls don't reliably move
    an override-redirect window once a second one exists."""
    user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", ctypes.c_uint32), ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", wintypes.BOOL), ("SuppressExternalCodecs", wintypes.BOOL)]


VP, F, PVP = ctypes.c_void_p, ctypes.c_float, ctypes.POINTER(ctypes.c_void_p)
gdi32 = ctypes.windll.gdi32
gdiplus = ctypes.windll.gdiplus
for fn, res, args in [
    (gdi32.CreateCompatibleDC, VP, [VP]),
    (gdi32.CreateDIBSection, VP, [VP, VP, wintypes.UINT, PVP, VP, wintypes.DWORD]),
    (gdi32.SelectObject, VP, [VP, VP]),
    (gdi32.DeleteObject, wintypes.BOOL, [VP]),
    (gdi32.DeleteDC, wintypes.BOOL, [VP]),
    (user32.GetDC, VP, [VP]),
    (user32.ReleaseDC, ctypes.c_int, [VP, VP]),
    (user32.UpdateLayeredWindow, wintypes.BOOL,
     [wintypes.HWND, VP, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE), VP,
      ctypes.POINTER(wintypes.POINT), wintypes.DWORD, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]),
    (gdiplus.GdiplusStartup, ctypes.c_int, [ctypes.POINTER(ctypes.c_size_t), VP, VP]),
    (gdiplus.GdipCreateBitmapFromScan0, ctypes.c_int, [ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                                      ctypes.c_int, VP, PVP]),
    (gdiplus.GdipGetImageGraphicsContext, ctypes.c_int, [VP, PVP]),
    (gdiplus.GdipSetSmoothingMode, ctypes.c_int, [VP, ctypes.c_int]),
    (gdiplus.GdipCreatePen1, ctypes.c_int, [ctypes.c_uint32, F, ctypes.c_int, PVP]),
    (gdiplus.GdipDrawEllipse, ctypes.c_int, [VP, VP, F, F, F, F]),
    (gdiplus.GdipDrawRectangle, ctypes.c_int, [VP, VP, F, F, F, F]),
    (gdiplus.GdipDeletePen, ctypes.c_int, [VP]),
    (gdiplus.GdipCreateSolidFill, ctypes.c_int, [ctypes.c_uint32, PVP]),
    (gdiplus.GdipFillEllipse, ctypes.c_int, [VP, VP, F, F, F, F]),
    (gdiplus.GdipDeleteBrush, ctypes.c_int, [VP]),
    (gdiplus.GdipDeleteGraphics, ctypes.c_int, [VP]),
    (gdiplus.GdipDisposeImage, ctypes.c_int, [VP]),
]:
    fn.restype, fn.argtypes = res, args

_gdip_token = ctypes.c_size_t()
gdiplus.GdiplusStartup(ctypes.byref(_gdip_token), ctypes.byref(GdiplusStartupInput(1)), None)


def argb(color, alpha):
    """'#rrggbb' + 0..1 alpha -> 0xAARRGGBB."""
    return (int(max(0.0, min(1.0, alpha)) * 255) << 24) | int(color[1:], 16)


def present(hwnd, x, y, w, h, shapes=()):
    """Draw anti-aliased shapes with GDI+ into a premultiplied-alpha bitmap and
    make it the window's per-pixel-alpha content at (x, y). Nothing is kept
    between frames, so memory stays flat.
    shapes: ("ring", cx, cy, r, width, argb) | ("dot", cx, cy, r, argb) | ("rect", x, y, w, h, width, argb)"""
    screen = user32.GetDC(None)
    mem = gdi32.CreateCompatibleDC(screen)
    bmi = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w, biHeight=-h,
                           biPlanes=1, biBitCount=32)
    bits = ctypes.c_void_p()
    dib = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)  # zeroed
    old = gdi32.SelectObject(mem, dib)
    if shapes:
        bmp, g = ctypes.c_void_p(), ctypes.c_void_p()
        gdiplus.GdipCreateBitmapFromScan0(w, h, w * 4, 0x000E200B, bits, ctypes.byref(bmp))  # 32bppPARGB
        gdiplus.GdipGetImageGraphicsContext(bmp, ctypes.byref(g))
        gdiplus.GdipSetSmoothingMode(g, 4)  # anti-alias
        for shape in shapes:
            obj = ctypes.c_void_p()
            if shape[0] == "ring":
                _, cx, cy, r, width, color = shape
                gdiplus.GdipCreatePen1(color, width, 2, ctypes.byref(obj))  # UnitPixel
                gdiplus.GdipDrawEllipse(g, obj, cx - r, cy - r, 2 * r, 2 * r)
                gdiplus.GdipDeletePen(obj)
            elif shape[0] == "rect":
                _, rx, ry, rw, rh, width, color = shape
                gdiplus.GdipCreatePen1(color, width, 2, ctypes.byref(obj))
                gdiplus.GdipDrawRectangle(g, obj, rx, ry, rw, rh)
                gdiplus.GdipDeletePen(obj)
            else:
                _, cx, cy, r, color = shape
                gdiplus.GdipCreateSolidFill(color, ctypes.byref(obj))
                gdiplus.GdipFillEllipse(g, obj, cx - r, cy - r, 2 * r, 2 * r)
                gdiplus.GdipDeleteBrush(obj)
        gdiplus.GdipDeleteGraphics(g)
        gdiplus.GdipDisposeImage(bmp)
    blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
    user32.UpdateLayeredWindow(hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                               ctypes.byref(wintypes.SIZE(w, h)), mem,
                               ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), 2)  # ULW_ALPHA
    gdi32.SelectObject(mem, old)
    gdi32.DeleteObject(dib)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(None, screen)


class Pointer:
    """A click-through, per-pixel-alpha window: a crisp ring around the cursor
    and a line of solid dots, fading out toward the new card. It tracks the
    mouse live and fades out when the cue ends."""

    def __init__(self, root, scale):
        self.s = scale
        self.cue = None           # dict(rect_fn, color, t0)
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.update_idletasks()
        self.hwnd = user32.GetParent(self.win.winfo_id())
        style = user32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
                                 | WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT)
        self.hide()

    def show(self, rect_fn, color):
        """rect_fn() -> the card's screen rect (x0, y0, x1, y1), or None once it's gone."""
        if POINTER_TIME:
            self.cue = dict(rect_fn=rect_fn, color=color, t0=time.time())

    def hide(self):
        self.cue = None
        present(self.hwnd, 0, 0, 1, 1)

    def step(self, now):
        if not self.cue:
            return
        age = now - self.cue["t0"]
        rect = self.cue["rect_fn"]()
        if age > POINTER_TIME or rect is None:
            self.hide()
            return
        s, color = self.s, self.cue["color"]
        fade = min(1.0, age / 0.15, (POINTER_TIME - age) / 0.4)  # fade in, then out
        pt = cursor_pos()
        x0, y0, x1, y1 = rect
        tx, ty = min(max(pt.x, x0), x1), min(max(pt.y, y0), y1)  # nearest point on the card
        # Only draw the box that holds the ring and the line.
        pad = int(70 * s)
        bx, by = min(pt.x, tx) - pad, min(pt.y, ty) - pad
        bw, bh = abs(pt.x - tx) + 2 * pad, abs(pt.y - ty) + 2 * pad
        mx, my = pt.x - bx, pt.y - by
        # Ring, plus a thin ripple spreading out of it.
        r = (24 + 3 * math.sin(age * 10)) * s
        ripple = (age % 0.8) / 0.8
        shapes = [("ring", mx, my, r, 3.2 * s, argb(color, fade)),
                  ("ring", mx, my, r + ripple * 38 * s, 1.6 * s,
                   argb(blend(color, "#ffffff", 0.4), (1 - ripple) ** 1.5 * 0.8 * fade))]
        # Solid dots from the ring to the card, marching toward it; their alpha drops on the way.
        dx, dy = tx - pt.x, ty - pt.y
        dist = math.hypot(dx, dy)
        start = r + 12 * s
        if dist > start:
            ux, uy = dx / dist, dy / dist
            gap = 18 * s
            d = start + (age * 100 * s) % gap
            while d < dist - 4 * s:
                k = (d - start) / max(1.0, dist - start)        # 0 at the ring, 1 at the card
                op = fade * (1 - k) ** 1.4 * min(1.0, (d - start) / gap)
                shapes.append(("dot", mx + ux * d, my + uy * d, (3.6 - 1.2 * k) * s, argb(color, op)))
                d += gap
        # Another always-on-top app activated since last time sits above us; take the top back.
        user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        present(self.hwnd, bx, by, bw, bh, shapes)


# ---- settings file --------------------------------------------------------------
SETTINGS_PATH = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "AINotifyHook", "settings.json")
SAVED = ("CORNER", "REMIND_EVERY", "DONE_TTL", "SOUND", "POINTER_TIME", "AUTO_EXIT", "WINDOW_GLOW",
         "DEVICE_PANEL")


OLD_SETTINGS_PATH = os.path.join(os.path.dirname(os.path.dirname(SETTINGS_PATH)), "FocusPing", "settings.json")


def load_settings():
    path = SETTINGS_PATH if os.path.exists(SETTINGS_PATH) else OLD_SETTINGS_PATH  # from before the rename
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    for name in SAVED:
        if name in data:
            globals()[name] = data[name]


def save_settings():
    os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump({name: globals()[name] for name in SAVED}, f, indent=2)


# ---- tray icon ------------------------------------------------------------------
class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                ("szTip", ctypes.c_wchar * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                ("szInfo", ctypes.c_wchar * 256), ("uVersion", wintypes.UINT),
                ("szInfoTitle", ctypes.c_wchar * 64), ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


shell32 = ctypes.windll.shell32
for fn, res, args in [
    (shell32.Shell_NotifyIconW, wintypes.BOOL, [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]),
    (user32.DefWindowProcW, ctypes.c_ssize_t, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
    (user32.RegisterClassW, wintypes.ATOM, [ctypes.POINTER(WNDCLASSW)]),
    (user32.CreateWindowExW, wintypes.HWND, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                             ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                             wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, VP]),
    (user32.DestroyWindow, wintypes.BOOL, [wintypes.HWND]),
    (user32.CreatePopupMenu, wintypes.HMENU, []),
    (user32.AppendMenuW, wintypes.BOOL, [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]),
    (user32.TrackPopupMenu, ctypes.c_int, [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, wintypes.HWND, VP]),
    (user32.DestroyMenu, wintypes.BOOL, [wintypes.HMENU]),
    (user32.SetForegroundWindow, wintypes.BOOL, [wintypes.HWND]),
    (user32.PostMessageW, wintypes.BOOL, [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
    (user32.RegisterWindowMessageW, wintypes.UINT, [wintypes.LPCWSTR]),
    (user32.DestroyIcon, wintypes.BOOL, [wintypes.HICON]),
    (gdiplus.GdipCreateHICONFromBitmap, ctypes.c_int, [VP, PVP]),
    (gdiplus.GdipGraphicsClear, ctypes.c_int, [VP, ctypes.c_uint32]),
]:
    fn.restype, fn.argtypes = res, args

WM_TRAY = 0x8001                 # WM_APP + 1
WM_TASKBARCREATED = user32.RegisterWindowMessageW("TaskbarCreated")
MF_GRAYED, MF_CHECKED, MF_POPUP, MF_SEPARATOR, MFT_RADIOCHECK = 0x1, 0x8, 0x10, 0x800, 0x200


def make_icon(color, size):
    """A ring with a dot in the middle, in `color`, as an HICON."""
    bmp, g, hicon = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    gdiplus.GdipCreateBitmapFromScan0(size, size, 0, 0x0026200A, None, ctypes.byref(bmp))  # 32bppARGB
    gdiplus.GdipGetImageGraphicsContext(bmp, ctypes.byref(g))
    gdiplus.GdipSetSmoothingMode(g, 4)
    gdiplus.GdipGraphicsClear(g, 0)
    pen, brush = ctypes.c_void_p(), ctypes.c_void_p()
    w = size / 8
    gdiplus.GdipCreatePen1(argb(color, 1), w, 2, ctypes.byref(pen))
    gdiplus.GdipDrawEllipse(g, pen, w, w, size - 2 * w - 1, size - 2 * w - 1)
    gdiplus.GdipCreateSolidFill(argb(color, 1), ctypes.byref(brush))
    c = size * 0.32
    gdiplus.GdipFillEllipse(g, brush, c, c, size - 2 * c - 1, size - 2 * c - 1)
    gdiplus.GdipDeletePen(pen)
    gdiplus.GdipDeleteBrush(brush)
    gdiplus.GdipDeleteGraphics(g)
    gdiplus.GdipCreateHICONFromBitmap(bmp, ctypes.byref(hicon))
    gdiplus.GdipDisposeImage(bmp)
    return hicon.value


WM_SHOWMENU = 0x8002              # WM_APP + 2: open the menu (posted from the Tk thread)


class Tray:
    """The notification-area icon and its right-click menu (native Win32 menu).

    The icon's window lives on its own thread with its own message loop. The menu's modal loop
    (TrackPopupMenu) then only pumps this thread's messages, never Tk's: running it on the Tk
    thread re-enters Tk/Python mid-call and Python 3.13 aborts ("PyEval_RestoreThread: ... GIL is
    released"). Menu actions run back on the Tk thread through the events queue."""

    def __init__(self, app):
        self.app = app
        self.icons = {}
        self.color, self.tip = MUTED, "AI Notify Hook"
        self.size = user32.GetSystemMetrics(49)  # SM_CXSMICON, DPI-scaled
        self.hwnd = None
        ready = threading.Event()
        threading.Thread(target=self.loop, args=(ready,), daemon=True, name="tray").start()
        ready.wait(5)

    def loop(self, ready):
        self.proc = WNDPROC(self.wndproc)  # keep a reference: ctypes callbacks must outlive the window
        hinst = kernel32.GetModuleHandleW(None)
        user32.RegisterClassW(ctypes.byref(WNDCLASSW(lpfnWndProc=self.proc, hInstance=hinst,
                                                     lpszClassName="AINotifyHookTray")))
        self.hwnd = user32.CreateWindowExW(0, "AINotifyHookTray", "AI Notify Hook", 0, 0, 0, 0, 0,
                                           None, None, hinst, None)
        self.add()
        ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def show_menu(self):
        """Open the menu from any thread (e.g. right-click on a card)."""
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_SHOWMENU, 0, 0)

    def data(self):
        nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1,
                              uFlags=0x1 | 0x2 | 0x4, uCallbackMessage=WM_TRAY,  # MESSAGE | ICON | TIP
                              hIcon=self.icon(self.color))
        nid.szTip = self.tip[:127]
        return nid

    def icon(self, color):
        if color not in self.icons:
            self.icons[color] = make_icon(color, self.size)
        return self.icons[color]

    def add(self):
        shell32.Shell_NotifyIconW(0, ctypes.byref(self.data()))  # NIM_ADD

    def set_state(self, color, tip):
        if (color, tip) != (self.color, self.tip):
            self.color, self.tip = color, tip
            shell32.Shell_NotifyIconW(1, ctypes.byref(self.data()))  # NIM_MODIFY

    def remove(self):
        if not self.hwnd:
            return
        shell32.Shell_NotifyIconW(2, ctypes.byref(self.data()))  # NIM_DELETE
        for h in self.icons.values():
            user32.DestroyIcon(h)
        user32.PostMessageW(self.hwnd, 0x0010, 0, 0)  # WM_CLOSE: destroyed on its own thread
        self.hwnd = None

    def wndproc(self, hwnd, msg, wparam, lparam):
        if (msg == WM_TRAY and (lparam & 0xFFFF) in (0x202, 0x205)) or msg == WM_SHOWMENU:  # button up
            self.menu()  # on the tray thread
            return 0
        if msg == 0x0002:  # WM_DESTROY: end this thread's message loop
            user32.PostQuitMessage(0)
            return 0
        if msg == WM_TASKBARCREATED:  # Explorer restarted: put the icon back
            self.add()
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def menu(self):
        """Show the settings menu at the cursor and run the chosen command."""
        app, actions = self.app, {}

        def item(menu, label, action=None, checked=False, radio=False, grayed=False):
            cmd = len(actions) + 1
            actions[cmd] = action
            flags = (MF_CHECKED if checked else 0) | (MFT_RADIOCHECK if radio else 0) | (MF_GRAYED if grayed else 0)
            user32.AppendMenuW(menu, flags, cmd, label)

        def choice(menu, label, name, options):
            sub = user32.CreatePopupMenu()
            for text, value in options:
                item(sub, text, lambda v=value: app.set_setting(name, v), globals()[name] == value, radio=True)
            user32.AppendMenuW(menu, MF_POPUP, sub, label)

        root = user32.CreatePopupMenu()
        item(root, self.tip, grayed=True)
        user32.AppendMenuW(root, MF_SEPARATOR, 0, None)
        choice(root, "Position", "CORNER", [("Top left", "top-left"), ("Top right", "top-right"),
                                            ("Bottom left", "bottom-left"), ("Bottom right", "bottom-right")])
        choice(root, "Remind every", "REMIND_EVERY", [("Off", 0), ("1 min", 60), ("2 min", 120), ("5 min", 300)])
        choice(root, "Hide Done cards after", "DONE_TTL",
               [("Never", 0), ("30 s", 30), ("1 min", 60), ("5 min", 300)])
        item(root, "Sound", lambda: app.set_setting("SOUND", not SOUND), SOUND)
        item(root, "Glow the session's window", lambda: app.set_setting("WINDOW_GLOW", not WINDOW_GLOW),
             WINDOW_GLOW)
        item(root, "Point to new cards", lambda: app.set_setting("POINTER_TIME", 0 if POINTER_TIME else 2.0),
             bool(POINTER_TIME))
        item(root, "Quit when no agent is running", lambda: app.set_setting("AUTO_EXIT", not AUTO_EXIT), AUTO_EXIT)
        user32.AppendMenuW(root, MF_SEPARATOR, 0, None)
        item(root, "Mirror to ESP32 panel (Bluetooth)", lambda: app.set_setting("DEVICE_PANEL", not DEVICE_PANEL),
             DEVICE_PANEL)
        if app.panel:
            item(root, f"    Panel: {app.panel.status}", grayed=True)
        user32.AppendMenuW(root, MF_SEPARATOR, 0, None)
        item(root, "Test ping\tCtrl+Alt+P", app.demo)
        item(root, "Clear all", app.clear_all, grayed=not app.cards)
        user32.AppendMenuW(root, MF_SEPARATOR, 0, None)
        item(root, "Quit AI Notify Hook", app.quit)

        pt = cursor_pos()
        user32.SetForegroundWindow(self.hwnd)  # so the menu closes when you click elsewhere
        cmd = user32.TrackPopupMenu(root, 0x0100 | 0x0020, pt.x, pt.y, 0, self.hwnd, None)  # RETURNCMD|BOTTOMALIGN
        user32.PostMessageW(self.hwnd, 0, 0, 0)  # WM_NULL, per the TrackPopupMenu docs
        user32.DestroyMenu(root)  # destroys the submenus too
        if actions.get(cmd):
            events.put({"_call": actions[cmd]})  # run it on the Tk thread


class Glow:
    """A glowing frame around a session's window: a bright line on the window edge with a
    halo fading out of it. Drawn as four click-through strips (top, bottom, left, right),
    so only the border is redrawn each frame, never the whole window area."""

    wndclass = None

    def __init__(self, scale):
        self.s = scale
        hinst = kernel32.GetModuleHandleW(None)
        if not Glow.wndclass:
            proc = WNDPROC(ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p).value)  # no Python callback
            Glow.wndclass = (proc, WNDCLASSW(lpfnWndProc=proc, hInstance=hinst, lpszClassName="AINotifyHookGlow"))
            user32.RegisterClassW(ctypes.byref(Glow.wndclass[1]))
        self.hwnds = []
        for _ in range(4):
            hwnd = user32.CreateWindowExW(WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
                                          | WS_EX_TOPMOST, "AINotifyHookGlow", None, 0x80000000,  # WS_POPUP
                                          0, 0, 1, 1, None, None, hinst, None)
            present(hwnd, 0, 0, 1, 1)
            user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
            self.hwnds.append(hwnd)
        self.last = None

    def draw(self, rect, color, level):
        """rect: the window's screen rect, or None to hide. level: 0..1 brightness."""
        key = (rect, color, round(level, 2)) if rect and level > 0 else None
        if key == self.last:
            return
        self.last = key
        if not key:
            for hwnd in self.hwnds:
                present(hwnd, 0, 0, 1, 1)
            return
        l, t, r, b = rect
        s = self.s
        i = int(GLOW_IN * s)
        # (inset from the window edge, pen width, alpha): a solid line on the edge,
        # then a glow fading in toward the middle of the window.
        rects = [(2 * s, 4 * s, level)]
        d = 5 * s
        while d < i:
            rects.append((d, 2 * s, level * 0.7 * (1 - d / i) ** 1.5))
            d += 2 * s
        side = max(1, b - t - 2 * i)
        strips = [(l, t, r - l, i), (l, b - i, r - l, i), (l, t + i, i, side), (r - i, t + i, i, side)]
        for hwnd, (sx, sy, sw, sh) in zip(self.hwnds, strips):
            shapes = [("rect", l + d - sx, t + d - sy, r - l - 2 * d, b - t - 2 * d, width, argb(color, a))
                      for d, width, a in rects]
            # Another always-on-top app may have come up since; take the top back.
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            present(hwnd, sx, sy, sw, sh, shapes)

    def destroy(self):
        for hwnd in self.hwnds:
            user32.DestroyWindow(hwnd)
        self.hwnds = []


class Overlay:
    def __init__(self):
        self.cards = {}           # session_id -> dict(kind, project, body, ts, reminded)
        self.windows = {}         # session_id -> HWND it was last prompted from
        self.guesses = {}         # session_id -> (time, HWND or None) found by project name
        self.titles = {}          # session_id -> session name (from its transcript)
        self.glows = {}           # session_id -> Glow around its window
        self.views = {}           # session_id -> widgets + animation state
        self.sessions = {}        # session_id -> dict(project, agent, transcript, last, working), for the panel
        self.usage = {}           # session_id -> device_panel.Usage (token totals from its transcript)
        self.panel = None         # device_panel.DevicePanel while DEVICE_PANEL is on
        self.monitor = None
        prev_focus = user32.GetForegroundWindow()
        self.root = tk.Tk()
        self.root.withdraw()
        self.scale = self.root.winfo_fpixels("1i") / 96.0
        self.width = self.px(CARD_WIDTH)
        self.slide_dir = -1 if CORNER.endswith("left") else 1  # cards enter from the near edge
        self.root.overrideredirect(True)
        self.root.configure(bg=KEY)
        self.root.attributes("-topmost", True)
        self.root.attributes("-transparentcolor", KEY)
        self.stack = tk.Frame(self.root, bg=KEY)
        self.stack.pack(fill="both", expand=True)
        self.root.deiconify()
        self.root.update_idletasks()
        self.hwnd = user32.GetParent(self.root.winfo_id())
        style = user32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE,
                                 style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
        self.pos = (0, 0)
        self.demo_step = 0
        self.hotkey_down = False
        self.pointer = Pointer(self.root, self.scale)
        self.tray = Tray(self)
        if prev_focus and user32.GetForegroundWindow() != prev_focus:
            focus_window(prev_focus)  # creating Tk windows grabs focus; hand it straight back
        self.sync()
        self.root.after(100, self.poll_events)
        self.root.after(200, self.follow_mouse)
        self.root.after(ANIM_MS, self.animate)
        self.root.after(30_000, self.tick)
        self.no_claude = 0
        self.root.after(10_000, self.check_sessions)
        self.set_panel(DEVICE_PANEL)
        self.root.after(3000, self.panel_tick)

    def check_sessions(self):
        """With AUTO_EXIT, quit after two checks in a row (~20 s) find no agent process."""
        self.no_claude = 0 if not AUTO_EXIT or agent_running() else self.no_claude + 1
        if self.no_claude >= 2:
            self.quit()
            return
        self.root.after(10_000, self.check_sessions)

    def quit(self):
        self.set_panel(False)
        self.tray.remove()
        self.root.destroy()

    def set_setting(self, name, value):
        globals()[name] = value
        save_settings()
        if name == "CORNER":
            self.slide_dir = -1 if CORNER.endswith("left") else 1
            self.sync()
        if name == "DEVICE_PANEL":
            self.set_panel(value)

    def px(self, v):
        return int(v * self.scale)

    # -- events
    def poll_events(self):
        new, seen = [], False
        while not events.empty():
            ev = events.get()
            if "_call" in ev:  # a tray menu action
                ev["_call"]()
                seen = True
                continue
            if "_panel" in ev:  # a tap / swipe on the ESP32 panel
                sid = ev.get("id")
                if ev["_panel"] == "open" and sid:
                    self.open_session(sid)
                elif ev["_panel"] == "dismiss" and sid:  # swiped away: clear its card, hide it
                    self.remove(sid)
                    if sid in self.sessions:
                        self.sessions[sid]["hidden"] = True
                seen = True
                continue
            if live_only(ev):  # a tool call and the like: only the factory board shows it
                if self.panel:
                    import device_panel
                    self.panel.send_event(device_panel.event_line(ev))
                continue
            seen = True
            if self.handle(ev):
                new.append(ev.get("session_id") or "unknown")
        if new:
            self.sync()
            for sid in new:
                self.point_to(sid)
        if seen:
            self.panel_push()
        self.root.after(100, self.poll_events)

    # -- ESP32 panel (device_panel.py)
    def set_panel(self, on):
        if on and not self.panel:
            import device_panel
            self.panel = device_panel.DevicePanel(
                lambda cmd: events.put({"_panel": cmd.get("t"), "id": cmd.get("id")}))
            self.panel_push()
        elif not on and self.panel:
            self.panel.stop()
            self.panel = None

    def panel_push(self):
        if not self.panel:
            return
        import device_panel
        for sid, s in self.sessions.items():
            path = s.get("transcript")
            if path:
                u = self.usage.get(sid)
                if not u or u.path != path:
                    u = self.usage[sid] = device_panel.Usage(path)
                u.refresh()
        live = {sid: c for sid, c in self.cards.items()
                if not (self.views.get(sid) or {}).get("leave")}  # cards sliding out are gone
        self.panel.send(device_panel.build_snapshot(self.sessions, live, self.titles, self.usage, LIMITS))

    def panel_tick(self):
        """Refresh usage and ages on the panel every few seconds."""
        self.panel_push()
        self.root.after(3000, self.panel_tick)

    def demo(self):
        """Debug: queue a fake hook event, cycling through the card kinds."""
        ev = DEMO_EVENTS[self.demo_step % len(DEMO_EVENTS)]
        self.demo_step += 1
        events.put(dict(ev, cwd="AI Notify Hook test"))

    def point_to(self, sid):
        """Ring the mouse and draw a dotted line from it to this session's card."""
        if sid in self.views:
            self.pointer.show(lambda: self.card_rect(sid), self.views[sid]["color"])

    def card_rect(self, sid):
        v = self.views.get(sid)
        if not v or v["leave"]:
            return None
        x, y = self.pos
        top = y + v["slot"].winfo_y()
        return x, top, x + self.width, top + v["slot"].winfo_height()

    def open_session(self, sid):
        """Bring the session's window to the front, then dismiss its card."""
        hwnd = self.session_window(sid)
        if hwnd:
            focus_window(hwnd)
            self.linger_glow(sid, hwnd)
        self.remove(sid)

    def session_window(self, sid):
        """The window this session was last prompted from; before that, the first window whose
        title has the project name (looked up at most every 2 s, as it walks all windows)."""
        hwnd = self.windows.get(sid)
        if hwnd and user32.IsWindow(hwnd):
            return hwnd
        if sid not in self.cards:
            return None
        when, hwnd = self.guesses.get(sid, (0, None))
        if time.time() - when > 2 or not (hwnd and user32.IsWindow(hwnd)):
            hwnd = find_window(self.cards[sid]["project"])
            self.guesses[sid] = (time.time(), hwnd)
        return hwnd

    def handle(self, ev):
        sid = ev.get("session_id") or "unknown"
        name = ev.get("hook_event_name")
        self.track_session(sid, name, ev)
        if self.panel:
            import device_panel
            self.panel.send_event(device_panel.event_line(ev))
        # You just typed into this session, so the foreground window is its window.
        if name in ("UserPromptSubmit", "SessionStart") and ev.get("_hwnd") and not own_window(ev["_hwnd"]):
            self.windows[sid] = ev["_hwnd"]
        elif name == "SessionEnd":
            self.windows.pop(sid, None)
        title = session_title(ev.get("transcript_path"))
        if title:
            self.titles[sid] = title
        result = to_card(ev)
        if result is None:
            return False
        if result == "clear":
            self.remove(sid)
            return False
        kind, body = result
        old = self.cards.get(sid)
        # The idle "waiting for input" ping after a finished turn adds nothing.
        if kind == "waiting" and old and old["kind"] == "done":
            return False
        cwd = ev.get("cwd") or ""
        self.cards.pop(sid, None)  # re-insert so the newest card is last
        self.cards[sid] = dict(kind=kind, body=shorten(body), ts=time.time(), reminded=time.time(),
                               project=os.path.basename(cwd.rstrip("\\/")) or "session",
                               short=sid[:4], title=self.titles.get(sid, ""), agent=ev.get("_agent", "claude"))
        self.beep(kind)
        return True

    def track_session(self, sid, name, ev):
        """Remember every session (not only those with a card) for the panel's usage view."""
        if name == "SessionEnd":
            self.sessions.pop(sid, None)
            self.usage.pop(sid, None)
            return
        if not name or sid == "unknown":
            return
        s = self.sessions.setdefault(sid, {})
        cwd = ev.get("cwd") or ""
        if cwd:
            s["project"] = os.path.basename(cwd.rstrip("\\/")) or "session"
        if ev.get("transcript_path"):
            s["transcript"] = ev["transcript_path"]
        s["agent"] = ev.get("_agent", "claude")
        s["last"] = time.time()
        s.pop("hidden", None)  # new activity brings a swiped-away session back
        if name in ("UserPromptSubmit", "Working"):
            s["working"] = True
        elif name in ("Stop", "Notification", "PermissionRequest") or (
                name == "PreToolUse" and ev.get("tool_name") in ("AskUserQuestion", "ExitPlanMode")):
            s["working"] = False

    def beep(self, kind):
        if SOUND:
            threading.Thread(target=winsound.MessageBeep, args=(KINDS[kind][2],), daemon=True).start()

    def remove(self, sid):
        """Slide a card out; it is dropped when the animation ends."""
        view = self.views.get(sid)
        if view and not view["leave"]:
            view["leave"] = time.time()
        elif not view:
            self.cards.pop(sid, None)

    def clear_all(self):
        for sid in list(self.cards):
            self.remove(sid)

    def tick(self):
        now = time.time()
        if DONE_TTL:
            for sid, c in list(self.cards.items()):
                if c["kind"] == "done" and now - c["ts"] > DONE_TTL:
                    self.remove(sid)
        if REMIND_EVERY:
            for sid, c in self.cards.items():
                if c["kind"] in NEEDS_YOU and now - c["reminded"] >= REMIND_EVERY:
                    c["reminded"] = now
                    self.beep(c["kind"])
                    if sid in self.views:
                        self.views[sid]["shake"] = now
                        self.point_to(sid)
        for sid, v in self.views.items():
            v["ago"].configure(text=ago(self.cards[sid]["ts"]))
        self.root.after(30_000, self.tick)

    # -- widgets
    def sync(self):
        """Make the views match self.cards: drop old, build new, restack, resize."""
        for sid in [s for s in self.views if s not in self.cards]:
            self.views.pop(sid)["slot"].destroy()
        for sid, c in self.cards.items():
            v = self.views.get(sid)
            if v is None or v["ts"] != c["ts"]:
                if v:
                    v["slot"].destroy()
                self.views[sid] = self.build(sid, c)
        order = list(self.cards)  # oldest first
        if CORNER.startswith("top"):
            order.reverse()  # newest card sits nearest the screen edge
        for sid in order:
            self.views[sid]["slot"].pack_forget()
        for sid in order:
            self.views[sid]["slot"].pack(pady=(0, self.px(8)))
        self.update_tray()
        self.place()

    def update_tray(self):
        """Tray icon takes the colour of the most urgent card; the tooltip counts them."""
        kinds = {c["kind"] for c in self.cards.values()}
        top = next((k for k in ("permission", "decision", "waiting", "done") if k in kinds), None)
        needs = sum(c["kind"] in NEEDS_YOU for c in self.cards.values())
        n = len(self.cards)
        tip = "AI Notify Hook: no cards" if not n else \
            f"AI Notify Hook: {n} card{'s' * (n != 1)}" + (f", {needs} need{'s' * (needs == 1)} you" if needs else "")
        self.tray.set_state(KINDS[top][0] if top else MUTED, tip)

    def build(self, sid, c):
        color, title, _ = KINDS[c["kind"]]
        w = self.width
        slot = tk.Frame(self.stack, bg=KEY, width=w)
        card = tk.Frame(slot, bg=BG, highlightthickness=self.px(2), highlightbackground=BORDER,
                        cursor="hand2")
        stripe = tk.Frame(card, bg=color, width=self.px(5))
        stripe.pack(side="left", fill="y")
        inner = tk.Frame(card, bg=BG, padx=self.px(10), pady=self.px(8))
        inner.pack(side="left", fill="both", expand=True)
        head = tk.Frame(inner, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text=title, bg=BG, fg=color, font=("Segoe UI", 10, "bold")).pack(side="left")
        where = c["project"] if c["title"] else f"{c['project']} · {c['short']}"
        if c["agent"] != "claude":
            where += f" · {AGENTS[c['agent']]}"
        tk.Label(head, text=f"  {where}", bg=BG, fg=FG, font=("Segoe UI", 10)).pack(side="left")
        close = tk.Label(head, text="✕", bg=BG, fg=MUTED, font=("Segoe UI", 9), padx=self.px(4))
        close.pack(side="right")
        ago_lbl = tk.Label(head, text=ago(c["ts"]), bg=BG, fg=MUTED, font=("Segoe UI", 9))
        ago_lbl.pack(side="right")
        if c["title"]:
            tk.Label(inner, text=shorten(c["title"], 60), bg=BG, fg=FG, font=("Segoe UI", 10, "bold"),
                     justify="left", anchor="w").pack(fill="x", pady=(self.px(2), 0))
        tk.Label(inner, text=c["body"], bg=BG, fg=MUTED, font=("Segoe UI", 9), justify="left",
                 anchor="w", wraplength=w - self.px(40)).pack(fill="x", pady=(self.px(2), 0))
        tinted = [inner, head, *head.winfo_children(), *inner.winfo_children()]
        for widget in (card, *tinted):
            widget.bind("<Button-1>", lambda e, s=sid: self.open_session(s))
            widget.bind("<Button-3>", lambda e: self.tray.show_menu())
        close.bind("<Button-1>", lambda e, s=sid: self.remove(s))  # dismiss without switching
        close.bind("<Enter>", lambda e: close.configure(fg=FG))
        close.bind("<Leave>", lambda e: close.configure(fg=MUTED))
        card.update_idletasks()
        slot.configure(height=card.winfo_reqheight())
        card.place(x=w * self.slide_dir, y=0, width=w)  # off-screen; animate() slides it in
        return dict(slot=slot, card=card, stripe=stripe, tinted=tinted, ago=ago_lbl, color=color,
                    ts=c["ts"], born=time.time(), leave=0.0, shake=0.0, x=None, look=None)

    def place(self):
        _, (left, top, right, bottom) = monitor_under_mouse()
        if not self.views:
            self.root.attributes("-alpha", 0.0)
            self.root.geometry("1x1")
            self.root.update_idletasks()
            move_window(self.hwnd, left, top, 1, 1)
            return
        self.root.attributes("-alpha", 0.97)
        self.root.update_idletasks()
        w = self.width
        h = self.stack.winfo_reqheight()
        m = self.px(MARGIN)
        x = left + m if CORNER.endswith("left") else right - w - m
        y = top + m if CORNER.startswith("top") else bottom - h - m
        self.pos = (x, y)
        self.root.geometry(f"{w}x{h}")
        self.root.update_idletasks()
        move_window(self.hwnd, x, y, w, h)

    # -- animation
    def animate(self):
        now = time.time()
        self.pointer.step(now)
        if DEBUG_HOTKEY:
            down = all(user32.GetAsyncKeyState(vk) & 0x8000 for vk in DEBUG_HOTKEY)
            if down and not self.hotkey_down:
                self.demo()
            self.hotkey_down = down
        gone = []
        for sid, v in self.views.items():
            kind = self.cards[sid]["kind"]
            # Slide in, or out when leaving.
            if v["leave"]:
                p = min(1.0, (now - v["leave"]) / SLIDE_OUT)
                off = ease_out(p) * self.width
                if p >= 1:
                    gone.append(sid)
            else:
                off = (1 - ease_out(min(1.0, (now - v["born"]) / SLIDE_IN))) * self.width
            # Shake on reminders: a decaying wobble.
            s = now - v["shake"]
            if s < SHAKE_TIME:
                off += math.sin(s * 55) * self.px(10) * (1 - s / SHAKE_TIME)
            x = int(off * self.slide_dir)
            if x != v["x"]:
                v["x"] = x
                v["card"].place_configure(x=x)
            # Pulse: "needs you" cards glow until handled; "done" cards pulse a few times.
            age = now - v["born"]
            if kind in NEEDS_YOU or age < DONE_PULSES * PULSE_PERIOD:
                t = (1 - math.cos(2 * math.pi * age / PULSE_PERIOD)) / 2
            else:
                t = 0.0
            look = round(t, 2)
            if look != v["look"]:
                v["look"] = look
                v["card"].configure(highlightbackground=blend(BORDER, v["color"], t))
                v["stripe"].configure(bg=blend(blend(v["color"], BG, 0.5), v["color"], t))
                tint = blend(BG, v["color"], 0.14 * t)
                for widget in v["tinted"]:
                    widget.configure(bg=tint)
            v["pulse"], v["active"] = t, kind in NEEDS_YOU or age < DONE_PULSES * PULSE_PERIOD
        self.step_glows(now)
        if gone:
            for sid in gone:
                self.cards.pop(sid, None)
                self.guesses.pop(sid, None)
            self.sync()
        # Full frame rate only while something is on screen; idle just polls the hotkey.
        self.root.after(ANIM_MS if self.views or self.glows or self.pointer.cue else 100, self.animate)

    def linger_glow(self, sid, hwnd):
        """Light the session's window at full brightness for GLOW_LINGER seconds, then fade out."""
        if WINDOW_GLOW and hwnd and sid in self.views:
            g = self.glows.setdefault(sid, dict(glow=Glow(self.scale), lit=False))
            g.update(hwnd=hwnd, color=self.views[sid]["color"], linger=time.time())

    def step_glows(self, now):
        """Inner glow on the windows of sessions that need you. It pulses while you're in another
        window; once you click the card or switch to the window it stays lit for GLOW_LINGER
        seconds and fades. Hovering a card lights its window at full brightness."""
        fg, pt = user32.GetForegroundWindow(), cursor_pos()
        for sid in set(self.glows) | set(self.views):
            v, g = self.views.get(sid), self.glows.get(sid)
            live = WINDOW_GLOW and v and not v["leave"]
            hwnd = self.session_window(sid) if live else g and g["hwnd"]
            level, pulsing = 0.0, False
            if g and g["linger"]:
                age = now - g["linger"]
                level = 1.0 if age < GLOW_LINGER else max(0.0, 1 - (age - GLOW_LINGER) / 0.4)
                if not level:
                    g.update(linger=None, lit=False)
            elif live and hwnd:
                rect = self.card_rect(sid)
                if rect and rect[0] <= pt.x < rect[2] and rect[1] <= pt.y < rect[3]:
                    level = 1.0
                elif v["active"] and fg != hwnd:
                    level, pulsing = 0.35 + 0.65 * v["pulse"], True
                elif g and g["lit"] and fg == hwnd:  # you just switched to the glowing window
                    self.linger_glow(sid, hwnd)
                    level = 1.0
            if not WINDOW_GLOW or not (hwnd and user32.IsWindow(hwnd)) or (not level and not live):
                if g:
                    self.glows.pop(sid)["glow"].destroy()
                continue
            if level and not g:
                g = self.glows[sid] = dict(glow=Glow(self.scale), lit=False, linger=None)
            if g:
                g.update(hwnd=hwnd, color=v["color"] if v else g["color"], lit=g["lit"] or pulsing)
                shown = level and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd)
                g["glow"].draw(window_rect(hwnd) if shown else None, g["color"], level)

    def follow_mouse(self):
        hmon, _ = monitor_under_mouse()
        if hmon != self.monitor:
            self.monitor = hmon
            self.place()
        self.root.after(200, self.follow_mouse)


def ago(ts):
    s = int(time.time() - ts)
    if s < 60:
        return "now"
    if s < 3600:
        return f"{s // 60}m ago"
    return f"{s // 3600}h ago"


def main():
    if "--install" in sys.argv or "--uninstall" in sys.argv:  # run by the installer
        import install_hooks
        install_hooks.update("--uninstall" in sys.argv)
        return
    try:
        server = HTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        return  # already running
    threading.Thread(target=server.serve_forever, daemon=True).start()
    load_settings()
    app = Overlay()
    try:
        app.root.mainloop()
    finally:
        app.tray.remove()  # no ghost icon, however we exit
    server.shutdown()


if __name__ == "__main__":
    main()
