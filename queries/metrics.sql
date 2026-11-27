-- Placeholder metric: order volume and unique customers for the 6 most recent months.
-- Source: Google's public "theLook" fake e-commerce dataset (free to query).
SELECT DATE_TRUNC(DATE(created_at), MONTH) AS month,
       COUNT(*) AS orders,
       COUNT(DISTINCT user_id) AS customers
FROM `bigquery-public-data.thelook_ecommerce.orders`
GROUP BY month
ORDER BY month DESC
LIMIT 6;
