-- App releases in the last 30 days of data.
SELECT platform, app_version, release_date, release_notes
FROM `product-pulse-515923.product_demo.app_releases`
WHERE release_date > (
  SELECT DATE_SUB(MAX(DATE(session_start)), INTERVAL 30 DAY)
  FROM `product-pulse-515923.product_demo.sessions`
)
ORDER BY release_date;
