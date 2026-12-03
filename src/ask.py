"""Answer free-form questions by letting Claude write and run its own SQL.

This is a tool-use loop: we give Claude tools (run_sql, search_fields and the
fixed reports), Claude decides which to call, we run them and hand back the
results, and repeat until Claude has enough to answer.

Before that, refine_question() turns a casual question into a specific one. For
product_demo, the main metrics come from the tested SQL in src/metrics.py.

The list of tables comes from src/catalog.py, which reads whatever datasets are
in BQ_DATASETS, so the bot isn't tied to one dataset.
"""
import json
import re
from datetime import date

import config
from src import catalog, jira
from src.bigquery_client import run_query
from src.claude import call_claude, text_of
from src.metrics import DATASET as METRICS_DATASET, METRIC_TOOL, metric_report
from src.reports import REPORT_TOOLS

MAX_TOOL_ROUNDS = 10
MAX_ROWS_RETURNED = 200

# Business meaning the catalog can't discover from column names. Add a note
# here when you add a dataset whose columns need explaining.
DATASET_NOTES = {
    "bigquery-public-data.thelook_ecommerce": (
        "A fictional online clothing store; new rows are added daily, so the current month is partial. "
        "events.event_type values: home, department, product, cart, purchase, cancel. "
        "orders/order_items status values: Processing, Shipped, Complete, Cancelled, Returned. "
        "Revenue convention: SUM(order_items.sale_price) excluding Cancelled and Returned items."
    ),
    f"{config.GCP_PROJECT_ID}.product_demo": (
        "Synthetic data for a fictional shopping app. It is fixed and covers 2026-05-01 to 2026-10-31 (UTC), all "
        "full months. Treat 2026-10-31 as today: 'last month' or 'latest month' means October 2026. "
        "Join on session_id, user_id and country_code; countries has names and regions, users has state and city. "
        "events.event_name funnel order: session_start, view_item, add_to_cart, checkout_start, payment_attempt, purchase. "
        "payment_attempts has one row per try (status: succeeded, failed), and a checkout can have several tries. "
        "app_version is 'web' for web sessions; campaign_id is NULL when there was no campaign. "
        "Values are case-sensitive. platform: android, ios, web. app_version: 5.1.0, 5.2.0, 5.3.0, 5.4.0, web. "
        "payment_method: card, paypal, apple_google_pay, pix, upi. channel: organic, paid_search, paid_social, "
        "referral, crm. country_code: US, CA, BR, MX, GB, DE, FR, IN, JP, AU. orders.status: completed, refunded. "
        "orders.category: Home, Fashion, Beauty, Electronics, Sports. "
        "support_tickets.category: payment, delivery, account, product, returns. "
        "Definitions: conversion rate = orders / sessions (count all orders, including refunded); "
        "payment failure rate = failed attempts / all attempts; checkout payment success = distinct sessions "
        "with a succeeded attempt / distinct sessions with any attempt; revenue = SUM(orders.net_revenue_usd) "
        "where status = 'completed'. Give counts with rates and say when a group is small."
    ),
}

# Datasets that don't update: use their last day as "today" instead of the real date.
FIXED_TODAY = {METRICS_DATASET: date(2026, 10, 31)}


def _today():
    if len(config.BQ_DATASETS) == 1:
        return FIXED_TODAY.get(config.BQ_DATASETS[0], date.today())
    return date.today()


METRICS_RULES = """
Extra rules for product_demo:
- For payment failure rate, unpaid checkouts, conversion, revenue or average order value, always use metric_report, even with filters. Never add up payment_attempts.amount_usd yourself, because retries would be counted more than once. Use run_sql only for what metric_report can't do, such as error codes, releases, funnel steps or support tickets.
- If a question is about a campaign or release and gives no dates, look up its dates first. Use the campaign's full run, or the release date to the end of the data.
- Give the overall total and rate for what was asked before any breakdown. Get it from its own metric_report call with no group_by.
- For "why", "where", "what's wrong" or "is this safe" questions, don't stop at separate breakdowns:
  1. Compare the latest period with the one before to find which metric changed.
  2. Use metric_report with all the relevant fields in one group_by and min_sample_size 50. For payments, use country, platform, app_version and payment_method. For conversion, use country, platform, app_version and channel, then campaign.
  3. Compare the worst group with similar groups, changing one field at a time.
  4. Check app_releases and marketing_campaigns for matching dates. For payments, also check error codes and unpaid checkouts. If a release matches, start the final numbers on its release date.
  5. Name the exact group, with its failed and total counts, rate and dates. A matching date makes something a likely cause, not a proven one. If nothing stands out, say so.
- A total failure count includes every error code. Don't use the count for one error code as the total.
"""

