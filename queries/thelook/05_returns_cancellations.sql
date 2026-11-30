-- Share of ordered items that were cancelled or returned, per month.
SELECT DATE_TRUNC(DATE(created_at), MONTH) AS month,
       COUNT(*) AS items,
       ROUND(COUNTIF(status = 'Cancelled') / COUNT(*) * 100, 1) AS cancelled_pct,
       ROUND(COUNTIF(status = 'Returned') / COUNT(*) * 100, 1) AS returned_pct
FROM `bigquery-public-data.thelook_ecommerce.order_items`
WHERE DATE(created_at) >= DATE_SUB(DATE_TRUNC(CURRENT_DATE(), MONTH), INTERVAL 5 MONTH)
GROUP BY month
ORDER BY month DESC;
