-- Payment support tickets by country: latest month in the data vs. the month before.
-- Includes countries whose count is zero.
WITH latest AS (
  SELECT DATE_TRUNC(MAX(DATE(session_start)), MONTH) AS month
  FROM `product-pulse-515923.product_demo.sessions`
)
SELECT c.country_name AS country,
       FORMAT_DATE('%b %Y', l.month) AS latest_month,
       COUNTIF(DATE_TRUNC(DATE(t.created_at), MONTH) = l.month) AS latest_month_tickets,
       COUNTIF(DATE_TRUNC(DATE(t.created_at), MONTH) = DATE_SUB(l.month, INTERVAL 1 MONTH)) AS prior_month_tickets
FROM `product-pulse-515923.product_demo.countries` AS c
CROSS JOIN latest AS l
LEFT JOIN `product-pulse-515923.product_demo.support_tickets` AS t
  ON t.country_code = c.country_code AND t.category = 'payment'
GROUP BY country, l.month
ORDER BY latest_month_tickets DESC, country;
