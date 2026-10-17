"""FocusPing - an always-on-top overlay that tells you when a Claude Code
session is done, needs a decision, or is waiting on a permission.

Claude Code hooks POST their JSON to http://127.0.0.1:47821/event
(see install_hooks.py). The overlay shows one card per session on whichever
monitor the mouse is on, and follows the mouse across monitors.

Click a card to dismiss it. Right-click any card for Clear all / Quit.
Run with `pythonw focusping.py` (no console window).
"""

import ctypes
import json
import os
import queue
import threading
import time
import tkinter as tk
import winsound
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---- settings -------------------------------------------------------------
PORT = 47821
CORNER = "bottom-right"     # top-left | top-right | bottom-left | bottom-right
MARGIN = 16                 # px from the screen edge (at 96 DPI)
CARD_WIDTH = 380            # px (at 96 DPI)
BODY_CHARS = 160            # how much of the message to show
REMIND_EVERY = 120          # seconds; re-beep while a "needs you" card is open (0 = off)
DONE_TTL = 0                # seconds before a "done" card auto-hides (0 = keep until clicked)
SOUND = True

KINDS = {
    #  kind        stripe     title             beep
    "done":       ("#3fb950", "Done",           0x40),  # MB_ICONASTERISK
    "decision":   ("#d29922", "Needs decision", 0x30),  # MB_ICONEXCLAMATION
    "permission": ("#f85149", "Needs permission", 0x30),
    "waiting":    ("#58a6ff", "Waiting for you", 0x40),
}
NEEDS_YOU = {"decision", "permission", "waiting"}

BG = "#1c2128"
FG = "#e6edf3"
MUTED = "#8b949e"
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
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008


def monitor_under_mouse():
    """Return (handle, work-area rect) of the monitor the cursor is on."""
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    hmon = user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(hmon, ctypes.byref(info))
    r = info.rcWork
    return hmon, (r.left, r.top, r.right, r.bottom)


# ---- event -> card ----------------------------------------------------------
def shorten(text, n=BODY_CHARS):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def last_assistant_text(transcript_path):
    """Last assistant text block from a session transcript (JSONL)."""
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return ""
    for line in reversed(lines):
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


def to_card(ev):
    """Map a hook payload to (kind, body), "clear", or None (ignore)."""
    name = ev.get("hook_event_name", "")
    if name in ("UserPromptSubmit", "SessionEnd"):
        return "clear"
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


# ---- HTTP listener ------------------------------------------------------------
events = queue.Queue()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            events.put(json.loads(raw.decode("utf-8", "replace") or "{}"))
            self.send_response(204)
        except ValueError:
            self.send_response(400)
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"focusping ok")

    def log_message(self, *args):
        pass


