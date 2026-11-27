"""Stages 3 and 4: deliver the summary to Slack and by email (Resend)."""
import requests

import config


def post_to_slack(text):
    """Post `text` to the channel tied to the incoming webhook."""
    response = requests.post(config.SLACK_WEBHOOK_URL, json={"text": text}, timeout=30)
    if not response.ok:
        raise RuntimeError(f"Slack error {response.status_code}: {response.text}")


def send_email(subject, text):
    """Send a plain-text email through Resend. Returns Resend's email id."""
    # RESEND_TO may hold several addresses separated by commas.
    recipients = [addr.strip() for addr in config.RESEND_TO.split(",") if addr.strip()]
    response = requests.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {config.RESEND_API_KEY}"},
        json={
            "from": config.RESEND_FROM,
            "to": recipients,
            "subject": subject,
            "text": text,
        },
        timeout=30,
    )
    if not response.ok:
        raise RuntimeError(f"Resend error {response.status_code}: {response.text}")
    return response.json().get("id")
