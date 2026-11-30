"""Stage 3: deliver the summary to Slack."""
import requests

import config


def post_to_slack(text):
    """Post `text` to the channel tied to the incoming webhook."""
    response = requests.post(config.SLACK_WEBHOOK_URL, json={"text": text}, timeout=30)
    if not response.ok:
        raise RuntimeError(f"Slack error {response.status_code}: {response.text}")
