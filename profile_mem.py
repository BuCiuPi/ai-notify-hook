"""Measure AI Notify Hook's memory: idle, with cards, during the pointer cue, and after.

Stops any running AI Notify Hook first (they share the port), and leaves a fresh one
running when done. Numbers are the process's private bytes and working set.
"""

import ctypes
import json
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes

URL = "http://127.0.0.1:47821/event"
HERE = __file__.rsplit("\\", 1)[0]


class PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


k32 = ctypes.windll.kernel32
k32.OpenProcess.restype = wintypes.HANDLE


def memory(pid):
    h = k32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED_INFORMATION | VM_READ
    pmc = PMC(cb=ctypes.sizeof(PMC))
    ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb)
    k32.CloseHandle(h)
    mb = 1024 * 1024
    return pmc.PrivateUsage / mb, pmc.WorkingSetSize / mb, pmc.PeakWorkingSetSize / mb


def send(ev):
    urllib.request.urlopen(urllib.request.Request(URL, json.dumps(ev).encode()), timeout=2)


def report(label, pid):
    priv, ws, peak = memory(pid)
    print(f"{label:<28} private {priv:6.1f} MB   working set {ws:6.1f} MB   peak WS {peak:6.1f} MB")


def main():
    try:  # stop a running instance
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-NetTCPConnection -LocalPort 47821 -State Listen).OwningProcess"],
                             capture_output=True, text=True).stdout.split()
        for pid in out:
            subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
        time.sleep(1)
    except OSError:
        pass
    pythonw = sys.executable.replace("python.exe", "pythonw.exe")
    proc = subprocess.Popen([pythonw, HERE + "\\ai_notify_hook.py"])
    time.sleep(3)
    report("idle (no cards)", proc.pid)
    for i in range(12):
        send({"hook_event_name": "Stop", "session_id": f"prof{i:02d}", "cwd": "Profile",
              "last_assistant_message": "Profiling card " * 8})
        time.sleep(0.05)
    time.sleep(0.4)
    report("12 cards + pointer cue", proc.pid)
    time.sleep(2.5)
    report("12 cards, cue finished", proc.pid)
    for i in range(12):
        send({"hook_event_name": "UserPromptSubmit", "session_id": f"prof{i:02d}"})
    time.sleep(1.5)
    report("cards cleared", proc.pid)
    print(f"(AI Notify Hook left running, pid {proc.pid})")


if __name__ == "__main__":
    main()
