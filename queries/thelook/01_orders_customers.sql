-- Orders and unique customers per month, last 6 months (current month is partial).
SELECT DATE_TRUNC(DATE(created_at), MONTH) AS month,
       COUNT(*) AS orders,
       COUNT(DISTINCT user_id) AS customers
FROM `bigquery-public-data.thelook_ecommerce.orders`
WHERE DATE(created_at) >= DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 5 MONTH)
GROUP BY month
ORDER BY month DESC;
