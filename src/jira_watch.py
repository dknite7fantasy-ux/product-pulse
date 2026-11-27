"""Posts Jira status changes back into the Slack thread each ticket came from.

Every POLL_SECONDS the bot asks Jira for its tickets (label product-pulse) and
compares each status to the last one it saw. On a change, it replies in the
original thread, which it finds from the Slack link inside the ticket.

Last-seen statuses are saved in .pulse_state.json (gitignored), so moves made
while the bot was off are posted when it starts again.
"""
import json
import re
import threading
import time
from pathlib import Path

import config
from src import jira

POLL_SECONDS = 60
STATE_FILE = Path(__file__).resolve().parent.parent / ".pulse_state.json"
SLACK_LINK = re.compile(r"/archives/([A-Z0-9]+)/p(\d{10})(\d{6})")

_lock = threading.Lock()


def _load_state():
    try:
        return json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2))


def _thread_of(issue):
    """(channel, thread_ts) from the Slack permalink in the ticket, or None."""
    match = SLACK_LINK.search(json.dumps(issue["fields"].get("description")))
    if not match:
        return None
    channel, seconds, micros = match.groups()
    return channel, f"{seconds}.{micros}"


def _message(issue, change, old_status, new_status, category):
    key = issue["key"]
    url = f"{config.JIRA_BASE_URL}/browse/{key}"
    who, from_status, _ = change or (None, old_status, new_status)
    icon = ":white_check_mark:" if category == "done" else ":arrows_counterclockwise:"
    text = f"{icon} <{url}|{key}> moved *{from_status or old_status} → {new_status}*"
    if who:
        text += f" (by {who})"
    if category == "done":
        text += "\n_Want to check whether it worked? Ask me to re-run the numbers from this thread._"
    return text


def poll_once(slack_client):
    """Check every bot ticket once and post any status changes. Returns how many were posted."""
    posted = 0
    with _lock:
        state = _load_state()
        for issue in jira.bot_tickets():
            key = issue["key"]
            status = issue["fields"]["status"]
            new_status, category = status["name"], status["statusCategory"]["key"]
            old_status = state.get(key)
            state[key] = new_status
            if old_status is None or old_status == new_status:
                continue  # first time we've seen it (baseline), or unchanged

            thread = _thread_of(issue)
            if not thread:
                print(f"[jira-watch] {key} changed but has no Slack link; skipping")
                continue
            change = jira.last_status_change(key)
            channel, thread_ts = thread
            slack_client.chat_postMessage(
                channel=channel, thread_ts=thread_ts,
                text=_message(issue, change, old_status, new_status, category),
            )
            print(f"[jira-watch] {key}: {old_status} -> {new_status}")
            posted += 1
        _save_state(state)
    return posted


def remember(key, status="To Do"):
    """Record a just-created ticket's status, so its first move gets posted."""
    with _lock:
        state = _load_state()
        state.setdefault(key, status)
        _save_state(state)


def start(slack_client):
    """Run poll_once forever in a background thread (stops when the bot stops)."""
    def loop():
        while True:
            try:
                poll_once(slack_client)
            except Exception as e:  # e.g. Jira briefly unreachable: try again next round
                print(f"[jira-watch] poll failed: {str(e)[:200]}")
            time.sleep(POLL_SECONDS)

    threading.Thread(target=loop, daemon=True, name="jira-watch").start()
    print(f"[jira-watch] watching Jira every {POLL_SECONDS}s")
