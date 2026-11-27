"""Answer free-form questions by letting Claude write and run its own SQL.

This is a tool-use loop: we give Claude a `run_sql` tool, Claude decides what
query to run, we run it in BigQuery and hand back the rows, and repeat until
Claude has enough to answer.
"""
import json
import re
from datetime import date

from src.bigquery_client import run_query
from src.claude import call_claude, text_of
from src.reports import REPORT_TOOLS

MAX_TOOL_ROUNDS = 6
MAX_ROWS_RETURNED = 200

SCHEMA = """Dataset: `bigquery-public-data.thelook_ecommerce` (a fictional online clothing store; new rows are added daily, so the current month is partial).
- orders(order_id, user_id, status, gender, created_at, returned_at, shipped_at, delivered_at, num_of_item)
- order_items(id, order_id, user_id, product_id, inventory_item_id, status, created_at, shipped_at, delivered_at, returned_at, sale_price)
- products(id, cost, category, name, brand, retail_price, department, sku, distribution_center_id)
- users(id, first_name, last_name, email, age, gender, state, street_address, postal_code, city, country, latitude, longitude, traffic_source, created_at)
- events(id, user_id, sequence_number, session_id, created_at, ip_address, city, state, postal_code, browser, traffic_source, uri, event_type)
  event_type values: home, department, product, cart, purchase, cancel
- inventory_items(id, product_id, created_at, sold_at, cost, product_category, product_name, product_brand, product_retail_price, product_department, product_sku, product_distribution_center_id)
- distribution_centers(id, name, latitude, longitude)
status values (orders & order_items): Processing, Shipped, Complete, Cancelled, Returned
Revenue convention: SUM(order_items.sale_price) excluding Cancelled and Returned items."""

SYSTEM_PROMPT = f"""You are Product Pulse, a product analyst bot answering questions in Slack.

{SCHEMA}

How to work:
- If the conversation already contains the numbers needed, you may answer from them directly.
- Questions about a specific customer/client: use find_customers (by name) then customer_profile (by id). If several customers match a name, list them briefly and ask which one. A customer id given directly can go straight to customer_profile.
- Otherwise call run_sql (BigQuery Standard SQL, fully-qualified table names). Aggregate in SQL; don't pull raw rows.
- For projections (e.g. annualized rates), state the method and assumptions in one line, and prefer full months over the partial current month.
- Customer names, city/state and purchase history may be shown. Never show emails, street addresses, postal codes, coordinates or IP addresses.

Reply format (Slack): a direct answer first, then up to 4 short bullets using "•". Use *single asterisks* for bold. No headings, no tables, under 150 words (a customer profile may use up to 8 bullets)."""

# Columns run_sql may not select. The fixed reports already leave these out.
BLOCKED_COLUMNS = re.compile(r"(?i)\b(email|street_address|ip_address|latitude|longitude|user_geom)\b")

RUN_SQL_TOOL = {
    "name": "run_sql",
    "description": (
        "Run one read-only BigQuery Standard SQL query (SELECT or WITH only) against the "
        "thelook_ecommerce dataset. Returns up to 200 rows as JSON, or an error message."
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


def _run_sql_safely(sql):
    """Run Claude's SQL with guardrails; return a JSON string for the tool result."""
    cleaned = sql.strip().rstrip(";")
    if not re.match(r"(?is)^\s*(select|with)\b", cleaned) or ";" in cleaned:
        return json.dumps({"error": "Only a single SELECT or WITH query is allowed."}), True
    if BLOCKED_COLUMNS.search(cleaned):
        return json.dumps({"error": "Personal contact/location columns are not allowed."}), True
    try:
        rows = run_query(cleaned, max_gb=5)
    except Exception as e:  # BigQuery syntax errors etc. go back to Claude to fix
        return json.dumps({"error": str(e)[:1500]}), True
    payload = {"row_count": len(rows), "rows": rows[:MAX_ROWS_RETURNED]}
    return json.dumps(payload, default=str), False


def _run_tool(name, tool_input):
    """Dispatch one tool call from Claude; return (json_string, is_error)."""
    if name == "run_sql":
        print(f"[ask] running SQL:\n{tool_input.get('sql', '')}\n")
        return _run_sql_safely(tool_input.get("sql", ""))
    if name in REPORT_TOOLS:
        print(f"[ask] running report {name}({tool_input})")
        try:
            return json.dumps(REPORT_TOOLS[name]["run"](tool_input), default=str), False
        except Exception as e:
            return json.dumps({"error": str(e)[:1500]}), True
    return json.dumps({"error": f"Unknown tool {name}"}), True


def answer_question(question, context=""):
    """Return a Slack-ready answer to `question`, using `context` (earlier messages) if given."""
    prompt = f"Today is {date.today():%Y-%m-%d}.\n\n"
    if context:
        prompt += f"Earlier messages in this conversation:\n<context>\n{context}\n</context>\n\n"
    prompt += f"Question: {question}"
    messages = [{"role": "user", "content": prompt}]
    tools = [RUN_SQL_TOOL] + [r["definition"] for r in REPORT_TOOLS.values()]

    for _ in range(MAX_TOOL_ROUNDS):
        body = call_claude(SYSTEM_PROMPT, messages, tools=tools, effort="medium", max_tokens=8000)
        # Send Claude's full reply back unchanged (including any thinking blocks).
        messages.append({"role": "assistant", "content": body["content"]})

        if body["stop_reason"] != "tool_use":
            return text_of(body) or "Sorry, I couldn't come up with an answer."

        results = []
        for block in body["content"]:
            if block["type"] == "tool_use":
                content, is_error = _run_tool(block["name"], block["input"])
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block["id"],
                    "content": content,
                    "is_error": is_error,
                })
        messages.append({"role": "user", "content": results})

    return "Sorry, that question needed too many queries. Try asking something more specific."
