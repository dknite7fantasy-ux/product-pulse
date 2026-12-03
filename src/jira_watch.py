"""Posts Jira status changes back into the Slack thread each ticket came from.

Every POLL_SECONDS the bot asks Jira for its tickets (label product-pulse) and
compares each status to the last one it saw. On a change, it replies in the
original thread, which it finds from the Slack link inside the ticket.

It also posts new or edited comments and other field changes (who changed
what), found by watching each ticket's last-updated time. Restricted comments
are mentioned without their text.

If a ticket it was watching disappears, it asks Jira for that ticket directly.
Only when Jira says it doesn't exist does the bot post that it can't find the
ticket (it may have been deleted, or the bot may have lost access), and then it
stops watching it. Errors never count as a missing ticket.

Last-seen statuses and threads are saved in .pulse_state.json (gitignored), so
changes made while the bot was off are posted when it starts again.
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
    """{key: {"status": str, "thread": [channel, thread_ts] or None, "updated": Jira time or None}}"""
    try:
        state = json.loads(STATE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    # Older versions saved only the status: {key: "In Progress"}
    return {key: value if isinstance(value, dict) else {"status": value, "thread": None, "updated": None}
            for key, value in state.items()}


def _save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2))


def _thread_of(issue):
    """[channel, thread_ts] from the Slack permalink in the ticket, or None."""
    match = SLACK_LINK.search(json.dumps(issue["fields"].get("description")))
    if not match:
        return None
    channel, seconds, micros = match.groups()
    return [channel, f"{seconds}.{micros}"]


def _link(key):
    return f"<{config.JIRA_BASE_URL}/browse/{key}|{key}>"


def _message(key, change, old_status, new_status, category):
    who, from_status, _ = change or (None, old_status, new_status)
    icon = ":white_check_mark:" if category == "done" else ":arrows_counterclockwise:"
    text = f"{icon} {_link(key)} moved *{from_status or old_status} → {new_status}*"
    if who:
        text += f" (by {who})"
    if category == "done":
        text += "\n_Want to check whether it worked? Ask me to re-run the numbers from this thread._"
    return text


MAX_UPDATE_LINES = 6


def _slack_escape(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _update_message(key, updates):
    """One message for new comments and field changes, or None if there are none."""
    lines = []
    for who, kind, text in updates["comments"]:
        action = "commented" if kind == "new" else "edited a comment"
        if text is None:  # restricted in Jira: say it exists, never show it
            lines.append(f"• *{_slack_escape(who)}* {action} (restricted in Jira, so not shown here)")
            continue
        text = _slack_escape(" ".join(text.split()))
        if len(text) > 300:
            text = text[:300] + "…"
        lines.append(f"• *{_slack_escape(who)}* {action}: “{text}”")
    for who, names in updates["fields"]:
        lines.append(f"• *{_slack_escape(who)}* changed {_slack_escape(', '.join(names))}")
    if not lines:
        return None
    extra = len(lines) - MAX_UPDATE_LINES
    lines = lines[:MAX_UPDATE_LINES] + ([f"• …and {extra} more. See the ticket."] if extra > 0 else [])
    return f":speech_balloon: {_link(key)} was updated:\n" + "\n".join(lines)


def _missing_message(key):
    return (
        f":wastebasket: I can't find *{key}* in Jira anymore. It may have been deleted, "
        "or I may no longer have access to it. I've stopped watching it."
    )


def poll_once(slack_client):
    """Check every bot ticket once and post any changes. Returns how many messages were posted."""
    posted = 0
    with _lock:
        state = _load_state()
        found = set()
        for issue in jira.bot_tickets():
            key = issue["key"]
            found.add(key)
            status = issue["fields"]["status"]
            new_status, category = status["name"], status["statusCategory"]["key"]
            entry = state.get(key) or {}
            old_status, old_updated = entry.get("status"), entry.get("updated")
            updated = issue["fields"].get("updated")
            thread = _thread_of(issue) or entry.get("thread")
            state[key] = {"status": new_status, "thread": thread, "updated": updated}
            status_changed = old_status is not None and old_status != new_status
            other_changes = bool(old_updated and updated and updated != old_updated)
            if not (status_changed or other_changes):
                continue  # first time we've seen it (baseline), or unchanged
            if not thread:
                print(f"[jira-watch] {key} changed but has no Slack link; skipping")
                continue

            if status_changed:
                change = jira.last_status_change(key)
                slack_client.chat_postMessage(
                    channel=thread[0], thread_ts=thread[1],
                    text=_message(key, change, old_status, new_status, category),
                )
                print(f"[jira-watch] {key}: {old_status} -> {new_status}")
                posted += 1
            if other_changes:
                try:
                    text = _update_message(key, jira.updates_since(key, old_updated))
                except Exception as e:  # try again next round, from the same time
                    print(f"[jira-watch] couldn't get updates for {key}: {str(e)[:200]}")
                    state[key]["updated"] = old_updated
                    text = None
                if text:  # None when the only change was the status
                    slack_client.chat_postMessage(channel=thread[0], thread_ts=thread[1], text=text)
                    print(f"[jira-watch] {key}: posted comments or other changes")
                    posted += 1

        # Tickets we were watching that the search didn't return
        for key in [k for k in state if k not in found]:
            try:
                if jira.get_issue(key) is not None:
                    continue  # still there (e.g. its label was removed): keep watching
            except Exception as e:  # Jira unreachable: don't call it missing, check next round
                print(f"[jira-watch] couldn't check {key}: {str(e)[:200]}")
                continue
            thread = state.pop(key).get("thread")
            if thread:
                slack_client.chat_postMessage(channel=thread[0], thread_ts=thread[1], text=_missing_message(key))
                posted += 1
            print(f"[jira-watch] {key} not found in Jira (deleted or no access); stopped watching")
        _save_state(state)
    return posted


def remember(key, status="To Do", thread=None):
    """Record a just-created ticket, so its first move gets posted (also if it's deleted)."""
    with _lock:
        state = _load_state()
        state.setdefault(key, {"status": status, "thread": thread, "updated": None})
        _save_state(state)


def move(key, wanted_status):
    """Move a ticket for an approved Slack request. Returns (old_status, new_status, thread).

    Records the new status, so the watcher doesn't post the same change again.
    Raises LookupError with a message for the user if the ticket can't be moved.
    """
    with _lock:
        issue = jira.get_issue(key)
        if issue is None:
            raise LookupError(f"I can't find {key} in Jira. It may have been deleted, or I may no longer have access to it.")
        old_status = issue["fields"]["status"]["name"]
        if old_status.casefold() == wanted_status.casefold():
            raise LookupError(f"{key} is already in {old_status}.")
        match = jira.find_status(key, wanted_status)
        if match is None:
            options = ", ".join(jira.status_options(key)) or "none"
            raise LookupError(f"{key} can't move from {old_status} to {wanted_status}. It can move to: {options}.")
        new_status, transition_id = match
        jira.move_issue(key, transition_id)
        state = _load_state()
        entry = state.get(key)
        if entry is not None:  # only tickets the watcher already follows
            entry["status"] = new_status
            _save_state(state)
        return old_status, new_status, (entry or {}).get("thread")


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
