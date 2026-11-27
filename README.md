# Product Pulse

An automated product-analytics pipeline:

```
BigQuery (SQL) ──► Claude (exec summary) ──► Slack
                                         └─► Email (Resend)
```

It runs on a weekly schedule via GitHub Actions. Each stage skips itself if its
credentials are missing, so you can add one service at a time.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python pipeline.py
```

## Credentials

All config lives in `.env` (gitignored). `.env.example` is the blank template.

| Variable | Stage | Where to get it |
|---|---|---|
| `GCP_PROJECT_ID` | 1 | Google Cloud console project picker |
| `GCP_SA_JSON` | 1 | IAM & Admin > Service Accounts > Keys > Add key (JSON) |
| `ANTHROPIC_API_KEY` | 2 | platform.claude.com/settings/keys |
| `ANTHROPIC_MODEL` | 2 | defaults to `claude-haiku-5-5` |
| `SLACK_WEBHOOK_URL` | 3 | api.slack.com/apps > your app > Incoming Webhooks |
| `RESEND_API_KEY` | 4 | resend.com > API Keys |
| `RESEND_FROM` | 4 | `onboarding@resend.dev` until you verify a domain |
| `RESEND_TO` | 4 | recipient email(s), comma-separated |

To put the service-account key on one line for `.env`:

```bash
python3 -c "import json,sys; print(json.dumps(json.load(open(sys.argv[1]))))" ~/Downloads/YOUR-KEY.json
```

Paste the output as `GCP_SA_JSON='...'` (single quotes), then delete the downloaded file.

## Adding a metric

Drop a new `.sql` file in `queries/`. Every file there runs each week (in filename
order) and goes into the same Claude summary. No Python changes needed.

## Slack Q&A bot

`bot.py` lets you @mention Product Pulse in Slack and ask follow-up questions
("for the above, what's the annualized revenue run rate?"). It reads the thread for
context, and Claude writes and runs its own read-only SQL (max 5 GB scanned per
query) to answer.

```bash
python bot.py    # leave running; Ctrl+C to stop
```

**Which data it can see:** `BQ_DATASETS` in `.env` (comma-separated
`project.dataset`). At startup the bot reads every table and column in those
datasets (`src/catalog.py`). The table list reloads by itself every 10 minutes,
when a field search finds nothing, or when you say `@productanalyst refresh`, so
new tables in a listed dataset show up without a restart. Changing
`BQ_DATASETS` itself still needs a restart, since `.env` is read at startup. You can also ask "which tables have a ___ field?", which uses
the `search_fields` tool. Queries outside the listed datasets are refused. For
datasets in your own project, give the service account the **BigQuery Data
Viewer** role. To explain business rules the column names can't, add a line to
`DATASET_NOTES` in `src/ask.py`.

For common requests the bot uses fixed, tested reports in `src/reports.py`
instead of writing SQL. Today that's `find_customers` (search by name) and
`customer_profile` (one customer's history: "what's the info on client Jamie
Perez?"). Add a report by writing a function there and registering it in
`REPORT_TOOLS`. Emails, street addresses and coordinates are never returned.

**Jira tickets:** in a thread, say `@productanalyst open a Jira ticket for this`.
Claude drafts the ticket (finding, numbers, next steps) and the bot shows it with
**Create in Jira** / **Cancel** buttons. Nothing is created until a person clicks
Create. The ticket automatically includes the SQL from the thread and a link back
to Slack (`src/jira.py`). It needs `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`
and `JIRA_PROJECT_KEY` in `.env`, plus **Interactivity** turned on in the Slack app.

**Status updates back in Slack:** while `bot.py` runs, it checks Jira every
60 seconds (`src/jira_watch.py`). When a bot-created ticket changes status (To Do →
In Progress → Done), it replies in the Slack thread the ticket came from, which it
finds from the Slack link in the ticket. Last-seen statuses are kept in
`.pulse_state.json` (gitignored), so moves made while the bot was off get posted
when it starts again.

It uses Slack Socket Mode, so it runs from your laptop with no public server. It
needs `SLACK_BOT_TOKEN` (xoxb-) and `SLACK_APP_TOKEN` (xapp-) in `.env`. The weekly
GitHub Actions run doesn't need these.

## GitHub Actions

Add every variable above as a repository secret (Settings > Secrets and variables >
Actions > New repository secret) using the same names. For `GCP_SA_JSON`, paste the
raw JSON with no surrounding quotes. Then go to Actions > Product Pulse > Run workflow.

## Project layout

```
config.py                  loads .env, writes the SA key to a temp file for BigQuery
queries/*.sql              the metrics: every file here runs each week
src/bigquery_client.py     run_query(sql) -> list[dict]
src/claude.py              call_claude(...): shared Claude API helper
src/summarize.py           summarize(results) -> weekly report text
src/ask.py                 answer_question(q, context): Claude + run_sql tool loop
src/catalog.py             discovers tables/columns in BQ_DATASETS; search_fields(term)
src/reports.py             fixed reports: find_customers, customer_profile
src/jira.py                create_issue(...): Jira ticket with SQL + Slack link
src/jira_watch.py          posts ticket status changes back into their Slack thread
src/deliver.py             post_to_slack(text), send_email(subject, text)
pipeline.py                runs the 4 stages in order
bot.py                     Slack Q&A bot (Socket Mode)
.github/workflows/pipeline.yml   weekly + manual schedule
```
