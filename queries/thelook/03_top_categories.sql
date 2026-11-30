-- Top 10 product categories by revenue in the last full month, vs. the month before.
WITH monthly AS (
  SELECT p.category,
         DATE_TRUNC(DATE(oi.created_at), MONTH) AS month,
         SUM(oi.sale_price) AS revenue
  FROM `bigquery-public-data.thelook_ecommerce.order_items` AS oi
  JOIN `bigquery-public-data.thelook_ecommerce.products` AS p ON p.id = oi.product_id
  WHERE oi.status NOT IN ('Cancelled', 'Returned')
    AND DATE(oi.created_at) >= DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 2 MONTH)
    AND DATE(oi.created_at) < DATE_TRUNC(CURRENT_DATE(), MONTH)
  GROUP BY 1, 2
)
SELECT category,
       FORMAT_DATE('%b %Y', DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 1 MONTH)) AS last_month,
       FORMAT_DATE('%b %Y', DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 2 MONTH)) AS prior_month,
       ROUND(SUM(IF(month = DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 1 MONTH), revenue, 0)), 2) AS last_month_revenue,
       ROUND(SUM(IF(month = DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 2 MONTH), revenue, 0)), 2) AS prior_month_revenue,
       ROUND(SAFE_DIVIDE(
         SUM(IF(month = DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 1 MONTH), revenue, 0)),
         SUM(IF(month = DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 2 MONTH), revenue, 0))) * 100 - 100, 1) AS pct_change
FROM monthly
GROUP BY category
ORDER BY last_month_revenue DESC
LIMIT 10;
