"""Tested calculations for the product_demo dataset's main metrics.

Claude picks the options (metric, dates, groups, filters) and this file builds
the SQL, so each metric is always defined the same way. There are no stored
answers: every result comes from BigQuery.

To add a metric, add an entry to METRICS. `rows` is SQL that returns one row per
item counted, with the columns day, num (added up on top) and value.
"""
import re
from datetime import date

import config
from src.bigquery_client import run_query

DATASET = f"{config.GCP_PROJECT_ID}.product_demo"
MAX_GROUPS = 40

# Values go straight into the SQL so it can be read and re-run from a Jira
# ticket. Only these characters are allowed, so a value can't change the query.
SAFE_VALUE = re.compile(r"[A-Za-z0-9 _.\-()]{1,60}")

_PLACES = {
    "country": "c.country_name", "country_code": "t.country_code", "region": "c.region",
    "state": "u.state", "city": "u.city", "platform": "t.platform",
}
_JOINS = f"""
    JOIN `{DATASET}.countries` AS c ON c.country_code = t.country_code
    JOIN `{DATASET}.users` AS u ON u.user_id = t.user_id"""
_CAMPAIGN = "COALESCE({}.campaign_id, '(none)')"

METRICS = {
    "payment_failure_rate": {
        "definition": "failed payment attempts / all payment attempts (a checkout can have several attempts)",
        "names": ("failed_attempts", "attempts", "failure_rate_pct"), "kind": "pct",
        "fields": {**_PLACES, "app_version": "t.app_version", "payment_method": "t.payment_method"},
        "rows": ("DATE(t.attempt_time)", "IF(t.status = 'failed', 1, 0)", "0",
                 f"FROM `{DATASET}.payment_attempts` AS t{_JOINS}"),
    },
    "unpaid_checkout_rate": {
        "definition": "checkouts with at least one payment attempt but no successful one / all checkouts with a "
                      "payment attempt; each unpaid checkout's amount counts once (at risk, not proven lost)",
        "names": ("unpaid_checkouts", "checkouts", "unpaid_rate_pct"), "kind": "pct",
        "value_name": "unpaid_value_at_risk_usd",
        "fields": {**_PLACES, "app_version": "t.app_version", "payment_method": "t.payment_method"},
        "rows": ("t.day", "IF(t.paid, 0, 1)", "IF(t.paid, 0, t.amount_usd)", f"""FROM (
      SELECT session_id, user_id, country_code, platform, app_version, payment_method,
             MIN(DATE(attempt_time)) AS day, LOGICAL_OR(status = 'succeeded') AS paid, MAX(amount_usd) AS amount_usd
      FROM `{DATASET}.payment_attempts`
      GROUP BY session_id, user_id, country_code, platform, app_version, payment_method
    ) AS t{_JOINS}"""),
    },
    "conversion_rate": {
        "definition": "orders (including refunded ones) / sessions",
        "names": ("orders", "sessions", "conversion_rate_pct"), "kind": "pct",
        "fields": {**_PLACES, "app_version": "t.app_version", "channel": "t.channel",
                   "campaign": _CAMPAIGN.format("t")},
        "rows": ("DATE(t.session_start)", "IF(o.order_id IS NULL, 0, 1)", "0",
                 f"FROM `{DATASET}.sessions` AS t{_JOINS}\n"
                 f"    LEFT JOIN `{DATASET}.orders` AS o ON o.session_id = t.session_id"),
    },
    "revenue": {
        "definition": "net revenue from completed orders (refunded orders excluded); the average is revenue / completed orders",
        "names": ("revenue_usd", "completed_orders", "average_order_value_usd"), "kind": "usd",
        "fields": {**_PLACES, "payment_method": "t.payment_method", "category": "t.category",
                   "app_version": "s.app_version", "channel": "s.channel", "campaign": _CAMPAIGN.format("s")},
        "rows": ("DATE(t.order_time)", "t.net_revenue_usd", "0",
                 f"FROM `{DATASET}.orders` AS t{_JOINS}\n"
                 f"    JOIN `{DATASET}.sessions` AS s ON s.session_id = t.session_id",
                 "t.status = 'completed'"),
    },
}
ALL_FIELDS = sorted({field for metric in METRICS.values() for field in metric["fields"]}) + ["month"]


