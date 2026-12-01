"""Mirror AI Notify Hook's session cards and per-session usage to an ESP32-S3 "AI Notify Panel"
over Bluetooth LE (board firmware: ESP32-S3-3.5Inch/ai-notify-panel).

The PC is the BLE central: it finds the board by its service UUID, connects, and writes the whole
state as one JSON line (split into MTU-sized writes) whenever it changes and every few seconds.
The board notifies taps back: {"t":"open","id":..} / {"t":"dismiss","id":..}.
A board named FACTORY_NAME also gets one {"t":"ev",..} line per hook event (see event_line), sent in
order ahead of the next state line; other boards keep only the newest state line and never get them.

Usage per session comes from the session transcript (JSONL): every assistant reply carries
`message.usage`. The tracker reads only the bytes appended since the last look.

Needs `bleak` (pip install bleak). Without it the feature reports "bleak missing" and does nothing.
"""

import asyncio
import collections
import json
import os
import threading
import time
import unicodedata

SERVICE_UUID = "8f1e0001-6a2b-4c7e-9d3a-1b5c2e7f9a01"
RX_UUID = "8f1e0002-6a2b-4c7e-9d3a-1b5c2e7f9a01"   # we write state here
TX_UUID = "8f1e0003-6a2b-4c7e-9d3a-1b5c2e7f9a01"   # board notifies taps here
FACTORY_NAME = "AI Notify Factory"
MAX_SESSIONS = 12
STALE_AFTER = 6 * 3600  # s: drop a session from the panel after this long without any event
BODY_CHARS = 140

# bleak is imported only on the BLE worker thread, never on the Tk (GUI) thread: its WinRT
# layer binds Bluetooth callbacks to the thread that loads it, and a callback arriving while the
# GUI runs a native modal loop (e.g. the tray menu's TrackPopupMenu) aborts Python with
# "PyEval_RestoreThread: ... GIL is released". So here we only check that it is installed.
import importlib.util
HAVE_BLEAK = importlib.util.find_spec("bleak") is not None


def ascii_text(text, n=None):
    """The panel's fonts are ASCII only: drop accents, replace the rest."""
    text = unicodedata.normalize("NFKD", " ".join((text or "").split()))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("…", "..").encode("ascii", "replace").decode()
    return text if n is None or len(text) <= n else text[: n - 2] + ".."


