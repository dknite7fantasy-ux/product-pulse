"""Create Jira tickets from the Slack bot (Jira Cloud REST API v3).

The bot never creates a ticket on its own: Claude drafts one, a person clicks
"Create in Jira" in Slack, and only then does create_issue() run.
"""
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
