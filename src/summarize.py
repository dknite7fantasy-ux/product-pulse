"""Stage 2: send every query's results to Claude and get one executive summary back."""
import json

from src.claude import call_claude, text_of

SYSTEM_PROMPT = """You are a product analyst writing a business review for busy executives.
You'll get the results of several SQL queries as JSON, keyed by query name. The data is
synthetic, from a fictional shopping app, and is fixed: it covers May 1 to October 31, 2026.
October is a complete month, and is the latest one.

Write these parts in order, as plain text with simple "-" bullets and no markdown:
1. A one-line headline with the overall result and the biggest risk, if there is one.
2. Performance: sessions, orders, conversion, revenue and AOV, October vs. September.
3. Countries: the most important revenue changes.
4. Funnel: the most important change, or say it was steady.
5. Payments: compare overall and country failure rates. If one hotspot is much worse than the
   rest, name its exact country, platform, app version and payment method. Give its failed and
   total attempts, main error, never-paid checkouts and value at risk. Mention a related
   release or support tickets if the data shows them.
6. Recommended next step: one or two specific actions, and which team should take them.
7. Last line: "Note: synthetic demo data, May 1 - Oct 31, 2026."

Rules:
- Copy numbers from the results. Don't calculate new ones or estimate.
- Include the date range with payment results, and counts with failure rates.
- Never-paid value is "at risk", not lost. Not all of it was caused by the problem.
- A release that happened around the same time is a likely cause, not a proven one.
- Say when a group is small. Don't invent causes the data doesn't show.
- For 'biggest' or 'largest', say whether you mean dollars or percent.
- Checkouts and attempts are not customers, so don't call them customers.
- Keep it under 350 words."""


def summarize(results):
    """Return Claude's written summary of `results` ({query_name: rows}) as a string."""
    # default=str turns dates/decimals into strings so they're JSON-safe.
    data = json.dumps(results, default=str, indent=1)
    body = call_claude(
        SYSTEM_PROMPT,
        [{"role": "user", "content": f"Here are the query results:\n\n{data}"}],
        effort="medium",
        max_tokens=8000,
    )
    summary = text_of(body)
    # Stop here rather than send a cut-off or empty report.
    if body.get("stop_reason") == "max_tokens" or not summary:
        raise RuntimeError(f"Incomplete summary (stop_reason: {body.get('stop_reason')})")
    return summary
