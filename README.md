# FocusPing

A small always-on-top overlay for Windows that tells you when a Claude Code session
needs you. It shows on **whichever monitor your mouse is on** and follows it.

| Card | When |
|------|------|
| 🟢 Done | a session finished its turn (shows its last message) |
| 🟠 Needs decision | a session asks a question (`AskUserQuestion`) or has a plan to approve |
| 🔴 Needs permission | a session is waiting on a permission prompt |
| 🔵 Waiting for you | a session has been idle waiting for input |

One card per session (project folder + first 4 chars of the session id).

**Click a card** to jump to that session's window (restored if minimised); the card clears.
FocusPing learns each session's window when you submit a prompt there (the window you typed in);
before that, it picks the first window whose title has the project name. **✕** dismisses a card
without switching. A card also clears by itself when you send that session a new prompt.
New cards slide in from the screen edge, and a ring pulses around your mouse with a
line of solid dots (fading out toward the card)
pointing to the card for 2 seconds. "Needs" cards glow (pulsing border and tint) until handled,
and beep + shake + point again every 2 minutes. "Done" cards pulse 3 times, then sit still.
The overlay never takes focus or shows in the taskbar.

**Tray icon:** FocusPing sits in the notification area. The icon takes the colour of the most urgent
card (red permission, amber decision, blue waiting, green done, grey none) and its tooltip counts them.
Right-click it (or any card) for settings: position, reminder interval, auto-hide for Done cards,
sound, pointer cue, quit-with-Claude, plus Test ping / Clear all / Quit. Settings are saved to
`%APPDATA%\FocusPing\settings.json`. Windows puts new tray icons in the overflow (^) first; drag it
onto the taskbar to keep it visible.

**Debug:** press **Ctrl+Alt+P** anywhere to show a test card (each press cycles Done → Decision →
Permission → Waiting), so you can see the animations without a real session.

## Setup

Needs Python 3 (with tkinter, the standard installer has it) and `curl` (built into Windows 10+).
No pip packages.

```sh
python install_hooks.py          # adds the hooks to ~/.claude/settings.json (backup: settings.json.focusping.bak)
pythonw focusping.py             # start it now (later, a Claude session start launches it)
python test_ping.py              # send 3 sample cards
```

Already-running Claude Code sessions pick up the new hooks after a restart (or `/hooks`).

Remove the hooks: `python install_hooks.py --uninstall`.

**Runs only while Claude Code does:** a `SessionStart` hook launches FocusPing if it isn't
running, and it quits by itself ~20 s after the last Claude Code process (`claude.exe`, not the
desktop app) is gone. Turn that off with `AUTO_EXIT = False`.

**Memory:** ~20 MB private. `python profile_mem.py` measures it idle, with 12 cards, and during
the pointer cue. The pointer is drawn with GDI+ into a per-pixel-alpha window; nothing is kept
between frames.

## How it works

Claude Code hooks (`Stop`, `Notification`, `UserPromptSubmit`, `SessionEnd`, and `PreToolUse`
for `AskUserQuestion|ExitPlanMode`) pipe their JSON to `curl`, which POSTs it to
`http://127.0.0.1:47821/event`. `focusping.py` listens there (localhost only) and draws the cards.
If the overlay isn't running, the hooks fail silently.

Settings (corner, width, reminder interval, sound, auto-hide for Done cards) are constants
at the top of `focusping.py`.
