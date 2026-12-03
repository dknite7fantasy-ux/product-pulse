"""Product Pulse Slack bot: @mention it with a question and it answers in a thread.

Run with:  python bot.py   (leave it running; Ctrl+C to stop)

Uses Slack "Socket Mode": the bot opens a connection *out* to Slack, so it
works from your laptop with no public server or URL.
"""
import re
import ssl
import uuid

import certifi
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk import WebClient

import config
from src import catalog
from src import jira, jira_watch
from src.ask import THREAD_LOG, _get_system_prompt, answer_question

REFRESH_WORDS = {"refresh", "reload", "restart"}
SHOW_SQL_WORDS = {"show sql", "show me the sql", "show the sql"}

# Ticket drafts and status changes waiting for someone to click a button, keyed
# by a random id. Kept in memory, so ones from before a bot restart can't be used.
PENDING_TICKETS = {}
PENDING_MOVES = {}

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

    In a thread: every earlier message in that thread (e.g. an earlier answer).
    Not in a thread: the last few messages in the channel before the question.
    """
    if event.get("thread_ts"):
        resp = client.conversations_replies(channel=event["channel"], ts=event["thread_ts"], limit=50)
        messages = [m for m in resp["messages"] if m["ts"] != event["ts"]]
    else:
        resp = client.conversations_history(channel=event["channel"], latest=event["ts"], limit=5)
        messages = list(reversed(resp["messages"]))  # history comes newest-first
    return "\n\n---\n\n".join(m.get("text", "") for m in messages if m.get("text"))


def _show_sql(thread_ts):
    """The newest SQL used in this thread, as much as fits in one Slack message."""
    log = THREAD_LOG.get(thread_ts, [])
    if not log:
        return "I don't have any SQL for this thread. Ask a data question here first (restarting the bot clears the SQL)."
    blocks, size = [], 0
    for query in reversed(log):
        # Slack needs &, < and > escaped, even inside code blocks.
        sql = query["sql"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if blocks and size + len(sql) > 3300:
            break
        if len(sql) > 3300:
            sql = sql[:3300] + "\n-- cut off: the full SQL is in the bot's terminal"
        blocks.append(f"```{sql}```")
        size += len(sql)
    return f"*SQL used in this thread* (showing {len(blocks)} of {len(log)}, newest first)\n" + "\n".join(blocks)


@app.event("app_mention")
def handle_mention(event, client):
    question = re.sub(r"<@[A-Z0-9]+>", "", event["text"]).strip()
    thread_ts = event.get("thread_ts") or event["ts"]  # always reply in a thread
    print(f"[bot] question: {question}")

    placeholder = client.chat_postMessage(
        channel=event["channel"], thread_ts=thread_ts, text=":hourglass_flowing_sand: Looking into it…"
    )
    actions = []
    try:
        if not question:
            answer = "Ask me anything about the store's data, e.g. _what's the annualized revenue run rate?_"
        elif question.lower().strip(" .!?") in REFRESH_WORDS:
            counts = catalog.refresh()
            answer = ":arrows_counterclockwise: Reloaded the table list:\n" + "\n".join(
                f"• `{ds}`: {n} tables" for ds, n in counts.items()
            )
        elif question.lower().strip(" .!?") in SHOW_SQL_WORDS:
            answer = _show_sql(thread_ts)
        else:
            refined = []
            answer, actions = answer_question(
                question, _conversation_context(client, event), thread_key=thread_ts, on_refined=refined.append,
            )
            if refined:
                answer = f":mag: *How I understood your question:* {refined[0]}\n\n{answer}"
    except Exception as e:
        answer = f":warning: Something went wrong: {e}"
    client.chat_update(channel=event["channel"], ts=placeholder["ts"], text=answer)

    for action in actions:
        if action["kind"] == "ticket":
            _post_ticket_draft(client, event, thread_ts, action)
        elif action["kind"] == "move":
            _post_move_request(client, event, thread_ts, action)


def _post_ticket_draft(client, event, thread_ts, draft):
    """Show a drafted Jira ticket with Create / Cancel buttons."""
    draft_id = uuid.uuid4().hex
    link = client.chat_getPermalink(channel=event["channel"], message_ts=thread_ts)["permalink"]
    PENDING_TICKETS[draft_id] = {**draft, "slack_link": link, "requester_id": event.get("user")}

    preview = f"*{draft['summary']}*\n\n{draft['description']}"
    if len(preview) > 2800:  # Slack's limit for one text block is 3000 characters
        preview = preview[:2800] + "…"
    sql_note = f"_{len(draft['sql'])} SQL quer{'y' if len(draft['sql']) == 1 else 'ies'} and a link to this thread will be attached._"
    client.chat_postMessage(
        channel=event["channel"],
        thread_ts=thread_ts,
        text=f"Draft Jira ticket: {draft['summary']}",  # fallback for notifications
        blocks=[
            {"type": "section", "text": {"type": "mrkdwn", "text": ":memo: *Draft Jira ticket*"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": preview}},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": sql_note}]},
            {"type": "actions", "elements": [
                {"type": "button", "action_id": "jira_create", "value": draft_id, "style": "primary",
                 "text": {"type": "plain_text", "text": "Create in Jira"}},
                {"type": "button", "action_id": "jira_cancel", "value": draft_id,
                 "text": {"type": "plain_text", "text": "Cancel"}},
            ]},
        ],
    )


def _post_move_request(client, event, thread_ts, move):
    """Ask for approval before moving a Jira ticket to another status."""
    move_id = uuid.uuid4().hex
    PENDING_MOVES[move_id] = move
    link = f"<{config.JIRA_BASE_URL}/browse/{move['key']}|{move['key']}>"
    summary = move["summary"][:300]
    client.chat_postMessage(
        channel=event["channel"],
        thread_ts=thread_ts,
        text=f"Move {move['key']} from {move['from']} to {move['to']}?",  # fallback for notifications
        blocks=[
            {"type": "section", "text": {"type": "mrkdwn", "text": ":twisted_rightwards_arrows: *Move Jira ticket?*"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": f"{link}: {summary}\n*{move['from']} → {move['to']}*"}},
            {"type": "actions", "elements": [
                {"type": "button", "action_id": "jira_move", "value": move_id, "style": "primary",
                 "text": {"type": "plain_text", "text": "Move"}},
                {"type": "button", "action_id": "jira_move_cancel", "value": move_id,
                 "text": {"type": "plain_text", "text": "Cancel"}},
            ]},
        ],
    )


def _finish_draft(client, body, message):
    """Replace the draft's buttons with a final status line."""
    client.chat_update(
        channel=body["channel"]["id"],
        ts=body["message"]["ts"],
        text=message,
        blocks=body["message"]["blocks"][:2] + [
            {"type": "context", "elements": [{"type": "mrkdwn", "text": message}]}
        ],
    )


