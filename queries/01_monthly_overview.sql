-- Sessions, orders, conversion and revenue by month. All months are complete.
-- change_* columns compare each month with the month before it.
WITH monthly_sessions AS (
  SELECT DATE_TRUNC(DATE(session_start), MONTH) AS month, COUNT(*) AS sessions
  FROM `product-pulse-515923.product_demo.sessions`
  GROUP BY month
),
monthly_orders AS (
  SELECT DATE_TRUNC(DATE(order_time), MONTH) AS month,
         COUNT(*) AS orders,
         COUNTIF(status = 'completed') AS completed_orders,
         SUM(IF(status = 'completed', net_revenue_usd, 0)) AS revenue
  FROM `product-pulse-515923.product_demo.orders`
  GROUP BY month
)
SELECT month, sessions, orders,
       ROUND(100 * orders / sessions, 2) AS conversion_pct,
       ROUND(revenue, 2) AS completed_revenue_usd,
       ROUND(revenue / completed_orders, 2) AS completed_aov_usd,
       ROUND(100 * (orders / LAG(orders) OVER w - 1), 1) AS change_orders_pct,
       ROUND(100 * (revenue / LAG(revenue) OVER w - 1), 1) AS change_revenue_pct
FROM monthly_sessions
JOIN monthly_orders USING (month)
WINDOW w AS (ORDER BY month)
ORDER BY month DESC;