REFINE_PROMPT = """You rewrite a product analyst's question so that it can be answered precisely with SQL. You do not answer it.

Today is {today}. Data available:
{catalog}

Notes:
{notes}

Reply with only the rewritten question, in 1-3 plain sentences (under 80 words). Make these clear:
- the metric, using the definition in the notes if there is one
- exact start and end dates. If the question is about a campaign or release and gives no period, don't pick a month: say to look up its dates, then use the campaign's full run, or the release date to the end of the data. For any other question with no period, use the latest full month, compared with the month before if that helps
- how to group the results, and any filters the user asked for
- for "why", "where", "what's wrong" or "is this safe" questions: ask for the exact combination of fields responsible, grouped together, with at least 50 records per group, and whether a release or campaign matches the timing

Rules:
- Keep the user's meaning. Use earlier messages only to work out what words like "that" or "it" refer to.
- Don't add breakdowns the user didn't ask for, except for the "why", "where", "what's wrong" and "is this safe" questions above.
- Never add findings, numbers, causes or filters that the user didn't ask for or refer to.
- If it's already specific, or it's a ticket request, a field search, a greeting or not about data, reply with exactly: SAME"""

# The fixed customer reports only know thelook's tables.
REPORTS_DATASET = "bigquery-public-data.thelook_ecommerce"
CUSTOMER_RULE = (
    "- Questions about a specific thelook customer/client: use find_customers (by name) then customer_profile (by id). "
    "If several customers match a name, list them briefly and ask which one. A customer id given directly can go "
    "straight to customer_profile.\n"
)


def _report_tools():
    return REPORT_TOOLS if REPORTS_DATASET in config.BQ_DATASETS else {}


def _use_metrics():
    return METRICS_DATASET in config.BQ_DATASETS


SYSTEM_PROMPT_TEMPLATE = """You are Product Pulse, a product analyst bot answering questions in Slack.

Tables you can query (BigQuery; always write table names fully-qualified in backticks):
{catalog}

Dataset notes:
{notes}

How to work:
- If the conversation already contains the numbers needed, you may answer from them directly.
- If you're not sure which table holds a field (or the user asks where a field lives), call search_fields first.
{customer_rule}- Otherwise call run_sql (BigQuery Standard SQL). Aggregate in SQL; don't pull raw rows.
- Calculate totals, differences, rates and percentages in SQL or with a tool, not yourself. Copy numbers exactly, and never state one that isn't in a result or the conversation.
- If results contradict an earlier message, trust the results and say so.
- If a result says rows were left out, don't treat it as complete.
- For projections (e.g. annualized rates), state the method and assumptions in one line, and prefer full months over a partial current month.
- Customer names, city/state and purchase history may be shown. Never show emails, street addresses, postal codes, coordinates or IP addresses.
{metrics_rules}
Reply format (Slack): a direct answer first, then up to 5 short bullets using "•". Include the dates used, and counts with rates. Use *single asterisks* for bold. No headings, no tables, under 200 words (a customer profile or field search may use up to 8 bullets)."""

_system_prompt = None
_prompt_built_from = None  # catalog.loaded_at the prompt was built from


def _dataset_notes():
    return "\n".join(f"- {ds}: {DATASET_NOTES[ds]}" for ds in config.BQ_DATASETS if ds in DATASET_NOTES) or "- (none)"


def _get_system_prompt():
    """Build the prompt from the live catalog, rebuilding whenever the catalog reloads."""
    global _system_prompt, _prompt_built_from
    overview = catalog.schema_overview()  # reloads the catalog first if it's stale
    if _system_prompt is None or _prompt_built_from != catalog.loaded_at:
        _system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
            catalog=overview, notes=_dataset_notes(), customer_rule=CUSTOMER_RULE if _report_tools() else "",
            metrics_rules=METRICS_RULES if _use_metrics() else "",
        )
        _prompt_built_from = catalog.loaded_at
    return _system_prompt


