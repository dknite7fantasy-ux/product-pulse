"""Product Pulse: query -> summarize -> Slack -> email.

Run with:  python pipeline.py

Every stage checks its own credentials first and skips (instead of crashing)
if they aren't set yet, so you can fill in .env one service at a time.
"""
from datetime import date
from pathlib import Path

import config

SQL_FILE = Path(__file__).parent / "queries" / "metrics.sql"


def skip(stage, missing):
    print(f"[skip] {stage}: set {missing} in .env to enable")


def main():
    # --- Stage 1: BigQuery ---
    print("== 1. Query (BigQuery) ==")
    if not config.has_bigquery():
        skip("query", "GCP_PROJECT_ID and GCP_SA_JSON")
        print("Nothing to summarize or deliver without data. Stopping.")
        return

    from src.bigquery_client import run_query

    rows = run_query(SQL_FILE.read_text())
    print(f"Got {len(rows)} rows:")
    for row in rows:
        print("  ", row)

    # --- Stage 2: Claude ---
    print("\n== 2. Summarize (Claude) ==")
    if config.has_anthropic():
        from src.summarize import summarize

        summary = summarize(rows)
        print(summary)
    else:
        skip("summarize", "ANTHROPIC_API_KEY")
        # Fall back to the raw rows so delivery stages still have something to send.
        summary = "Raw metrics (no AI summary yet):\n" + "\n".join(str(r) for r in rows)

    subject = f"Product Pulse: {date.today():%b %d, %Y}"
    message = f"{subject}\n\n{summary}"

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
