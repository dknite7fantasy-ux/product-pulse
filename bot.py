"""Product Pulse Slack bot: @mention it with a question and it answers in a thread.

Run with:  python bot.py   (leave it running; Ctrl+C to stop)

Uses Slack "Socket Mode": the bot opens a connection *out* to Slack, so it
works from your laptop with no public server or URL.
"""
import re
import ssl

import certifi
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk import WebClient

import config
from src import catalog
from src.ask import _get_system_prompt, answer_question

REFRESH_WORDS = {"refresh", "reload", "restart"}

if not (config.has_slack_bot() and config.has_bigquery() and config.has_anthropic()):
    raise SystemExit(
        "bot.py needs SLACK_BOT_TOKEN, SLACK_APP_TOKEN, GCP_PROJECT_ID, GCP_SA_JSON "
        "and ANTHROPIC_API_KEY set in .env"
    )

# Use certifi's trusted certificates (the same ones `requests` uses). Python from
# python.org on macOS ships without any, which makes HTTPS to Slack fail.
ssl_context = ssl.create_default_context(cafile=certifi.where())
app = App(client=WebClient(token=config.SLACK_BOT_TOKEN, ssl=ssl_context))


def _conversation_context(client, event):
    """Collect the messages a question refers to ("the above").

    In a thread: every earlier message in that thread (e.g. the weekly report).
    Not in a thread: the last few messages in the channel before the question.
    """
    if event.get("thread_ts"):
        resp = client.conversations_replies(channel=event["channel"], ts=event["thread_ts"], limit=50)
        messages = [m for m in resp["messages"] if m["ts"] != event["ts"]]
    else:
        resp = client.conversations_history(channel=event["channel"], latest=event["ts"], limit=5)
        messages = list(reversed(resp["messages"]))  # history comes newest-first
    return "\n\n---\n\n".join(m.get("text", "") for m in messages if m.get("text"))


@app.event("app_mention")
def handle_mention(event, client):
    question = re.sub(r"<@[A-Z0-9]+>", "", event["text"]).strip()
    thread_ts = event.get("thread_ts") or event["ts"]  # always reply in a thread
    print(f"[bot] question: {question}")

    placeholder = client.chat_postMessage(
        channel=event["channel"], thread_ts=thread_ts, text=":hourglass_flowing_sand: Looking into it…"
    )
    try:
        if not question:
            answer = "Ask me anything about the store's data, e.g. _what's the annualized revenue run rate?_"
        elif question.lower().strip(" .!?") in REFRESH_WORDS:
            counts = catalog.refresh()
            answer = ":arrows_counterclockwise: Reloaded the table list:\n" + "\n".join(
                f"• `{ds}`: {n} tables" for ds, n in counts.items()
            )
        else:
            answer = answer_question(question, _conversation_context(client, event))
    except Exception as e:
        answer = f":warning: Something went wrong: {e}"
    client.chat_update(channel=event["channel"], ts=placeholder["ts"], text=answer)


if __name__ == "__main__":
    _get_system_prompt()  # discover tables now so dataset problems show up at startup
    print("Product Pulse bot is running. @mention it in Slack. Ctrl+C to stop.")
    SocketModeHandler(app, config.SLACK_APP_TOKEN).start()
