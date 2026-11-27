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

## GitHub Actions

Add every variable above as a repository secret (Settings > Secrets and variables >
Actions > New repository secret) using the same names. For `GCP_SA_JSON`, paste the
raw JSON with no surrounding quotes. Then go to Actions > Product Pulse > Run workflow.

## Project layout

```
config.py                  loads .env, writes the SA key to a temp file for BigQuery
queries/metrics.sql        the SQL that gets run
src/bigquery_client.py     run_query(sql) -> list[dict]
src/summarize.py           summarize(rows) -> text, via the Claude API
src/deliver.py             post_to_slack(text), send_email(subject, text)
pipeline.py                runs the 4 stages in order
.github/workflows/pipeline.yml   weekly + manual schedule
```
