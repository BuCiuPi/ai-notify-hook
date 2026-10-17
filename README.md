# FocusPing

A small always-on-top overlay for Windows that tells you when a Claude Code session
needs you. It shows on **whichever monitor your mouse is on** and follows it.

| Card | When |
|------|------|
| 🟢 Done | a session finished its turn (shows its last message) |
| 🟠 Needs decision | a session asks a question (`AskUserQuestion`) or has a plan to approve |
| 🔴 Needs permission | a session is waiting on a permission prompt |
| 🔵 Waiting for you | a session has been idle waiting for input |

One card per session (project folder + first 4 chars of the session id). A card clears
when you click it, or by itself when you send that session a new prompt.
New cards slide in from the screen edge, and a soft glowing ring pulses around your mouse with a
line of glowing dots (fading out toward the card)
pointing to the card for 2 seconds. "Needs" cards glow (pulsing border and tint) until handled,
and beep + shake + point again every 2 minutes. "Done" cards pulse 3 times, then sit still. Right-click a card for
**Test ping** / **Clear all** / **Quit**. The overlay never takes focus or shows in the taskbar.

**Debug:** press **Ctrl+Alt+P** anywhere to show a test card (each press cycles Done → Decision →
Permission → Waiting), so you can see the animations without a real session.

## Setup

Needs Python 3 (with tkinter, the standard installer has it), `numpy` (`pip install numpy`) and
`curl` (built into Windows 10+).

```sh
python install_hooks.py          # adds the hooks to ~/.claude/settings.json (backup: settings.json.focusping.bak)
pythonw focusping.py             # start the overlay (no console)
python test_ping.py              # send 3 sample cards
```

Already-running Claude Code sessions pick up the new hooks after a restart (or `/hooks`).

Remove the hooks: `python install_hooks.py --uninstall`.

**Start with Windows:** press `Win+R`, type `shell:startup`, and put a shortcut there to
`pythonw.exe "F:\UnityProjects\FocusPing\focusping.py"`.

## How it works

Claude Code hooks (`Stop`, `Notification`, `UserPromptSubmit`, `SessionEnd`, and `PreToolUse`
for `AskUserQuestion|ExitPlanMode`) pipe their JSON to `curl`, which POSTs it to
`http://127.0.0.1:47821/event`. `focusping.py` listens there (localhost only) and draws the cards.
If the overlay isn't running, the hooks fail silently.

Settings (corner, width, reminder interval, sound, auto-hide for Done cards) are constants
at the top of `focusping.py`.
