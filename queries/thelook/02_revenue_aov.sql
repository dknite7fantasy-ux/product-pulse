-- Revenue, average order value (AOV), and gross margin per month.
-- Excludes cancelled and returned items so revenue reflects money actually kept.
SELECT DATE_TRUNC(DATE(oi.created_at), MONTH) AS month,
       ROUND(SUM(oi.sale_price), 2) AS revenue,
       COUNT(DISTINCT oi.order_id) AS orders_with_kept_items,
       ROUND(SUM(oi.sale_price) / COUNT(DISTINCT oi.order_id), 2) AS aov,
       ROUND(SAFE_DIVIDE(SUM(oi.sale_price - p.cost), SUM(oi.sale_price)) * 100, 1) AS gross_margin_pct
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS oi
JOIN `bigquery-public-data.thelook_ecommerce.products` AS p ON p.id = oi.product_id
WHERE oi.status NOT IN ('Cancelled', 'Returned')
  AND DATE(oi.created_at) >= DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 5 MONTH)
GROUP BY month
ORDER BY month DESC;
