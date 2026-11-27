"""Stage 2: send the query results to Claude and get an executive summary back."""
import json

import requests

import config

API_URL = "https://api.anthropic.com/v1/messages"

SYSTEM_PROMPT = (
    "You are a product analyst writing for busy executives. Given monthly metrics "
    "as JSON, write a short summary: a one-line headline, then 3-5 bullet points "
    "covering the trend, notable month-over-month changes (with percentages), and "
    "one thing worth investigating. Note that the most recent month may be partial. "
    "Plain text only, no markdown headings, under 150 words."
)


def summarize(rows):
    """Return Claude's written summary of `rows` (a list of dicts) as a string."""
    # default=str turns dates/decimals into strings so they're JSON-safe.
    data = json.dumps(rows, default=str, indent=2)

    response = requests.post(
        API_URL,
        headers={
            "x-api-key": config.ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": config.ANTHROPIC_MODEL,
            "max_tokens": 4000,
            # A short summary doesn't need deep reasoning; low effort keeps it fast and cheap.
            "output_config": {"effort": "low"},
            "system": SYSTEM_PROMPT,
            "messages": [
                {"role": "user", "content": f"Here are this period's metrics:\n\n{data}"}
            ],
        },
        timeout=120,
    )
    if not response.ok:
        raise RuntimeError(f"Claude API error {response.status_code}: {response.text}")

    body = response.json()
    if body.get("stop_reason") == "refusal":
        raise RuntimeError(f"Claude declined the request: {body.get('stop_details')}")

    # The reply is a list of content blocks. The model may also return "thinking"
    # blocks, so keep only the "text" ones.
    return "".join(b["text"] for b in body["content"] if b["type"] == "text").strip()
