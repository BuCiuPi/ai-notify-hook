# AI Notify Hook

A small always-on-top overlay for Windows that tells you when an AI coding agent session needs
you: **Claude Code**, **Codex** or **Antigravity**. It shows on **whichever monitor your mouse is on**
and follows it.

| Card | When |
|------|------|
| 🟢 Done | a session finished its turn (shows its last message) |
| 🟠 Needs decision | a session asks a question (`AskUserQuestion`) or has a plan to approve |
| 🔴 Needs permission | a session is waiting on a permission prompt |
| 🔵 Waiting for you | a session has been idle waiting for input |

What each agent can report depends on its hooks:

| Agent | Done | Needs decision | Needs permission | Waiting | Clears when you prompt |
|-------|:----:|:--------------:|:----------------:|:-------:|:----------------------:|
| Claude Code | ✓ (last message) | ✓ | ✓ | ✓ | ✓ |
| Codex | ✓ (last message) | | ✓ (the command it wants to run) | | ✓ |
| Antigravity | ✓ | | | | ✓ (when it starts working) |

Antigravity's hooks have no event for "waiting on your approval", so it only gets Done cards.
Cards from Codex and Antigravity name the agent next to the project.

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
sound, pointer cue, window glow, quit-when-agents-close, plus Test ping / Clear all / Quit. Settings are saved to
`%APPDATA%\AINotifyHook\settings.json`. Windows puts new tray icons in the overflow (^) first; drag it
onto the taskbar to keep it visible.

**Debug:** press **Ctrl+Alt+P** anywhere to show a test card (each press cycles Done → Decision →
Permission → Waiting), so you can see the animations without a real session.

## ESP32 panel (Bluetooth)

AI Notify Hook can mirror its cards, plus each session's **usage**, to an ES3C35P ESP32-S3 3.5" board
running the **AI Notify Panel** firmware (`ai-notify-panel/` in
[ESP32-S3-3.5Inch](https://github.com/BuCiuPi/ESP32-S3-3.5Inch)). Turn it on with
**Mirror to ESP32 panel (Bluetooth)** in the tray menu; the line under it shows the link status
(searching / connected / Bluetooth unavailable / bleak missing). It finds the board by its BLE service
and reconnects by itself.

The panel shows one row per session (newest needs-you first): card colour and state, project and
session name, the card's message, its age, and usage read from the session transcript: context size
(tokens and a bar against the context window: 1M for `[1m]` models or past 200K, else 200K),
output tokens, prompts typed, and the model. A new card flashes the screen in its colour; while a
session needs you the screen edge pulses. **Tap** a row to jump to that session's window here (like
clicking its card); **swipe it left** to dismiss its card.

Running from source needs `pip install bleak` (Windows 10+, Bluetooth LE adapter). `build.py` bundles it.
Plan-wide limits (the 5-hour / weekly % from `/usage`) are not in the transcripts, so the panel doesn't show them.

### Live hooks: AI Notify Factory

The **AI Notify Factory** firmware (`ai-notify-factory/` in the same repo) shows Claude Code's hooks as
they happen: one production cell per session, where every tool call is an item made by the assembler and
carried off on a belt (failed calls go to the scrap chest), subagents are drones, a compaction runs the
press and a finished turn ships the crate. A ticker lists the newest events. After connecting, the board
sends `{"t":"hello","app":"factory"}`, and from then on the overlay also sends it one line per hook
event, in order, ahead of the state lines:

```json
{"t":"ev","id":"<session id>","e":"pre","tl":"Edit","x":"main.cpp"}
```

`e` is `start`, `prompt`, `pre`, `post`, `fail`, `perm`, `note`, `sub+`, `sub-`, `cmp+`, `cmp-`, `stop`,
`err` or `end`; `tl` the tool (`MCP` for any MCP tool), `x` a short target (a file name, a command's
program, a pattern, a host, a subagent type). Other boards never get these lines.

## Install

Download `AINotifyHook-Setup-<version>.exe` from the repo's **Releases** page and run it. No admin
rights or Python needed. It installs to `%LOCALAPPDATA%\Programs\AINotifyHook`, adds a Start-menu entry,
and adds hooks for each agent it finds (each file is backed up to `<name>.ai-notify-hook.bak` first):

| Agent | Hook file | After installing |
|-------|-----------|------------------|
| Claude Code | `~/.claude/settings.json` | restart running sessions (or run `/hooks`) |
| Codex | `~/.codex/hooks.json` (if `~/.codex` exists) | run `/hooks` in Codex once and **trust** the new hooks; Codex skips untrusted hooks |
| Antigravity | `~/.gemini/config/hooks.json` (if Antigravity is installed) | restart Antigravity; it reads hooks only at startup |

Installed an agent later? Run the setup again (or `AINotifyHook.exe --install`) to add its hooks.
Uninstall from Windows Settings > Apps; that stops the app and removes the hooks from all three.
Needs `curl` for Claude Code's hooks, which is built into Windows 10+.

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
python build.py                       # -> dist/AINotifyHook/, dist/AINotifyHook-Setup-<version>.exe
```

`build.py` makes a `.venv-build` with PyInstaller on first run, draws the icon, freezes the app into a
folder (it starts in ~150 ms, which matters as Codex and Antigravity run it once per hook event) and runs
`installer.iss`. Bump `__version__` in `ai_notify_hook.py` for a new release.

**Runs only while an agent does:** each agent's `SessionStart` hook launches AI Notify Hook if it isn't
running, and it quits by itself ~20 s after the last agent process is gone (`claude.exe` but not the
Claude desktop app, `codex*.exe`, `antigravity*.exe`). Turn that off with `AUTO_EXIT = False`.

**Memory:** ~20 MB private. `python profile_mem.py` measures it idle, with 12 cards, and during
the pointer cue. The pointer is drawn with GDI+ into a per-pixel-alpha window; nothing is kept
between frames.

## How it works

Every agent runs a command on certain events and passes the event's JSON on stdin. That JSON ends up
at `http://127.0.0.1:47821/event`, where `ai_notify_hook.py` listens (localhost only) and draws the cards.

- **Claude Code** (`Stop`, `Notification`, `UserPromptSubmit`, `SessionStart`, `SessionEnd`): the hook
  pipes the JSON to `curl`. Claude Code runs hooks in bash. The events that come on every tool call
  (`PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PermissionRequest`, `SubagentStart`/`Stop`,
  `PreCompact`/`PostCompact`, `StopFailure`) are `"type": "http"` hooks instead: Claude Code POSTs them
  itself, so no process starts per tool call. `PreToolUse` gives the decision cards (`AskUserQuestion`,
  `ExitPlanMode`); the rest only feed the factory board. Needs a Claude Code recent enough to have http
  hooks and these events (tested on 2.1.333).
- **Codex** (`SessionStart`, `UserPromptSubmit`, `Stop`, `PermissionRequest`, `SessionEnd`) and
  **Antigravity** (`SessionStart`, `PreInvocation`, `Stop`): the hook runs
  `AINotifyHook.exe --hook <agent> <event>` (`hook_forward.py`), which POSTs the JSON and exits. It's an
  unquoted path with no spaces, so it runs the same in cmd, PowerShell or bash, whichever the agent uses.
  On `SessionStart` it starts the overlay if it isn't running.

`normalize()` maps Codex and Antigravity payloads onto Claude Code's field names; Antigravity's
`conversationId` becomes the session and its first workspace folder the project.
If the overlay isn't running, every hook exits quietly and the agent carries on.

Settings (corner, width, reminder interval, sound, auto-hide for Done cards) are constants
at the top of `ai_notify_hook.py`.