def refine_question(question, context=""):
    """Return a more specific version of `question`, or None to use it as it is."""
    system = REFINE_PROMPT.format(today=_today(), catalog=catalog.schema_overview(), notes=_dataset_notes())
    prompt = f"<earlier_messages>\n{context[-6000:]}\n</earlier_messages>\n\n" if context else ""
    prompt += f"<question>\n{question}\n</question>"
    try:
        body = call_claude(system, [{"role": "user", "content": prompt}], effort="low", max_tokens=3000)
    except Exception as e:  # the original question still works without this step
        print(f"[ask] couldn't refine the question: {str(e)[:200]}")
        return None
    refined = text_of(body)
    if body["stop_reason"] != "end_turn" or not refined or len(refined) > 900 or refined.strip(" .").upper() == "SAME":
        return None
    return refined


# Columns run_sql may not select. The fixed reports already leave these out.
BLOCKED_COLUMNS = re.compile(r"(?i)\b(email|street_address|ip_address|latitude|longitude|user_geom)\b")

RUN_SQL_TOOL = {
    "name": "run_sql",
    "description": (
        "Run one read-only BigQuery Standard SQL query (SELECT or WITH only) against the "
        "allowed datasets. Write every table as `project.dataset.table` in backticks. "
        "Returns up to 200 rows as JSON, or an error message."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "sql": {"type": "string", "description": "A single SELECT/WITH query."},
        },
        "required": ["sql"],
        "additionalProperties": False,
    },
    "strict": True,
}

SEARCH_FIELDS_TOOL = {
    "name": "search_fields",
    "description": (
        "Search every table in the allowed datasets for columns (or tables) whose name "
        "contains a term, e.g. 'revenue', 'traffic', 'date'. Returns table, column and type."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"term": {"type": "string", "description": "Part of a column or table name."}},
        "required": ["term"],
        "additionalProperties": False,
    },
    "strict": True,
}


def _outside_allowed_datasets(sql):
    """Return any backticked `project.dataset...` reference not in BQ_DATASETS."""
    bad = []
    for ref in re.findall(r"`([^`]+)`", sql):
        parts = ref.split(".")
        if len(parts) >= 3:
            dataset = f"{parts[0]}.{parts[1]}"
        elif len(parts) == 2:  # dataset.table defaults to your own project
            dataset = f"{config.GCP_PROJECT_ID}.{parts[0]}"
        else:
            continue  # a column or CTE name
        if dataset not in config.BQ_DATASETS:
            bad.append(ref)
    return bad


def _run_sql_safely(sql):
    """Run Claude's SQL with guardrails; return a JSON string for the tool result.

    These checks keep the bot on-task. The real security boundary is the service
    account, which can only read what you've granted it in Google Cloud.
    """
    cleaned = sql.strip().rstrip(";")
    if not re.match(r"(?is)^\s*(select|with)\b", cleaned) or ";" in cleaned:
        return json.dumps({"error": "Only a single SELECT or WITH query is allowed."}), True
    if BLOCKED_COLUMNS.search(cleaned):
        return json.dumps({"error": "Personal contact/location columns are not allowed."}), True
    outside = _outside_allowed_datasets(cleaned)
    if outside:
        return json.dumps({"error": f"Not an allowed dataset: {outside}. Allowed: {config.BQ_DATASETS}"}), True
    try:
        rows = run_query(cleaned, max_gb=5)
    except Exception as e:  # BigQuery syntax errors etc. go back to Claude to fix
        return json.dumps({"error": str(e)[:1500]}), True
    payload = {"row_count": len(rows), "rows_left_out": max(0, len(rows) - MAX_ROWS_RETURNED), "rows": rows[:MAX_ROWS_RETURNED]}
    return json.dumps(payload, default=str), False


DRAFT_TICKET_TOOL = {
    "name": "draft_jira_ticket",
    "description": (
        "Draft a Jira ticket when the user asks to open/file/create a ticket. This does NOT "
        "create it: the user reviews the draft in Slack and clicks Create. The SQL used in this "
        "thread and a link back to it are attached automatically."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "Ticket title, under 100 characters, stating the problem and key number."},
            "description": {
                "type": "string",
                "description": (
                    "Plain text, paragraphs separated by blank lines: what was found, the key "
                    "numbers (with time period), why it matters, and 2-3 suggested next steps."
                ),
            },
        },
        "required": ["summary", "description"],
        "additionalProperties": False,
    },
    "strict": True,
}

