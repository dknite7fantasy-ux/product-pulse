-- Highest payment failure rates in the last 20 days of data, for every combination of
-- country, platform, app version and payment method with at least 50 attempts.
-- A checkout is never paid if none of its attempts succeeded; its amount counts once.
WITH bounds AS (
  SELECT MAX(DATE(attempt_time)) AS last_day
  FROM `product-pulse-515923.product_demo.payment_attempts`
),
recent AS (
  SELECT p.*, FORMAT('%t to %t', DATE_SUB(b.last_day, INTERVAL 19 DAY), b.last_day) AS period
  FROM `product-pulse-515923.product_demo.payment_attempts` AS p
  CROSS JOIN bounds AS b
  WHERE DATE(p.attempt_time) > DATE_SUB(b.last_day, INTERVAL 20 DAY)
),
checkouts AS (
  SELECT period, country_code, platform, app_version, payment_method, session_id,
         COUNT(*) AS tries,
         COUNTIF(status = 'failed') AS failed_tries,
         LOGICAL_OR(status = 'succeeded') AS paid,
         MAX(amount_usd) AS amount_usd
  FROM recent
  GROUP BY 1, 2, 3, 4, 5, 6
),
combos AS (
  SELECT period, country_code, platform, app_version, payment_method,
         SUM(tries) AS attempts,
         SUM(failed_tries) AS failed_attempts,
         COUNT(*) AS checkouts,
         COUNTIF(NOT paid) AS never_paid_checkouts,
         ROUND(SUM(IF(paid, 0, amount_usd)), 2) AS never_paid_value_at_risk_usd
  FROM checkouts
  GROUP BY 1, 2, 3, 4, 5
  HAVING SUM(tries) >= 50
),
errors AS (
  SELECT country_code, platform, app_version, payment_method, error_code, COUNT(*) AS n
  FROM recent
  WHERE status = 'failed'
  GROUP BY 1, 2, 3, 4, 5
),
top_errors AS (
  SELECT *
  FROM errors
  WHERE TRUE
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY country_code, platform, app_version, payment_method ORDER BY n DESC, error_code
  ) = 1
)
SELECT combos.period, c.country_name AS country, combos.platform, combos.app_version, combos.payment_method,
       failed_attempts, attempts,
       ROUND(100 * failed_attempts / attempts, 1) AS failure_pct,
       e.error_code AS top_error_code, e.n AS top_error_count,
       checkouts, never_paid_checkouts, never_paid_value_at_risk_usd
FROM combos
JOIN `product-pulse-515923.product_demo.countries` AS c USING (country_code)
LEFT JOIN top_errors AS e USING (country_code, platform, app_version, payment_method)
ORDER BY failed_attempts / attempts DESC
LIMIT 5;
