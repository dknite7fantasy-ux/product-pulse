"""Stage 1: run SQL in BigQuery and return plain Python rows."""
from google.cloud import bigquery

import config


def run_query(sql):
    """Run `sql` and return a list of dicts, e.g. [{"month": date, "orders": 123}, ...]."""
    client = bigquery.Client.from_service_account_json(
        config.service_account_key_path(),
        project=config.GCP_PROJECT_ID,  # the project billed for the query (sandbox = free)
    )
    result = client.query(sql).result()  # .result() waits for the job to finish
    return [dict(row.items()) for row in result]
