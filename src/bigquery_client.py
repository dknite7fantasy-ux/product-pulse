"""Stage 1: run SQL in BigQuery and return plain Python rows."""
from google.cloud import bigquery

import config

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = bigquery.Client.from_service_account_json(
            config.service_account_key_path(),
            project=config.GCP_PROJECT_ID,  # the project billed for the query (sandbox = free)
        )
    return _client


def run_query(sql, max_gb=None, params=None):
    """Run `sql` and return a list of dicts, e.g. [{"month": date, "orders": 123}, ...].

    `max_gb` caps how much data the query may scan; BigQuery refuses anything bigger.
    `params` is a list of bigquery.ScalarQueryParameter filling @placeholders in `sql`.
    """
    job_config = bigquery.QueryJobConfig(query_parameters=params or [])
    if max_gb:
        job_config.maximum_bytes_billed = int(max_gb * 1024**3)
    result = _get_client().query(sql, job_config=job_config).result()  # waits for the job
    return [dict(row.items()) for row in result]