MOVE_TICKET_TOOL = {
    "name": "move_jira_ticket",
    "description": (
        "Ask to move an existing Jira ticket to another status, when the user asks (e.g. 'move PC-3 to Done', "
        "'mark it in progress'). This does NOT move it: the user confirms with a Move button in Slack. "
        "If the status isn't possible, the result lists the statuses the ticket can move to."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "key": {"type": "string", "description": "The ticket key, e.g. PC-3. Find it in the conversation."},
            "status": {"type": "string", "description": "The status to move it to, as the user said it, e.g. Done."},
        },
        "required": ["key", "status"],
        "additionalProperties": False,
    },
    "strict": True,
}
TICKET_KEY = re.compile(r"[A-Z][A-Z0-9_]*-\d+")


def _prepare_move(tool_input):
    """Check a requested status change. Returns (result for Claude, move or None)."""
    key, wanted = tool_input["key"].strip().upper(), tool_input["status"].strip()
    if not TICKET_KEY.fullmatch(key) or key.split("-")[0] != config.JIRA_PROJECT_KEY:
        return {"error": f"I can only move tickets in the {config.JIRA_PROJECT_KEY} project, like {config.JIRA_PROJECT_KEY}-1."}, None
    issue = jira.get_issue(key)
    if issue is None:
        return {"error": f"{key} wasn't found in Jira. It may have been deleted, or the bot may no longer have access."}, None
    current = issue["fields"]["status"]["name"]
    if current.casefold() == wanted.casefold():
        return {"error": f"{key} is already in {current}."}, None
    match = jira.find_status(key, wanted)
    if match is None:
        return {"error": f"{key} is in {current} and can't move to {wanted!r}.",
                "statuses_it_can_move_to": list(jira.status_options(key))}, None
    move = {"key": key, "summary": issue["fields"]["summary"], "from": current, "to": match[0]}
    return {"status": f"Confirmation to move {key} from {current} to {match[0]} shown with Move/Cancel buttons."}, move


# Successful queries in each Slack thread: [{"sql", "result"}]. Follow-up questions
# and Jira tickets use these. They're kept in memory, so a restart clears them.
THREAD_LOG = {}
MAX_LOGGED_QUERIES = 20
MAX_HISTORY_QUERIES = 8
MAX_HISTORY_CHARS = 3000  # per result
MAX_TICKET_QUERIES = 10


def _log_query(session, sql, result):
    session["log"][:] = [q for q in session["log"] if q["sql"] != sql]  # keep only the latest copy
    session["log"].append({"sql": sql, "result": result})
    del session["log"][:-MAX_LOGGED_QUERIES]


def _history(log):
    """The thread's recent SQL and results, as text for a follow-up question."""
    parts = []
    for query in log[-MAX_HISTORY_QUERIES:]:
        result = query["result"]
        if len(result) > MAX_HISTORY_CHARS:
            result = result[:MAX_HISTORY_CHARS] + " ...[cut off: run the query again if you need the rest]"
        parts.append(f"SQL:\n{query['sql']}\nResult:\n{result}")
    return "\n\n".join(parts)


def _run_tool(name, tool_input, session):
    """Dispatch one tool call from Claude; return (json_string, is_error)."""
    if name == "run_sql":
        print(f"[ask] running SQL:\n{tool_input.get('sql', '')}\n")
        content, is_error = _run_sql_safely(tool_input.get("sql", ""))
        if not is_error:
            _log_query(session, tool_input["sql"].strip(), content)
        return content, is_error
    if name == "metric_report" and _use_metrics():
        try:
            result, sql = metric_report(**tool_input)
        except Exception as e:  # e.g. an invalid option: send it back so Claude can fix it
            print(f"[ask] metric_report error: {str(e)[:200]}")
            return json.dumps({"error": str(e)[:1500]}), True
        print(f"[ask] running tested metric SQL:\n{sql}\n")
        content = json.dumps(result, default=str)
        _log_query(session, sql, content)
        return content, False
    if name == "search_fields":
        print(f"[ask] searching fields for {tool_input.get('term')!r}")
        return json.dumps(catalog.search_fields(tool_input.get("term", ""))), False
    if name == "draft_jira_ticket":
        print(f"[ask] drafted ticket: {tool_input.get('summary')}")
        session["draft"] = {"summary": tool_input["summary"], "description": tool_input["description"]}
        return json.dumps({"status": "Draft shown to the user with Create/Cancel buttons."}), False
    if name == "move_jira_ticket" and config.has_jira():
        print(f"[ask] requested move: {tool_input.get('key')} -> {tool_input.get('status')}")
        try:
            result, move = _prepare_move(tool_input)
        except Exception as e:  # e.g. Jira unreachable
            return json.dumps({"error": str(e)[:500]}), True
        if move:
            session["move"] = move
        return json.dumps(result), move is None
    if name in _report_tools():
        print(f"[ask] running report {name}({tool_input})")
        try:
            return json.dumps(REPORT_TOOLS[name]["run"](tool_input), default=str), False
        except Exception as e:
            return json.dumps({"error": str(e)[:1500]}), True
    return json.dumps({"error": f"Unknown tool {name}"}), True