# ---- usage from transcripts ------------------------------------------------------
class Usage:
    """Running totals for one transcript, updated incrementally."""

    def __init__(self, path):
        self.path = path
        self.pos = 0
        self.partial = b""
        self.last_id = None
        self.out = 0          # output tokens, all replies
        self.turns = 0        # prompts you typed
        self.ctx = 0          # context size at the last reply (input + cache read + cache write)
        self.model = ""

    def refresh(self):
        try:
            size = os.path.getsize(self.path)
            if size < self.pos:  # rewritten: start over
                self.__init__(self.path)
            if size == self.pos:
                return
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = self.partial + f.read()
                self.pos = f.tell()
        except (OSError, TypeError):
            return
        lines = data.split(b"\n")
        self.partial = lines.pop()  # incomplete last line: keep for next time
        for line in lines:
            if b'"usage"' not in line and b'"type":"user"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            msg = entry.get("message") or {}
            if entry.get("type") == "user" and not entry.get("isMeta"):
                content = msg.get("content")
                if isinstance(content, str) or (isinstance(content, list) and any(
                        isinstance(b, dict) and b.get("type") == "text" for b in content)):
                    self.turns += 1
            elif entry.get("type") == "assistant":
                usage = msg.get("usage")
                if not usage or msg.get("id") == self.last_id:  # one reply spans several lines
                    continue
                self.last_id = msg.get("id")
                self.out += usage.get("output_tokens", 0) or 0
                self.ctx = sum(usage.get(k, 0) or 0 for k in
                               ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                self.model = msg.get("model") or self.model

    def ctx_max(self):
        """Best guess of the context window: 1M for [1m] models or once past 200K, else 200K."""
        return 1_000_000 if "[1m]" in self.model or self.ctx > 200_000 else 200_000


def short_model(model):
    m = (model or "").replace("claude-", "").replace("[1m]", "")
    return m[:20]


# ---- BLE link ----------------------------------------------------------------------
class DevicePanel:
    """Runs the BLE link on its own asyncio thread. `send(snapshot_dict)` is thread-safe and
    only the newest snapshot is delivered. `on_command(dict)` is called on the BLE thread."""

    def __init__(self, on_command):
        self.on_command = on_command
        self.status = "bleak missing" if not HAVE_BLEAK else "searching"
        self._latest = None
        self._events = collections.deque(maxlen=64)  # ev lines for the factory board, oldest dropped
        self.device_name = None
        self._stop = False
        self._wake = None
        self._loop = None
        self._thread = None
        if HAVE_BLEAK:
            self._thread = threading.Thread(target=self._run, daemon=True, name="device-panel")
            self._thread.start()

    def send(self, snapshot):
        self._latest = (json.dumps(snapshot, separators=(",", ":")) + "\n").encode("ascii", "replace")
        if self._loop and self._wake:
            self._loop.call_soon_threadsafe(self._wake.set)

    def send_event(self, line):
        """One hook event as an ev line; only a factory board wants them."""
        if line is None or self.device_name != FACTORY_NAME:
            return
        self._events.append((json.dumps(line, separators=(",", ":")) + "\n").encode("ascii", "replace"))
        if self._loop and self._wake:
            self._loop.call_soon_threadsafe(self._wake.set)

    def stop(self):
        self._stop = True
        if self._loop and self._wake:
            self._loop.call_soon_threadsafe(self._wake.set)

    def _run(self):
        global BleakClient, BleakScanner
        from bleak import BleakClient, BleakScanner  # on this thread only (see the note at the top)
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._wake = asyncio.Event()
        try:
            self._loop.run_until_complete(self._main())
        finally:
            self._loop.close()

    async def _main(self):
        while not self._stop:
            self.status = "searching"
            names = {}

            def ours(d, ad):
                hit = SERVICE_UUID in [u.lower() for u in (ad.service_uuids or [])]
                if hit:
                    names[d.address] = ad.local_name or d.name
                return hit
            try:
                dev = await BleakScanner.find_device_by_filter(ours, timeout=6.0)
            except Exception:  # Bluetooth off / no adapter
                self.status = "Bluetooth unavailable"
                await asyncio.sleep(10)
                continue
            if dev is None:
                await asyncio.sleep(2)
                continue
            gone = asyncio.Event()
            try:
                async with BleakClient(dev, disconnected_callback=lambda c: gone.set()) as client:
                    self.status = "connected"
                    self._events.clear()
                    self.device_name = names.get(dev.address)
                    await client.start_notify(TX_UUID, self._on_notify)
                    sent = None
                    chunk = max(20, min(500, (client.mtu_size or 23) - 3))
                    while not self._stop and not gone.is_set():
                        self._wake.clear()  # before sending: a line queued while writing wakes the next round
                        while self._events:
                            line = self._events.popleft()
                            for i in range(0, len(line), chunk):
                                await client.write_gatt_char(RX_UUID, line[i:i + chunk], response=True)
                        data = self._latest
                        if data is not None and data is not sent:
                            for i in range(0, len(data), chunk):
                                await client.write_gatt_char(RX_UUID, data[i:i + chunk], response=True)
                            sent = data
                        try:
                            await asyncio.wait_for(self._wake.wait(), timeout=1.0)
                        except asyncio.TimeoutError:
                            pass
            except Exception:
                pass
            self.device_name = None
            self.status = "searching"
            await asyncio.sleep(1)
        self.status = "off"

    def _on_notify(self, _char, data):
        for line in bytes(data).decode("utf-8", "replace").splitlines():
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            if not isinstance(cmd, dict):
                continue
            if cmd.get("t") == "hello":  # the board says which app it is (its name may only be in the scan response)
                if cmd.get("app") == "factory":
                    self.device_name = FACTORY_NAME
                continue
            self.on_command(cmd)


EVENT_CODES = {
    "SessionStart": "start", "UserPromptSubmit": "prompt", "PreToolUse": "pre", "PostToolUse": "post",
    "PostToolUseFailure": "fail", "PermissionRequest": "perm", "Notification": "note", "SubagentStart": "sub+",
    "SubagentStop": "sub-", "PreCompact": "cmp+", "PostCompact": "cmp-", "Stop": "stop", "StopFailure": "err",
    "SessionEnd": "end",
}


def tool_detail(tool, inp):
    """A few words on what a tool call works on: a file name, a command's program, a pattern, a host."""
    for key in ("file_path", "notebook_path"):
        if inp.get(key):
            return os.path.basename(str(inp[key]).rstrip("\\/"))
    if inp.get("command"):
        words = str(inp["command"]).split()
        return os.path.basename(words[0]) if words else ""
    if inp.get("url"):
        url = str(inp["url"]).split("//", 1)[-1]
        return url.split("/", 1)[0]
    for key in ("pattern", "query", "skill", "subagent_type", "description", "prompt"):
        if inp.get(key):
            return str(inp[key])
    return tool.split("__")[-1] if tool.startswith("mcp__") else ""


def event_line(ev):
    """{"t":"ev","id","e","tl","x"} for the factory board, or None for an event it does not show."""
    name = ev.get("hook_event_name", "")
    code = EVENT_CODES.get(name)
    sid = ev.get("session_id")
    if not code or not sid:
        return None
    tool = ev.get("tool_name") or ""
    inp = ev.get("tool_input") if isinstance(ev.get("tool_input"), dict) else {}
    if name == "Notification":
        x = ev.get("notification_type") or ""
    elif name in ("SubagentStart", "SubagentStop"):
        x = ev.get("agent_type") or ""
    elif name in ("PreCompact", "PostCompact"):
        x = ev.get("trigger") or ""
    elif name == "StopFailure":
        x = ev.get("error_type") or ev.get("error") or ""
    elif name in ("SessionStart", "SessionEnd"):
        x = ev.get("source") or ev.get("reason") or ""
    else:
        x = tool_detail(tool, inp) if tool else ""
    return {"t": "ev", "id": sid, "e": code,
            "tl": ascii_text("MCP" if tool.startswith("mcp__") else tool, 12), "x": ascii_text(str(x), 24)}


def build_snapshot(sessions, cards, titles, usage, limits=None):
    """sessions: sid -> dict(project, agent, transcript, last, working, hidden); cards: the overlay's cards."""
    now = time.time()
    rows = []
    for sid, s in sessions.items():
        u = usage.get(sid)
        c = cards.get(sid)
        # Every open session (working or idle). Swiped-away ones stay hidden until they do
        # something new; ones silent for STALE_AFTER are assumed gone (no SessionEnd came).
        if s.get("hidden") or (not c and now - s.get("last", now) > STALE_AFTER):
            continue
        rows.append(dict(
            id=sid,
            k=c["kind"] if c else "",
            a=s.get("agent", "claude"),
            p=ascii_text(s.get("project", ""), 38),
            n=ascii_text(titles.get(sid, "") or sid[:4], 60),
            b=ascii_text(c["body"], BODY_CHARS) if c else "",
            ca=int(now - c["ts"]) if c else 0,
            w=bool(s.get("working")),
            la=int(now - s.get("last", now)),
            m=short_model(u.model) if u else "",
            c=u.ctx if u else 0,
            cm=u.ctx_max() if u else 0,
            o=u.out if u else 0,
            u=u.turns if u else 0,
        ))
    order = {"permission": 0, "decision": 1, "waiting": 2, "done": 3, "": 4}
    rows.sort(key=lambda r: (order.get(r["k"], 4), r["ca"] if r["k"] else r["la"]))
    lim = {}  # plan usage: percent used + seconds until the window resets
    for key, short in (("five_hour", "h5"), ("seven_day", "d7")):
        w = (limits or {}).get(key) or {}
        pct, resets = w.get("used_percentage"), w.get("resets_at")
        if isinstance(pct, (int, float)) and isinstance(resets, (int, float)) and resets > now:
            lim[short] = int(round(pct))
            lim[short + "r"] = int(resets - now)
    lt = time.localtime(now)
    snap = {"t": "state", "s": rows[:MAX_SESSIONS],
            "tod": lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec}  # local time of day (office window, clock)
    if lim:
        snap["lim"] = lim
    return snap
