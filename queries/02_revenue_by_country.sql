-- Completed-order revenue by country: latest month in the data vs. the month before.
WITH latest AS (
  SELECT DATE_TRUNC(MAX(DATE(order_time)), MONTH) AS month
  FROM `product-pulse-515923.product_demo.orders`
),
revenue AS (
  SELECT c.country_name AS country,
         SUM(IF(DATE_TRUNC(DATE(o.order_time), MONTH) = l.month, o.net_revenue_usd, 0)) AS latest,
         SUM(IF(DATE_TRUNC(DATE(o.order_time), MONTH) = DATE_SUB(l.month, INTERVAL 1 MONTH), o.net_revenue_usd, 0)) AS prior
  FROM `product-pulse-515923.product_demo.orders` AS o
  JOIN `product-pulse-515923.product_demo.countries` AS c USING (country_code)
  CROSS JOIN latest AS l
  WHERE o.status = 'completed'
  GROUP BY country
)
SELECT country,
       FORMAT_DATE('%b %Y', l.month) AS latest_month,
       ROUND(latest, 2) AS latest_month_revenue_usd,
       ROUND(prior, 2) AS prior_month_revenue_usd,
       ROUND(latest - prior, 2) AS change_usd,
       ROUND(100 * SAFE_DIVIDE(latest - prior, prior), 1) AS change_pct
FROM revenue
CROSS JOIN latest AS l
ORDER BY latest_month_revenue_usd DESC;
