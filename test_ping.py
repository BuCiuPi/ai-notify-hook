"""Send fake hook events to a running AI Notify Hook so you can see the cards."""

import json
import urllib.request

URL = "http://127.0.0.1:47821/event"
SAMPLES = [
    {"hook_event_name": "Stop", "session_id": "a1b2-test", "cwd": r"F:\UnityProjects\CatCollectingGame",
     "last_assistant_message": "T-015 crafting rules written and pushed."},
    {"hook_event_name": "PreToolUse", "session_id": "c3d4-test", "cwd": r"F:\UnityProjects\Pachinko",
     "tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Which save format should we use?"}]}},
    {"hook_event_name": "Notification", "session_id": "e5f6-test", "cwd": r"F:\UnityProjects\jigsaw",
     "message": "Claude needs your permission to use Bash", "notification_type": "permission_prompt"},
]

for ev in SAMPLES:
    req = urllib.request.Request(URL, json.dumps(ev).encode(), {"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=2)
print("sent", len(SAMPLES), "events")