@app.action("jira_create")
def handle_jira_create(ack, body, client):
    ack()  # tell Slack we got the click (must happen within 3 seconds)
    draft = PENDING_TICKETS.pop(body["actions"][0]["value"], None)
    clicker = f"<@{body['user']['id']}>"
    if not draft:
        _finish_draft(client, body, ":warning: This draft expired (the bot restarted). Ask again to redraft it.")
        return
    try:
        url = jira.create_issue(
            draft["summary"], draft["description"], draft["sql"],
            slack_link=draft["slack_link"], requester=body["user"].get("name", "a Slack user"),
        )
        key = url.rsplit("/", 1)[-1]
        # So its first change gets posted here, even if the ticket is deleted
        jira_watch.remember(key, thread=[body["channel"]["id"], body["message"].get("thread_ts")])
        _finish_draft(
            client, body,
            f":white_check_mark: Created by {clicker}: <{url}|{key}>. I'll post here when its status changes.",
        )
        print(f"[bot] created Jira ticket {url}")
    except Exception as e:
        PENDING_TICKETS[body["actions"][0]["value"]] = draft  # keep it so they can retry
        client.chat_postMessage(
            channel=body["channel"]["id"], thread_ts=body["message"].get("thread_ts"),
            text=f":warning: Couldn't create the ticket: {e}",
        )


@app.action("jira_cancel")
def handle_jira_cancel(ack, body, client):
    ack()
    PENDING_TICKETS.pop(body["actions"][0]["value"], None)
    _finish_draft(client, body, f":x: Cancelled by <@{body['user']['id']}>.")


@app.action("jira_move")
def handle_jira_move(ack, body, client):
    ack()
    move = PENDING_MOVES.pop(body["actions"][0]["value"], None)
    clicker = f"<@{body['user']['id']}>"
    if not move:
        _finish_draft(client, body, ":warning: This request was already used or has expired (for example, the bot restarted). Ask again to move the ticket.")
        return
    key = move["key"]
    link = f"<{config.JIRA_BASE_URL}/browse/{key}|{key}>"
    try:
        old_status, new_status, ticket_thread = jira_watch.move(key, move["to"])
    except LookupError as e:  # deleted, already moved, or that status isn't possible now
        _finish_draft(client, body, f":warning: Not moved. {e}")
        return
    except Exception as e:
        PENDING_MOVES[body["actions"][0]["value"]] = move  # keep it so they can retry
        client.chat_postMessage(
            channel=body["channel"]["id"], thread_ts=body["message"].get("thread_ts"),
            text=f":warning: Couldn't move the ticket: {e}",
        )
        return
    done = f":white_check_mark: {clicker} moved {link}: *{old_status} → {new_status}*."
    _finish_draft(client, body, done)
    here = [body["channel"]["id"], body["message"].get("thread_ts")]
    if ticket_thread and ticket_thread != here:  # also tell the thread the ticket came from
        client.chat_postMessage(channel=ticket_thread[0], thread_ts=ticket_thread[1], text=done)
    print(f"[bot] moved {key}: {old_status} -> {new_status}")


@app.action("jira_move_cancel")
def handle_jira_move_cancel(ack, body, client):
    ack()
    PENDING_MOVES.pop(body["actions"][0]["value"], None)
    _finish_draft(client, body, f":x: Cancelled by <@{body['user']['id']}>.")


if __name__ == "__main__":
    _get_system_prompt()  # discover tables now so dataset problems show up at startup
    if config.has_jira():
        jira_watch.start(app.client)
    print("Product Pulse bot is running. @mention it in Slack. Ctrl+C to stop.")
    SocketModeHandler(app, config.SLACK_APP_TOKEN).start()
