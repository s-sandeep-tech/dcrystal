-- PostgreSQL, read only. Use the same source snapshot as the report.
-- Default UI filters. Set cutoff to DATE '2026-12-21' only if explicitly selected.
-- A cutoff cannot reconstruct historic weights from a newer summary.
WITH params AS (
    SELECT 'BARODA FRCHS' AS branch_name, 'GOLD' AS division_name, NULL::date AS cutoff
), items AS (
    SELECT v.branch_id, v.min_trans_date::date AS first_day,
           v.max_trans_date::date AS last_day,
           upper(trim(v.division)) = p.division_name AS selected,
           p.cutoff IS NULL OR v.max_trans_date::date <= p.cutoff AS sales_ok,
           v.gross_weight::numeric AS sales, v.provision_weight::numeric AS provision
    FROM ext_view.item_wise_tsk_summary_view v CROSS JOIN params p
    WHERE upper(trim(v.location)) = p.branch_name
      AND (p.cutoff IS NULL OR v.max_trans_date IS NULL OR v.max_trans_date::date <= p.cutoff)
), totals AS (
    -- The report calculates dates across all divisions for this branch.
    SELECT branch_id, min(first_day) FILTER (WHERE sales_ok) AS first_sale,
           max(last_day) AS as_of,
           coalesce(sum(sales) FILTER (WHERE selected AND sales_ok),0) AS sales_g,
           coalesce(sum(provision) FILTER (WHERE selected),0) AS prov_g,
           coalesce(sum(provision) FILTER (WHERE selected AND last_day IS NULL),0) AS undated_g
    FROM items GROUP BY branch_id
), periods AS (
    SELECT *, (date_trunc('year', as_of - interval '3 months') + interval '3 months')::date AS fy_start
    FROM totals
), days AS (
    SELECT *, as_of - CASE WHEN first_sale BETWEEN fy_start AND as_of
                           THEN first_sale ELSE fy_start END + 1 AS elapsed
    FROM periods
)
SELECT branch_id, first_sale, as_of, elapsed, sales_g/1000 AS sales_kg,
       prov_g/1000 AS provision_kg, undated_g/1000 AS undated_provision_kg,
       round(sales_g * 365 / elapsed / nullif(prov_g,0), 2) AS provision_turn,
       round(sales_g / nullif(prov_g,0), 2) AS unannualised_turn
FROM days;
