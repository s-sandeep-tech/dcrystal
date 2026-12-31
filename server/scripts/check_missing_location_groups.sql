-- Run in Crystal PostgreSQL. No location, date, or division filters.
SELECT relkind, pg_get_viewdef(oid, true) AS source_sql
FROM pg_class
WHERE oid = 'ext_view.item_wise_tsk_summary_view'::regclass;

-- All branches plus an overall total. Known groups are taken from all rows.
WITH src AS (
    SELECT branch_id, location, NULLIF(trim(location_group), '') AS grp,
           location_group IS NULL AS is_null, max_trans_date,
           coalesce(gross_weight, 0) AS sales,
           coalesce(provision_weight, 0) AS pw,
           coalesce(provision_qty, 0) AS qty
    FROM ext_view.item_wise_tsk_summary_view
)
SELECT CASE WHEN grouping(branch_id) = 1 THEN 'ALL' ELSE branch_id::text END AS branch,
       CASE WHEN grouping(branch_id) = 0 THEN max(location) END AS location,
       CASE WHEN grouping(branch_id) = 0 THEN string_agg(DISTINCT grp, ', ') END AS known_groups,
       count(*) AS total_rows,
       count(*) FILTER (WHERE is_null) AS null_rows,
       count(*) FILTER (WHERE grp IS NULL AND NOT is_null) AS blank_rows,
       count(*) FILTER (WHERE grp IS NULL AND sales <> 0) AS missing_with_sales,
       count(*) FILTER (WHERE grp IS NULL AND max_trans_date IS NOT NULL) AS missing_with_sales_date,
       count(*) FILTER (WHERE grp IS NULL AND (pw <> 0 OR qty <> 0)) AS missing_with_provision,
       sum(CASE WHEN grp IS NULL THEN pw ELSE 0 END)/1000.0 AS missing_kg,
       sum(CASE WHEN grp IS NULL THEN qty ELSE 0 END) AS missing_qty,
       sum(pw)/1000.0 AS total_kg, sum(qty) AS total_qty
FROM src
GROUP BY GROUPING SETS ((branch_id), ())
ORDER BY grouping(branch_id) DESC, missing_kg DESC;

-- All affected records, with item IDs for tracing back to source joins.
SELECT branch_id, location, item_definition_id, location_group, branch_status,
       min_trans_date, max_trans_date, gross_weight, provision_weight, provision_qty
FROM ext_view.item_wise_tsk_summary_view
WHERE NULLIF(trim(location_group), '') IS NULL
ORDER BY branch_id, item_definition_id;
