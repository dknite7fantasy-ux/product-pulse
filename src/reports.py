"""Fixed, tested reports the Slack bot can call as tools.

Free-form SQL (run_sql in ask.py) is great for one-off questions, but common
requests like "tell me about this customer" deserve a vetted query that always
returns the same shape. To add a new report: write a function here, then add
an entry to REPORT_TOOLS describing it, and Claude will start using it.

Queries use BigQuery *query parameters* (@name) instead of pasting user text
into the SQL, which prevents SQL injection.
"""
from google.cloud import bigquery

from src.bigquery_client import run_query

DATASET = "bigquery-public-data.thelook_ecommerce"


def find_customers(name):
    """Customers whose name matches `name` (case-insensitive, partial). Max 10."""
    sql = f"""
        SELECT u.id AS customer_id,
               CONCAT(u.first_name, ' ', u.last_name) AS name,
               u.city, u.state, u.country,
               DATE(u.created_at) AS signed_up,
               COUNT(DISTINCT o.order_id) AS orders
        FROM `{DATASET}.users` AS u
        LEFT JOIN `{DATASET}.orders` AS o ON o.user_id = u.id
        WHERE LOWER(CONCAT(u.first_name, ' ', u.last_name)) LIKE CONCAT('%', LOWER(@name), '%')
        GROUP BY 1, 2, 3, 4, 5, 6
        ORDER BY orders DESC, customer_id
        LIMIT 10"""
    return run_query(sql, params=[bigquery.ScalarQueryParameter("name", "STRING", name.strip())])


def customer_profile(customer_id):
    """Everything useful about one customer: who they are, what they buy, how it went."""
    params = [bigquery.ScalarQueryParameter("id", "INT64", int(customer_id))]

    # Deliberately excludes email, street address, postal code and coordinates.
    who = run_query(f"""
        SELECT id AS customer_id, CONCAT(first_name, ' ', last_name) AS name,
               age, gender, city, state, country, traffic_source,
               DATE(created_at) AS signed_up
        FROM `{DATASET}.users` WHERE id = @id""", params=params)
    if not who:
        return {"error": f"No customer with id {customer_id}"}

    spend = run_query(f"""
        SELECT COUNT(DISTINCT order_id) AS orders,
               COUNT(*) AS items,
               ROUND(SUM(IF(status NOT IN ('Cancelled', 'Returned'), sale_price, 0)), 2) AS lifetime_revenue,
               COUNTIF(status = 'Returned') AS returned_items,
               COUNTIF(status = 'Cancelled') AS cancelled_items,
               -- Dates come from orders (not order_items) to match recent_orders below.
               (SELECT DATE(MIN(created_at)) FROM `{DATASET}.orders` WHERE user_id = @id) AS first_order,
               (SELECT DATE(MAX(created_at)) FROM `{DATASET}.orders` WHERE user_id = @id) AS last_order
        FROM `{DATASET}.order_items` WHERE user_id = @id""", params=params)

    categories = run_query(f"""
        SELECT p.category, COUNT(*) AS items, ROUND(SUM(oi.sale_price), 2) AS spend
        FROM `{DATASET}.order_items` AS oi
        JOIN `{DATASET}.products` AS p ON p.id = oi.product_id
        WHERE oi.user_id = @id
        GROUP BY 1 ORDER BY spend DESC LIMIT 3""", params=params)

    recent_orders = run_query(f"""
        SELECT o.order_id, DATE(o.created_at) AS date, o.status, o.num_of_item AS items,
               ROUND(SUM(oi.sale_price), 2) AS total
        FROM `{DATASET}.orders` AS o
        JOIN `{DATASET}.order_items` AS oi ON oi.order_id = o.order_id
        WHERE o.user_id = @id
        GROUP BY 1, 2, 3, 4 ORDER BY date DESC LIMIT 5""", params=params)

    return {
        "customer": who[0],
        "spend": spend[0],
        "top_categories": categories,
        "recent_orders": recent_orders,
    }


# What Claude sees: one tool per report. `run` maps tool input -> Python call.
REPORT_TOOLS = {
    "find_customers": {
        "run": lambda inp: find_customers(inp["name"]),
        "definition": {
            "name": "find_customers",
            "description": (
                "Search customers by full or partial name. Returns up to 10 matches with "
                "customer_id, location and order count. Names are not unique, so use this "
                "first when the user gives a name, then call customer_profile."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "e.g. 'Jamie Perez'"}},
                "required": ["name"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
    "customer_profile": {
        "run": lambda inp: customer_profile(inp["customer_id"]),
        "definition": {
            "name": "customer_profile",
            "description": (
                "Standard customer report for one customer_id: demographics, signup source, "
                "lifetime orders and revenue, returns/cancellations, top categories, and the "
                "5 most recent orders."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"customer_id": {"type": "integer"}},
                "required": ["customer_id"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
}