def _day(text, name):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a date like 2026-10-31, not {text!r}")


def build_sql(metric, start_date, end_date, compare_start_date="", compare_end_date="",
              group_by=(), filters=(), min_sample_size=0, sort_by="rate"):
    """Check every option and return the SQL for one metric report."""
    if metric not in METRICS:
        raise ValueError(f"Unknown metric {metric!r}. Use one of {list(METRICS)}")
    spec = METRICS[metric]
    num, den, rate = spec["names"]
    value_name = spec.get("value_name")
    day_sql, num_sql, value_sql, source, *conditions = spec["rows"]
    fields = {**spec["fields"], "month": f"FORMAT_DATE('%Y-%m', {day_sql})"}

    start, end = _day(start_date, "start_date"), _day(end_date, "end_date")
    if start > end:
        raise ValueError("start_date must not be after end_date")
    if bool(compare_start_date) != bool(compare_end_date):
        raise ValueError("Give both compare dates, or leave both empty")
    compare = None
    if compare_start_date:
        compare = _day(compare_start_date, "compare_start_date"), _day(compare_end_date, "compare_end_date")
        if compare[0] > compare[1]:
            raise ValueError("compare_start_date must not be after compare_end_date")
        if compare[1] >= start and compare[0] <= end:
            raise ValueError("The two periods must not overlap")

    group_by = list(dict.fromkeys(group_by))
    for field in group_by + [f["field"] for f in filters]:
        if field not in fields:
            raise ValueError(f"{metric} can't use {field!r}. Use one of {sorted(fields)}")
    if compare and "month" in group_by:
        raise ValueError("Don't group by month when comparing two periods")
    if sort_by not in ("rate", "numerator", "denominator", "change"):
        raise ValueError("sort_by must be rate, numerator, denominator or change")
    if sort_by == "change" and not compare:
        raise ValueError("sort_by change needs compare dates")

    for f in filters:
        values = f["values"]
        if f["operator"] not in ("is", "is_not") or not values:
            raise ValueError("Each filter needs operator is or is_not, and at least one value")
        for value in values:
            if not SAFE_VALUE.fullmatch(value):
                raise ValueError(f"Filter value not allowed: {value!r}")
        quoted = ", ".join(f"'{value.lower()}'" for value in values)
        conditions.append(f"LOWER({fields[f['field']]}) {'IN' if f['operator'] == 'is' else 'NOT IN'} ({quoted})")

    current = f"day BETWEEN '{start}' AND '{end}'"
    periods = [("", current)]
    date_filter = f"{day_sql} BETWEEN '{start}' AND '{end}'"
    if compare:
        prior = f"day BETWEEN '{compare[0]}' AND '{compare[1]}'"
        periods.append(("prior_", prior))
        date_filter = f"({date_filter} OR {day_sql} BETWEEN '{compare[0]}' AND '{compare[1]}')"
    conditions.insert(0, date_filter)

    dims = "".join(f"{fields[g]} AS {g}, " for g in group_by)
    scale = 100 if spec["kind"] == "pct" else 1
    sums, outputs = [], []
    for prefix, when in periods:
        sums += [f"SUM(IF({when}, num, 0)) AS {prefix}n", f"COUNTIF({when}) AS {prefix}d"]
        number = f"ROUND({prefix}n, 2)" if spec["kind"] == "usd" else f"{prefix}n"
        outputs += [f"{number} AS {prefix}{num}", f"{prefix}d AS {prefix}{den}",
                    f"ROUND({scale} * SAFE_DIVIDE({prefix}n, {prefix}d), 2) AS {prefix}{rate}"]
        if value_name:
            sums.append(f"SUM(IF({when}, value, 0)) AS {prefix}v")
            outputs.append(f"ROUND({prefix}v, 2) AS {prefix}{value_name}")
    change = "0"
    if compare and spec["kind"] == "pct":
        change = "100 * (SAFE_DIVIDE(n, d) - SAFE_DIVIDE(prior_n, prior_d))"
        outputs.append(f"ROUND({change}, 2) AS {rate.replace('_pct', '')}_change_points")
        outputs.append(f"n - prior_n AS {num}_change")
    elif compare:
        change = "n - prior_n"
        outputs += [f"ROUND({change}, 2) AS {num}_change", f"ROUND(100 * SAFE_DIVIDE(n - prior_n, prior_n), 2) AS {num}_change_pct"]

    group_clause = f"\n  GROUP BY {', '.join(group_by)}" if group_by else ""
    order = {"rate": "SAFE_DIVIDE(n, d)", "numerator": "n", "denominator": "d", "change": change}[sort_by]
    tie_break = "".join(f", {g}" for g in group_by)
    if group_by == ["month"]:
        order_clause = "ORDER BY month"
    else:
        order_clause = f"ORDER BY {order} DESC{tie_break}"
    minimum = max(int(min_sample_size), 1) if group_by else 0
    columns = ",\n       ".join([*group_by, *outputs])
    where = "\n      AND ".join(conditions)

    return f"""-- {metric}: {spec['definition']}
WITH item AS (
    SELECT {dims}{day_sql} AS day, {num_sql} AS num, {value_sql} AS value
    {source}
    WHERE {where}
),
totals AS (
  SELECT {"".join(g + ", " for g in group_by)}{", ".join(sums)}
  FROM item{group_clause}
)
SELECT {columns}
FROM totals
WHERE d >= {minimum}
{order_clause}
LIMIT {MAX_GROUPS + 1}"""


