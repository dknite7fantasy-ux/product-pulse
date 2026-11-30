-- Share of sessions that reach each step, for the latest two months in the data.
WITH latest AS (
  SELECT DATE_TRUNC(MAX(DATE(event_time)), MONTH) AS month
  FROM `product-pulse-515923.product_demo.events`
),
steps AS (
  SELECT DATE_TRUNC(DATE(event_time), MONTH) AS month, session_id,
         LOGICAL_OR(event_name = 'view_item') AS viewed,
         LOGICAL_OR(event_name = 'add_to_cart') AS carted,
         LOGICAL_OR(event_name = 'checkout_start') AS started_checkout,
         LOGICAL_OR(event_name = 'payment_attempt') AS tried_to_pay,
         LOGICAL_OR(event_name = 'purchase') AS purchased
  FROM `product-pulse-515923.product_demo.events`
  GROUP BY month, session_id
)
SELECT steps.month,
       COUNT(*) AS sessions,
       ROUND(100 * COUNTIF(viewed) / COUNT(*), 1) AS viewed_item_pct_of_sessions,
       ROUND(100 * COUNTIF(carted) / COUNTIF(viewed), 1) AS view_to_cart_pct,
       ROUND(100 * COUNTIF(started_checkout) / COUNTIF(carted), 1) AS cart_to_checkout_pct,
       ROUND(100 * COUNTIF(tried_to_pay) / COUNTIF(started_checkout), 1) AS checkout_to_payment_attempt_pct,
       ROUND(100 * COUNTIF(purchased) / COUNTIF(tried_to_pay), 1) AS payment_attempt_to_purchase_pct
FROM steps
CROSS JOIN latest AS l
WHERE steps.month >= DATE_SUB(l.month, INTERVAL 1 MONTH)
GROUP BY steps.month
ORDER BY steps.month DESC;
