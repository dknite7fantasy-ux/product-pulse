"""Stage 2: send every query's results to Claude and get one executive summary back."""
import json

from src.claude import call_claude, text_of

SYSTEM_PROMPT = (
    "You are a product analyst writing a weekly business review for busy executives. "
    "You'll get the results of several SQL queries as JSON, keyed by query name. "
    "Write: a one-line headline, then one short section per area (orders & customers, "
    "revenue & AOV, categories, funnel, returns), 1-3 bullets each with concrete numbers "
    "and month-over-month changes, then 'Watch:' with the 1-2 things most worth "
    "investigating. The most recent month is partial, so compare it carefully or use "
    "full months. Plain text with simple '-' bullets, no markdown headings, under 300 words."
)


def summarize(results):
    """Return Claude's written summary of `results` ({query_name: rows}) as a string."""
    # default=str turns dates/decimals into strings so they're JSON-safe.
    data = json.dumps(results, default=str, indent=1)
    body = call_claude(
        SYSTEM_PROMPT,
        [{"role": "user", "content": f"Here are this week's metrics:\n\n{data}"}],
    )
    return text_of(body)
