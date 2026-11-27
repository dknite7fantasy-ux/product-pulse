-- Website conversion funnel per month: of all sessions, how many viewed a product,
-- added to cart, and purchased.
WITH sessions AS (
  SELECT session_id,
         DATE_TRUNC(DATE(MIN(created_at)), MONTH) AS month,
         MAX(IF(event_type = 'product', 1, 0)) AS viewed_product,
         MAX(IF(event_type = 'cart', 1, 0)) AS added_to_cart,
         MAX(IF(event_type = 'purchase', 1, 0)) AS purchased
  FROM `bigquery-public-data.thelook_ecommerce.events`
  WHERE DATE(created_at) >= DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 5 MONTH)
  GROUP BY session_id
)
SELECT month,
       COUNT(*) AS sessions,
       SUM(viewed_product) AS product_view_sessions,
       SUM(added_to_cart) AS cart_sessions,
       SUM(purchased) AS purchase_sessions,
       ROUND(SAFE_DIVIDE(SUM(added_to_cart), SUM(viewed_product)) * 100, 1) AS view_to_cart_pct,
       ROUND(SAFE_DIVIDE(SUM(purchased), SUM(added_to_cart)) * 100, 1) AS cart_to_purchase_pct,
       ROUND(SAFE_DIVIDE(SUM(purchased), COUNT(*)) * 100, 1) AS overall_conversion_pct
FROM sessions
GROUP BY month
ORDER BY month DESC;
