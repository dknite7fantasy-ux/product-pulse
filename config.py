"""Loads every setting from .env (locally) or the environment (GitHub Actions).

Each stage asks config whether its credentials are present, so a missing
value means "skip this stage" instead of a crash.
"""
import atexit
import json
import os
import tempfile
from urllib.parse import urlparse

from dotenv import load_dotenv

# Read .env if it exists. In GitHub Actions there is no .env; the values come
# from repository secrets mapped to environment variables instead.
load_dotenv()


def _get(name, default=""):
    return os.getenv(name, default).strip()


# --- BigQuery ---
GCP_PROJECT_ID = _get("GCP_PROJECT_ID")
GCP_SA_JSON = _get("GCP_SA_JSON")
# Datasets the Slack bot may see and query, comma-separated "project.dataset".
BQ_DATASETS = [
    d.strip()
    for d in (_get("BQ_DATASETS") or "bigquery-public-data.thelook_ecommerce").split(",")
    if d.strip()
]

# --- Claude ---
ANTHROPIC_API_KEY = _get("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = _get("ANTHROPIC_MODEL") or "claude-haiku-5-5"

# --- Slack ---
SLACK_WEBHOOK_URL = _get("SLACK_WEBHOOK_URL")
# Only needed by bot.py (the Q&A bot), not by the weekly pipeline.
SLACK_BOT_TOKEN = _get("SLACK_BOT_TOKEN")
SLACK_APP_TOKEN = _get("SLACK_APP_TOKEN")

# --- Jira (bot.py only: "open a ticket for this") ---
# Keep only https://yoursite.atlassian.net, even if a full board/ticket link was pasted.
_jira_url = urlparse(_get("JIRA_BASE_URL"))
JIRA_BASE_URL = f"{_jira_url.scheme}://{_jira_url.netloc}" if _jira_url.netloc else ""
JIRA_EMAIL = _get("JIRA_EMAIL")
JIRA_API_TOKEN = _get("JIRA_API_TOKEN")
JIRA_PROJECT_KEY = _get("JIRA_PROJECT_KEY")
JIRA_ISSUE_TYPE = _get("JIRA_ISSUE_TYPE") or "Task"

# --- Resend ---
RESEND_API_KEY = _get("RESEND_API_KEY")
RESEND_FROM = _get("RESEND_FROM") or "onboarding@resend.dev"
RESEND_TO = _get("RESEND_TO")


def has_bigquery():
    return bool(GCP_PROJECT_ID and GCP_SA_JSON)


def has_anthropic():
    return bool(ANTHROPIC_API_KEY)


def has_slack():
    return bool(SLACK_WEBHOOK_URL)


def has_slack_bot():
    return bool(SLACK_BOT_TOKEN and SLACK_APP_TOKEN)


def has_jira():
    return bool(JIRA_BASE_URL and JIRA_EMAIL and JIRA_API_TOKEN and JIRA_PROJECT_KEY)


def has_resend():
    return bool(RESEND_API_KEY and RESEND_TO)


_sa_key_path = None


def service_account_key_path():
    """Write GCP_SA_JSON to a private temp file and return its path.

    The BigQuery client wants a key *file*, but we only store the key in
    .env / GitHub Secrets. The temp file is readable only by you and is
    deleted when the program exits.
    """
    global _sa_key_path
    if _sa_key_path:
        return _sa_key_path

    try:
        info = json.loads(GCP_SA_JSON)
    except json.JSONDecodeError as e:
        raise SystemExit(
            f"GCP_SA_JSON is not valid JSON ({e}). Paste the whole key file on "
            "one line, wrapped in single quotes."
        )

    fd, path = tempfile.mkstemp(prefix="gcp-sa-", suffix=".json")  # mode 0600
    with os.fdopen(fd, "w") as f:
        json.dump(info, f)
    atexit.register(lambda: os.path.exists(path) and os.remove(path))
    _sa_key_path = path
    return path
