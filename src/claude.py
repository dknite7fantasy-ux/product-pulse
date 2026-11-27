"""Shared helper for calling the Claude Messages API with plain `requests`."""
import requests

import config

API_URL = "https://api.anthropic.com/v1/messages"


def call_claude(system, messages, tools=None, effort="low", max_tokens=4000):
    """POST one request to Claude and return the parsed JSON response body."""
    payload = {
        "model": config.ANTHROPIC_MODEL,
        "max_tokens": max_tokens,
        "output_config": {"effort": effort},
        "system": system,
        "messages": messages,
    }
    if tools:
        payload["tools"] = tools

    response = requests.post(
        API_URL,
        headers={
            "x-api-key": config.ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json=payload,
        timeout=180,
    )
    if not response.ok:
        raise RuntimeError(f"Claude API error {response.status_code}: {response.text}")

    body = response.json()
    if body.get("stop_reason") == "refusal":
        raise RuntimeError(f"Claude declined the request: {body.get('stop_details')}")
    return body


def text_of(body):
    """Join the "text" blocks of a response (skipping any "thinking" blocks)."""
    return "".join(b["text"] for b in body["content"] if b["type"] == "text").strip()
