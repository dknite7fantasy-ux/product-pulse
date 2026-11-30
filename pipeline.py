"""Product Pulse: query -> summarize -> Slack -> email.

Run with:  python pipeline.py

Every stage checks its own credentials first and skips (instead of crashing)
if they aren't set yet, so you can fill in .env one service at a time.

Every .sql file in queries/ is run (in filename order), so adding a metric is
just adding a file.
"""
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import config

QUERIES_DIR = Path(__file__).parent / "queries"


def skip(stage, missing):
    print(f"[skip] {stage}: set {missing} in .env to enable")


def run_details(started, sent):
    """When this report was scheduled, started and sent, and what started it (GitHub only)."""
    event = os.getenv("GITHUB_EVENT_NAME", "")
    if not event:
        return ""
    lines = []
    if event == "schedule" and os.getenv("SCHEDULED_FOR"):
        lines.append(f"Scheduled to send: {os.environ['SCHEDULED_FOR']}")
    lines.append(f"Actually sent: {sent:%A, %B %d, %Y at %I:%M:%S %p %Z}")
    lines.append(f"Run started: {started:%A, %B %d, %Y at %I:%M:%S %p %Z}")
    lines.append("Started by: " + ("GitHub's scheduler (automatic)" if event == "schedule" else f"manual or other trigger ({event})"))
    return "\n".join(lines) + "\n\n"


def wait_to_send():
    """On a scheduled run with SEND_AT set, wait until that time. Don't wait if it has passed."""
    send_at = os.getenv("SEND_AT", "")
    if not send_at or os.getenv("GITHUB_EVENT_NAME") != "schedule":
        return
    target = datetime.fromisoformat(send_at)
    print(f"\nReport is ready. Holding it until {send_at}")
    while (seconds := (target - datetime.now(timezone.utc)).total_seconds()) > 0:
        time.sleep(min(seconds, 30))


def main():
    # REPORT_TZ is set on GitHub, which otherwise uses UTC. Locally, use this computer's time zone.
    tz = ZoneInfo(os.environ["REPORT_TZ"]) if os.getenv("REPORT_TZ") else None
    started = datetime.now(tz).astimezone(tz)
    # --- Stage 1: BigQuery ---
    print("== 1. Query (BigQuery) ==")
    if not config.has_bigquery():
        skip("query", "GCP_PROJECT_ID and GCP_SA_JSON")
        print("Nothing to summarize or deliver without data. Stopping.")
        return

    from src.bigquery_client import run_query

    results = {}
    for sql_file in sorted(QUERIES_DIR.glob("*.sql")):
        try:
            rows = run_query(sql_file.read_text())
        except Exception as e:
            # One broken query shouldn't sink the whole report.
            print(f"[error] {sql_file.name}: {e}")
            continue
        results[sql_file.stem] = rows
        print(f"{sql_file.name}: {len(rows)} rows")
        for row in rows:
            print("  ", row)

    if not results:
        print("No queries succeeded. Stopping.")
        return

    # --- Stage 2: Claude ---
    print("\n== 2. Summarize (Claude) ==")
    if config.has_anthropic():
        from src.summarize import summarize

        summary = summarize(results)
        print(summary)
    else:
        skip("summarize", "ANTHROPIC_API_KEY")
        # Fall back to the raw rows so delivery stages still have something to send.
        summary = "Raw metrics (no AI summary yet):\n" + "\n".join(
            f"{name}: {rows}" for name, rows in results.items()
        )

    wait_to_send()
    sent = datetime.now(tz).astimezone(tz)
    summary = run_details(started, sent) + summary  # shown in both Slack and the email
    subject = f"Product Pulse: {sent:%b %d, %Y}"
    message = f"*{subject}*\n\n{summary}\n\n_Questions? Reply in this thread and mention @productanalyst._"

    # --- Stage 3: Slack ---
    print("\n== 3. Deliver (Slack) ==")
    if config.has_slack():
        from src.deliver import post_to_slack

        post_to_slack(message)
        print("Posted to Slack.")
    else:
        skip("Slack", "SLACK_WEBHOOK_URL")

    # --- Stage 4: Email ---
    print("\n== 4. Deliver (Email via Resend) ==")
    if config.has_resend():
        from src.deliver import send_email

        email_id = send_email(subject, summary)
        print(f"Email sent to {config.RESEND_TO} (id: {email_id}).")
    else:
        skip("email", "RESEND_API_KEY and RESEND_TO")

    print("\nDone.")


if __name__ == "__main__":
    main()