def metric_report(**options):
    """Run one metric report. Returns (result, sql)."""
    sql = build_sql(**options)
    rows = run_query(sql, max_gb=5)
    result = {
        "definition": METRICS[options["metric"]]["definition"],
        "min_sample_size": options.get("min_sample_size", 0) if options.get("group_by") else 0,
        "more_groups_not_shown": len(rows) > MAX_GROUPS,
        "rows": rows[:MAX_GROUPS],
    }
    if not rows or all(not row[METRICS[options["metric"]]["names"][1]] for row in rows):
        result["note"] = "No matching data. Check the dates, filter values and minimum sample size."
    return result, sql


METRIC_TOOL = {
    "name": "metric_report",
    "description": (
        "Tested calculations for product_demo. Use this instead of run_sql for payment failure rate, unpaid "
        "checkouts, conversion rate, revenue or average order value. All group_by fields are combined in one query. "
        "Give compare dates to get both periods and the change between them, already calculated. Dates include "
        "both the start and end day. "
        + " ".join(f"{name}: {spec['definition']}; fields: {', '.join(spec['fields'])}, month." for name, spec in METRICS.items())
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "metric": {"type": "string", "enum": list(METRICS)},
            "start_date": {"type": "string", "description": "YYYY-MM-DD"},
            "end_date": {"type": "string", "description": "YYYY-MM-DD"},
            "compare_start_date": {"type": "string", "description": "YYYY-MM-DD, or empty for no comparison"},
            "compare_end_date": {"type": "string", "description": "YYYY-MM-DD, or empty for no comparison"},
            "group_by": {"type": "array", "items": {"type": "string", "enum": ALL_FIELDS}, "description": "Empty for one overall total"},
            "filters": {
                "type": "array",
                "description": "Empty for no filters. All filters must match.",
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string", "enum": ALL_FIELDS},
                        "operator": {"type": "string", "enum": ["is", "is_not"]},
                        "values": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["field", "operator", "values"],
                    "additionalProperties": False,
                },
            },
            "min_sample_size": {
                "type": "integer",
                "description": "Leave out groups with fewer attempts, checkouts, sessions or orders than this in the main period. Use 0 to keep them all.",
            },
            "sort_by": {
                "type": "string", "enum": ["rate", "numerator", "denominator", "change"],
                "description": "Highest first. rate is the last calculated metric (average order value for revenue). "
                               "numerator is the first (failures, unpaid checkouts, orders or revenue).",
            },
        },
        "required": ["metric", "start_date", "end_date", "compare_start_date", "compare_end_date",
                     "group_by", "filters", "min_sample_size", "sort_by"],
        "additionalProperties": False,
    },
    "strict": True,
}