def answer_question(question, context="", thread_key=None, on_refined=None):
    """Answer `question` (using `context`, the earlier messages, if given).

    If the question is made more specific first, on_refined(text) is called with
    the new version. It isn't included in the answer.

    Returns (answer_text, actions). actions lists what the user can approve with
    buttons: {"kind": "ticket", "summary", "description", "sql"} for a new Jira
    ticket, and {"kind": "move", "key", "summary", "from", "to"} for a status change.
    """
    log = THREAD_LOG.setdefault(thread_key, []) if thread_key else []
    session = {"log": log, "draft": None, "move": None}
    refined = refine_question(question, context)
    if refined:
        print(f"[ask] understood as: {refined}")
        if on_refined:
            on_refined(refined)

    prompt = f"Today is {_today():%Y-%m-%d}.\n\n"
    if log:
        prompt += f"Exact queries and results from earlier in this thread:\n<earlier_queries>\n{_history(log)}\n</earlier_queries>\n\n"
    if context:
        prompt += f"Earlier messages in this conversation:\n<context>\n{context}\n</context>\n\n"
    prompt += f"Question: {question}"
    if refined:
        prompt += f"\n\nMore specific version (if it conflicts with the question, follow the question): {refined}"
    messages = [{"role": "user", "content": prompt}]

    tools = [RUN_SQL_TOOL, SEARCH_FIELDS_TOOL] + [r["definition"] for r in _report_tools().values()]
    if _use_metrics():
        tools.append(METRIC_TOOL)
    system = _get_system_prompt()
    if config.has_jira():
        tools += [DRAFT_TICKET_TOOL, MOVE_TICKET_TOOL]
        system += (
            "\n\nTickets: if the user asks to open/file/create a ticket, call draft_jira_ticket based on "
            "the conversation (run queries first if you need numbers). Then reply in one line that the "
            "draft is below for review. Don't claim the ticket was created."
            "\nIf the user asks to move a ticket or change its status, call move_jira_ticket. If it works, reply in "
            "one line that a confirmation is below. Don't claim it was moved. If it fails, say why and list the "
            "statuses it can move to, if given. You can't delete tickets: say that a person can delete it in Jira."
        )

    def _result(text):
        actions = []
        if session["draft"]:  # the latest queries are the evidence
            actions.append({"kind": "ticket", **session["draft"], "sql": [q["sql"] for q in log[-MAX_TICKET_QUERIES:]]})
        if session["move"]:
            actions.append({"kind": "move", **session["move"]})
        return text, actions

    for _ in range(MAX_TOOL_ROUNDS):
        body = call_claude(system, messages, tools=tools, effort="medium", max_tokens=8000)
        # Send Claude's full reply back unchanged (including any thinking blocks).
        messages.append({"role": "assistant", "content": body["content"]})

        if body["stop_reason"] == "max_tokens":  # its last tool call could be incomplete, so don't run it
            session["draft"] = session["move"] = None
            warning = ":warning: This answer was cut off, so it may be incomplete. Try a narrower question."
            return _result(f"{text_of(body)}\n\n{warning}".strip())
        if body["stop_reason"] != "tool_use":
            return _result(text_of(body) or "Sorry, I couldn't come up with an answer.")

        results = []
        for block in body["content"]:
            if block["type"] == "tool_use":
                content, is_error = _run_tool(block["name"], block["input"], session)
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block["id"],
                    "content": content,
                    "is_error": is_error,
                })
        messages.append({"role": "user", "content": results})

    return _result("Sorry, that question needed too many queries. Try asking something more specific.")