# ---- overlay ------------------------------------------------------------------
class Overlay:
    def __init__(self):
        self.cards = {}           # session_id -> dict(kind, project, body, ts, reminded)
        self.monitor = None
        self.root = tk.Tk()
        self.root.withdraw()
        self.scale = self.root.winfo_fpixels("1i") / 96.0
        self.root.overrideredirect(True)
        self.root.configure(bg=KEY)
        self.root.attributes("-topmost", True)
        self.root.attributes("-transparentcolor", KEY)
        self.stack = tk.Frame(self.root, bg=KEY)
        self.stack.pack(fill="both", expand=True)
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="Clear all", command=self.clear_all)
        self.menu.add_separator()
        self.menu.add_command(label="Quit FocusPing", command=self.root.destroy)
        self.root.deiconify()
        self.root.update_idletasks()
        hwnd = user32.GetParent(self.root.winfo_id())
        style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE,
                                 style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
        self.render()
        self.root.after(100, self.poll_events)
        self.root.after(200, self.follow_mouse)
        self.root.after(30_000, self.tick)

    def px(self, v):
        return int(v * self.scale)

    # -- events
    def poll_events(self):
        changed = False
        while not events.empty():
            changed |= self.handle(events.get())
        if changed:
            self.render()
        self.root.after(100, self.poll_events)

    def handle(self, ev):
        sid = ev.get("session_id") or "unknown"
        result = to_card(ev)
        if result is None:
            return False
        if result == "clear":
            return self.cards.pop(sid, None) is not None
        kind, body = result
        old = self.cards.get(sid)
        # The idle "waiting for input" ping after a finished turn adds nothing.
        if kind == "waiting" and old and old["kind"] == "done":
            return False
        cwd = ev.get("cwd") or ""
        self.cards.pop(sid, None)  # re-insert so the newest card is last
        self.cards[sid] = dict(kind=kind, body=shorten(body), ts=time.time(), reminded=time.time(),
                               project=os.path.basename(cwd.rstrip("\\/")) or "session",
                               short=sid[:4])
        self.beep(kind)
        return True

    def beep(self, kind):
        if SOUND:
            threading.Thread(target=winsound.MessageBeep, args=(KINDS[kind][2],), daemon=True).start()

    def dismiss(self, sid):
        self.cards.pop(sid, None)
        self.render()

    def clear_all(self):
        self.cards.clear()
        self.render()

    def tick(self):
        now = time.time()
        if DONE_TTL:
            for sid in [s for s, c in self.cards.items()
                        if c["kind"] == "done" and now - c["ts"] > DONE_TTL]:
                del self.cards[sid]
        if REMIND_EVERY:
            for c in self.cards.values():
                if c["kind"] in NEEDS_YOU and now - c["reminded"] >= REMIND_EVERY:
                    c["reminded"] = now
                    self.beep(c["kind"])
        self.render()
        self.root.after(30_000, self.tick)

    # -- drawing
    def render(self):
        for w in self.stack.winfo_children():
            w.destroy()
        order = list(self.cards.items())  # oldest first
        if CORNER.startswith("top"):
            order.reverse()  # newest card sits nearest the screen edge
        for sid, c in order:
            self.draw_card(sid, c)
        self.place()

    def draw_card(self, sid, c):
        stripe, title, _ = KINDS[c["kind"]]
        card = tk.Frame(self.stack, bg=BG, highlightthickness=1, highlightbackground="#30363d",
                        width=self.px(CARD_WIDTH), cursor="hand2")
        card.pack(fill="x", pady=(0, self.px(8)))
        tk.Frame(card, bg=stripe, width=self.px(5)).pack(side="left", fill="y")
        inner = tk.Frame(card, bg=BG, padx=self.px(10), pady=self.px(8))
        inner.pack(side="left", fill="both", expand=True)
        head = tk.Frame(inner, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text=title, bg=BG, fg=stripe, font=("Segoe UI", 10, "bold")).pack(side="left")
        tk.Label(head, text=f"  {c['project']} · {c['short']}", bg=BG, fg=FG,
                 font=("Segoe UI", 10)).pack(side="left")
        tk.Label(head, text=ago(c["ts"]), bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="right")
        tk.Label(inner, text=c["body"], bg=BG, fg=MUTED, font=("Segoe UI", 9), justify="left",
                 anchor="w", wraplength=self.px(CARD_WIDTH - 40)).pack(fill="x", pady=(self.px(2), 0))
        for w in (card, inner, head, *head.winfo_children(), *inner.winfo_children()):
            w.bind("<Button-1>", lambda e, s=sid: self.dismiss(s))
            w.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))

    def place(self):
        _, (left, top, right, bottom) = monitor_under_mouse()
        if not self.cards:
            self.root.attributes("-alpha", 0.0)
            self.root.geometry(f"1x1+{left}+{top}")
            return
        self.root.attributes("-alpha", 0.97)
        self.root.update_idletasks()
        w = self.px(CARD_WIDTH)
        h = self.stack.winfo_reqheight()
        m = self.px(MARGIN)
        x = left + m if CORNER.endswith("left") else right - w - m
        y = top + m if CORNER.startswith("top") else bottom - h - m
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.attributes("-topmost", True)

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
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        return  # already running
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Overlay().root.mainloop()
    server.shutdown()


if __name__ == "__main__":
    main()
