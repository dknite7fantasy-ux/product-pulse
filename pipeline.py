"""Product Pulse: query -> summarize -> Slack -> email.

Run with:  python pipeline.py

Every stage checks its own credentials first and skips (instead of crashing)
if they aren't set yet, so you can fill in .env one service at a time.

Every .sql file in queries/ is run (in filename order), so adding a metric is
just adding a file.
"""
import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import config

QUERIES_DIR = Path(__file__).parent / "queries"


def skip(stage, missing):
    print(f"[skip] {stage}: set {missing} in .env to enable")


def run_details(started):
    """When this run was scheduled, when it started and what started it (GitHub only)."""
    event = os.getenv("GITHUB_EVENT_NAME", "")
    if not event:
        return ""
    lines = []
    if event == "schedule" and os.getenv("SCHEDULED_FOR"):
        lines.append(f"Scheduled for: {os.environ['SCHEDULED_FOR']}")
    lines.append(f"Actually started: {started:%A, %B %d, %Y at %I:%M:%S %p %Z}")
    lines.append("Started by: " + ("GitHub's scheduler (automatic)" if event == "schedule" else f"manual or other trigger ({event})"))
    return "\n".join(lines) + "\n\n"


def main():
    started = datetime.now(ZoneInfo(os.getenv("REPORT_TZ") or "UTC"))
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

    summary = run_details(started) + summary  # shown in both Slack and the email
    subject = f"Product Pulse: {date.today():%b %d, %Y}"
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
