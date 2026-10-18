# AI Notify Hook

A small always-on-top overlay for Windows that tells you when a Claude Code session
needs you. It shows on **whichever monitor your mouse is on** and follows it.

| Card | When |
|------|------|
| 🟢 Done | a session finished its turn (shows its last message) |
| 🟠 Needs decision | a session asks a question (`AskUserQuestion`) or has a plan to approve |
| 🔴 Needs permission | a session is waiting on a permission prompt |
| 🔵 Waiting for you | a session has been idle waiting for input |

One card per session. It shows the project folder and the session's name: the one you gave it
with `/rename`, else the title Claude Code generated (read from the session transcript). Before a
session has a name, the first 4 chars of its id are shown instead.

**Window glow:** the window of a session that needs you glows from its edges inward, in the card's
colour, pulsing while you're in another window (Done cards glow only while they pulse). When you click
the card or switch to that window, the glow stays lit for 5 s (`GLOW_LINGER`), then fades. Hover a card
to light up its window at full brightness, which helps when several session windows are tiled side by side. Turn it off in the tray menu.

**Click a card** to jump to that session's window (restored if minimised); the card clears.
AI Notify Hook learns each session's window when you submit a prompt there (the window you typed in);
before that, it picks the first window whose title has the project name. **✕** dismisses a card
without switching. A card also clears by itself when you send that session a new prompt.
New cards slide in from the screen edge, and a ring pulses around your mouse with a
line of solid dots (fading out toward the card)
pointing to the card for 2 seconds. "Needs" cards glow (pulsing border and tint) until handled,
and beep + shake + point again every 2 minutes. "Done" cards pulse 3 times, then sit still.
The overlay never takes focus or shows in the taskbar.

**Tray icon:** AI Notify Hook sits in the notification area. The icon takes the colour of the most urgent
card (red permission, amber decision, blue waiting, green done, grey none) and its tooltip counts them.
Right-click it (or any card) for settings: position, reminder interval, auto-hide for Done cards,
sound, pointer cue, window glow, quit-with-Claude, plus Test ping / Clear all / Quit. Settings are saved to
`%APPDATA%\AINotifyHook\settings.json`. Windows puts new tray icons in the overflow (^) first; drag it
onto the taskbar to keep it visible.

**Debug:** press **Ctrl+Alt+P** anywhere to show a test card (each press cycles Done → Decision →
Permission → Waiting), so you can see the animations without a real session.

## Install

Download `AINotifyHook-Setup-<version>.exe` from the repo's **Releases** page and run it. No admin
rights or Python needed. It installs to `%LOCALAPPDATA%\Programs\AI Notify Hook`, adds the Claude Code
hooks to `~/.claude/settings.json` (backup: `settings.json.ai-notify-hook.bak`), and adds a Start-menu
entry. Uninstall it from Windows Settings > Apps; that stops it and removes the hooks too.
Needs `curl`, which is built into Windows 10+.

## Run from source

Needs Python 3 (with tkinter, the standard installer has it). No pip packages.

```sh
python install_hooks.py          # adds the hooks, pointing at this script
pythonw ai_notify_hook.py        # start it now (later, a Claude session start launches it)
python test_ping.py              # send 3 sample cards
```

Remove the hooks: `python install_hooks.py --uninstall`.

## Build the installer

```sh
winget install JRSoftware.InnoSetup   # once
python build.py                       # -> dist/AINotifyHook.exe, dist/AINotifyHook-Setup-<version>.exe
```

`build.py` makes a `.venv-build` with PyInstaller on first run, draws the icon, freezes the app into one
exe and runs `installer.iss`. Bump `__version__` in `ai_notify_hook.py` for a new release.

Already-running Claude Code sessions pick up the new hooks after a restart (or `/hooks`).

**Runs only while Claude Code does:** a `SessionStart` hook launches AI Notify Hook if it isn't
running, and it quits by itself ~20 s after the last Claude Code process (`claude.exe`, not the
desktop app) is gone. Turn that off with `AUTO_EXIT = False`.

**Memory:** ~20 MB private. `python profile_mem.py` measures it idle, with 12 cards, and during
the pointer cue. The pointer is drawn with GDI+ into a per-pixel-alpha window; nothing is kept
between frames.

## How it works

Claude Code hooks (`Stop`, `Notification`, `UserPromptSubmit`, `SessionEnd`, and `PreToolUse`
for `AskUserQuestion|ExitPlanMode`) pipe their JSON to `curl`, which POSTs it to
`http://127.0.0.1:47821/event`. `ai_notify_hook.py` listens there (localhost only) and draws the cards.
If the overlay isn't running, the hooks fail silently.

Settings (corner, width, reminder interval, sound, auto-hide for Done cards) are constants
at the top of `ai_notify_hook.py`.
