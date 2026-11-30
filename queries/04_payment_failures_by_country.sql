-- Failed payment attempts / all attempts: last 20 days of data vs. the 20 days before.
WITH bounds AS (
  SELECT MAX(DATE(attempt_time)) AS last_day
  FROM `product-pulse-515923.product_demo.payment_attempts`
),
labelled AS (
  SELECT c.country_name, p.status,
         DATE(p.attempt_time) > DATE_SUB(b.last_day, INTERVAL 20 DAY) AS is_recent
  FROM `product-pulse-515923.product_demo.payment_attempts` AS p
  JOIN `product-pulse-515923.product_demo.countries` AS c USING (country_code)
  CROSS JOIN bounds AS b
  WHERE DATE(p.attempt_time) > DATE_SUB(b.last_day, INTERVAL 40 DAY)
),
counts AS (
  SELECT COALESCE(country_name, 'ALL COUNTRIES') AS country,
         COUNTIF(NOT is_recent AND status = 'failed') AS prior_failed,
         COUNTIF(NOT is_recent) AS prior_attempts,
         COUNTIF(is_recent AND status = 'failed') AS recent_failed,
         COUNTIF(is_recent) AS recent_attempts
  FROM labelled
  GROUP BY ROLLUP (country_name)
)
SELECT country,
       FORMAT('%t to %t', DATE_SUB(b.last_day, INTERVAL 39 DAY), DATE_SUB(b.last_day, INTERVAL 20 DAY)) AS prior_period,
       prior_failed, prior_attempts,
       ROUND(100 * SAFE_DIVIDE(prior_failed, prior_attempts), 1) AS prior_failure_pct,
       FORMAT('%t to %t', DATE_SUB(b.last_day, INTERVAL 19 DAY), b.last_day) AS recent_period,
       recent_failed, recent_attempts,
       ROUND(100 * SAFE_DIVIDE(recent_failed, recent_attempts), 1) AS recent_failure_pct
FROM counts
CROSS JOIN bounds AS b
ORDER BY SAFE_DIVIDE(recent_failed, recent_attempts) - SAFE_DIVIDE(prior_failed, prior_attempts) DESC;
