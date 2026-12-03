"""Create and move Jira tickets from the Slack bot (Jira Cloud REST API v3).

The bot never changes Jira on its own: Claude drafts a ticket or a status
change, a person clicks a button in Slack, and only then does create_issue()
or move_issue() run. The bot can't delete tickets.
"""
from datetime import datetime

import requests

import config


def _text(text, href=None):
    node = {"type": "text", "text": text}
    if href:
        node["marks"] = [{"type": "link", "attrs": {"href": href}}]
    return node


def _paragraph(*nodes):
    return {"type": "paragraph", "content": list(nodes)}


def _heading(text):
    return {"type": "heading", "attrs": {"level": 3}, "content": [_text(text)]}


def _description_doc(description, sql_queries, slack_link, requester):
    """Build the ticket body in Atlassian Document Format (Jira's rich-text JSON)."""
    content = [_paragraph(_text(chunk.strip())) for chunk in description.split("\n\n") if chunk.strip()]

    if sql_queries:
        content.append(_heading("SQL used"))
        content += [
            {"type": "codeBlock", "attrs": {"language": "sql"}, "content": [_text(sql.strip())]}
            for sql in sql_queries
        ]

    source = [_text(f"Created by Product Pulse for {requester}")]
    if slack_link:
        source += [_text(" from "), _text("this Slack thread", href=slack_link)]
    content += [_heading("Source"), _paragraph(*source)]
    return {"type": "doc", "version": 1, "content": content}


def create_issue(summary, description, sql_queries=(), slack_link=None, requester="someone"):
    """Create the ticket and return its browser URL, e.g. https://you.atlassian.net/browse/PP-12."""
    fields = {
        "project": {"key": config.JIRA_PROJECT_KEY},
        "issuetype": {"name": config.JIRA_ISSUE_TYPE},
        "summary": summary[:250],
        "description": _description_doc(description, sql_queries, slack_link, requester),
        "labels": ["product-pulse"],
    }
    url = f"{config.JIRA_BASE_URL}/rest/api/3/issue"
    auth = (config.JIRA_EMAIL, config.JIRA_API_TOKEN)

    response = requests.post(url, json={"fields": fields}, auth=auth, timeout=30)
    if response.status_code == 400 and "labels" in response.text:
        # Some project layouts don't allow labels on create; retry without them.
        fields.pop("labels")
        response = requests.post(url, json={"fields": fields}, auth=auth, timeout=30)
    if not response.ok:
        raise RuntimeError(f"Jira error {response.status_code}: {response.text[:500]}")

    key = response.json()["key"]
    return f"{config.JIRA_BASE_URL}/browse/{key}"


def _get(path, **params):
    response = requests.get(
        f"{config.JIRA_BASE_URL}/rest/api/3/{path}",
        params=params,
        auth=(config.JIRA_EMAIL, config.JIRA_API_TOKEN),
        headers={"Accept": "application/json"},
        timeout=30,
    )
    if not response.ok:
        raise RuntimeError(f"Jira error {response.status_code}: {response.text[:300]}")
    return response.json()


def bot_tickets():
    """Every ticket the bot created (label product-pulse), with status, description and last update time."""
    jql = f'project = {config.JIRA_PROJECT_KEY} AND labels = "product-pulse" ORDER BY updated DESC'
    return _get("search/jql", jql=jql, fields="status,summary,description,updated", maxResults=100)["issues"]


def _recent_changelog(key):
    """The ticket's newest 100 history entries, oldest first."""
    page = _get(f"issue/{key}/changelog", maxResults=100)
    if not page["isLast"]:  # jump to the newest entries
        page = _get(f"issue/{key}/changelog", startAt=max(0, page["total"] - 100), maxResults=100)
    return page["values"]


def last_status_change(key):
    """(who, from_status, to_status) of the ticket's most recent status change, or None."""
    for entry in reversed(_recent_changelog(key)):
        for item in entry["items"]:
            if item["field"] == "status":
                return entry["author"]["displayName"], item["fromString"], item["toString"]
    return None


def get_issue(key):
    """The ticket's summary and status, or None if Jira says it doesn't exist.

    Jira answers 404 both for deleted tickets and for ones this account can no
    longer see, so None means either.
    """
    response = requests.get(
        f"{config.JIRA_BASE_URL}/rest/api/3/issue/{key}",
        params={"fields": "status,summary"},
        auth=(config.JIRA_EMAIL, config.JIRA_API_TOKEN),
        headers={"Accept": "application/json"},
        timeout=30,
    )
    if response.status_code == 404:
        return None
    if not response.ok:
        raise RuntimeError(f"Jira error {response.status_code}: {response.text[:300]}")
    return response.json()


def status_options(key):
    """The statuses the ticket can move to now: {status name: transition id}."""
    options = {}
    for transition in _get(f"issue/{key}/transitions")["transitions"]:
        options.setdefault(transition["to"]["name"], transition["id"])
    return options


def find_status(key, wanted):
    """Match `wanted` to one of the ticket's next statuses, ignoring case. Returns (name, id) or None."""
    for name, transition_id in status_options(key).items():
        if name.casefold() == wanted.strip().casefold():
            return name, transition_id
    return None


def move_issue(key, transition_id):
    """Move the ticket using one of its transitions."""
    response = requests.post(
        f"{config.JIRA_BASE_URL}/rest/api/3/issue/{key}/transitions",
        json={"transition": {"id": transition_id}},
        auth=(config.JIRA_EMAIL, config.JIRA_API_TOKEN),
        timeout=30,
    )
    if not response.ok:
        raise RuntimeError(f"Jira error {response.status_code}: {response.text[:300]}")


# Changes not worth posting: status has its own message, and Rank changes when
# someone drags a ticket on the board.
QUIET_FIELDS = {"status", "resolution", "resolutiondate", "rank", "workflow"}


def _when(text):
    """Parse Jira's time format, e.g. 2026-12-03T13:05:12.345-0600."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%f%z")


def _plain_text(node):
    """The text inside a rich-text (Atlassian Document Format) comment."""
    if isinstance(node, dict):
        if node.get("type") == "text":
            return node.get("text", "")
        if node.get("type") == "mention":
            return node.get("attrs", {}).get("text", "")
        return " ".join(filter(None, (_plain_text(child) for child in node.get("content", []))))
    return ""


def updates_since(key, since):
    """What changed after `since` (a Jira time), apart from status.

    Returns {"comments": [(who, "new" or "edited", text)], "fields": [(who, [field names])]}.
    text is None for a restricted comment (limited to a role or group, or an
    internal Jira Service Management note), so it's never copied into Slack,
    where more people may see it.
    """
    since = _when(since)
    comments = []
    for comment in _get(f"issue/{key}/comment", orderBy="-created", maxResults=50)["comments"]:
        if _when(comment["created"]) > since:
            kind = "new"
        elif _when(comment["updated"]) > since:
            kind = "edited"
        else:
            continue
        restricted = bool(comment.get("visibility")) or comment.get("jsdPublic") is False
        text = None if restricted else _plain_text(comment["body"]).strip()
        comments.append((comment["author"]["displayName"], kind, text))
    comments.reverse()  # oldest first

    fields = []
    for entry in _recent_changelog(key):
        if _when(entry["created"]) <= since:
            continue
        names = [item["field"] for item in entry["items"]
                 if item["field"].casefold() not in QUIET_FIELDS and item.get("fieldId", "").casefold() not in QUIET_FIELDS]
        if names:
            fields.append((entry["author"]["displayName"], list(dict.fromkeys(names))))
    return {"comments": comments, "fields": fields}
