"""Answer free-form questions by letting Claude write and run its own SQL.

This is a tool-use loop: we give Claude tools (run_sql, search_fields and the
fixed reports), Claude decides which to call, we run them and hand back the
results, and repeat until Claude has enough to answer.

The list of tables comes from src/catalog.py, which reads whatever datasets are
in BQ_DATASETS, so the bot isn't tied to one dataset.
"""
import json
import re
from datetime import date

import config
from src import catalog
from src.bigquery_client import run_query
from src.claude import call_claude, text_of
from src.reports import REPORT_TOOLS

MAX_TOOL_ROUNDS = 8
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
}

SYSTEM_PROMPT_TEMPLATE = """You are Product Pulse, a product analyst bot answering questions in Slack.

Tables you can query (BigQuery; always write table names fully-qualified in backticks):
{catalog}

Dataset notes:
{notes}

How to work:
- If the conversation already contains the numbers needed, you may answer from them directly.
- If you're not sure which table holds a field (or the user asks where a field lives), call search_fields first.
- Questions about a specific thelook customer/client: use find_customers (by name) then customer_profile (by id). If several customers match a name, list them briefly and ask which one. A customer id given directly can go straight to customer_profile.
- Otherwise call run_sql (BigQuery Standard SQL). Aggregate in SQL; don't pull raw rows.
- For projections (e.g. annualized rates), state the method and assumptions in one line, and prefer full months over a partial current month.
- Customer names, city/state and purchase history may be shown. Never show emails, street addresses, postal codes, coordinates or IP addresses.

Reply format (Slack): a direct answer first, then up to 4 short bullets using "•". Use *single asterisks* for bold. No headings, no tables, under 150 words (a customer profile or field search may use up to 8 bullets)."""

_system_prompt = None
_prompt_built_from = None  # catalog.loaded_at the prompt was built from


def _get_system_prompt():
    """Build the prompt from the live catalog, rebuilding whenever the catalog reloads."""
    global _system_prompt, _prompt_built_from
    overview = catalog.schema_overview()  # reloads the catalog first if it's stale
    if _system_prompt is None or _prompt_built_from != catalog.loaded_at:
        notes = "\n".join(
            f"- {ds}: {DATASET_NOTES[ds]}" for ds in config.BQ_DATASETS if ds in DATASET_NOTES
        ) or "- (none)"
        _system_prompt = SYSTEM_PROMPT_TEMPLATE.format(catalog=overview, notes=notes)
        _prompt_built_from = catalog.loaded_at
    return _system_prompt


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
    payload = {"row_count": len(rows), "rows": rows[:MAX_ROWS_RETURNED]}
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

# SQL run so far in each Slack thread, so tickets can attach their evidence.
THREAD_SQL = {}


def _run_tool(name, tool_input, session):
    """Dispatch one tool call from Claude; return (json_string, is_error)."""
    if name == "run_sql":
        print(f"[ask] running SQL:\n{tool_input.get('sql', '')}\n")
        content, is_error = _run_sql_safely(tool_input.get("sql", ""))
        if not is_error:
            session["sql"].append(tool_input["sql"])
        return content, is_error
    if name == "search_fields":
        print(f"[ask] searching fields for {tool_input.get('term')!r}")
        return json.dumps(catalog.search_fields(tool_input.get("term", ""))), False
    if name == "draft_jira_ticket":
        print(f"[ask] drafted ticket: {tool_input.get('summary')}")
        session["draft"] = {"summary": tool_input["summary"], "description": tool_input["description"]}
        return json.dumps({"status": "Draft shown to the user with Create/Cancel buttons."}), False
    if name in REPORT_TOOLS:
        print(f"[ask] running report {name}({tool_input})")
        try:
            return json.dumps(REPORT_TOOLS[name]["run"](tool_input), default=str), False
        except Exception as e:
            return json.dumps({"error": str(e)[:1500]}), True
    return json.dumps({"error": f"Unknown tool {name}"}), True


def answer_question(question, context="", thread_key=None):
    """Answer `question` (using `context`, the earlier messages, if given).

    Returns (answer_text, draft) where draft is None or a ticket the user can
    approve: {"summary", "description", "sql"}.
    """
    prompt = f"Today is {date.today():%Y-%m-%d}.\n\n"
    if context:
        prompt += f"Earlier messages in this conversation:\n<context>\n{context}\n</context>\n\n"
    prompt += f"Question: {question}"
    messages = [{"role": "user", "content": prompt}]

    tools = [RUN_SQL_TOOL, SEARCH_FIELDS_TOOL] + [r["definition"] for r in REPORT_TOOLS.values()]
    system = _get_system_prompt()
    if config.has_jira():
        tools.append(DRAFT_TICKET_TOOL)
        system += (
            "\n\nTickets: if the user asks to open/file/create a ticket, call draft_jira_ticket based on "
            "the conversation (run queries first if you need numbers). Then reply in one line that the "
            "draft is below for review. Don't claim the ticket was created."
        )

    sql_log = THREAD_SQL.setdefault(thread_key, []) if thread_key else []
    session = {"sql": sql_log, "draft": None}

    def _result(text):
        draft = session["draft"]
        if draft:
            draft = {**draft, "sql": list(sql_log[-5:])}  # the latest queries are the evidence
        return text, draft

    for _ in range(MAX_TOOL_ROUNDS):
        body = call_claude(system, messages, tools=tools, effort="medium", max_tokens=8000)
        # Send Claude's full reply back unchanged (including any thinking blocks).
        messages.append({"role": "assistant", "content": body["content"]})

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
