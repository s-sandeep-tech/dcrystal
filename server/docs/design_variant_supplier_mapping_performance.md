# Design Variant Supplier Mapping performance

The report page renders its shell first. Report rows/stats and filter options load through separate authenticated AJAX requests. The report and 960px-wide, full-viewport-height image dialog show loading spinners; smaller viewports cap the dialog dimensions and scroll its contents.

## Database indexes

Deploy the application changes and apply Alembic revision `optimize_design_supplier_report` using the repository's migration workflow. It creates two partial covering indexes concurrently on the local snapshot table and runs `ANALYZE`:

- `ix_dvsm_visible_hierarchy`: party, collection, section, design UID; includes status and delivery days.
- `ix_dvsm_visible_party_design`: party and design UID; includes design number and name.

Both indexes exclude removed mappings using the same predicate as the report. Existing indexes on individual filter columns remain in use. The migration checks for invalid indexes left by interrupted concurrent builds and rebuilds them.

For a deployment that applies SQL scripts directly instead of Alembic, run the following from the repository root with the database credentials configured in this project's Compose file:

```sh
docker compose exec -T db psql -U meetaccess -d dcrystaldb -v ON_ERROR_STOP=1 < server/scripts/add_design_variant_supplier_mapping_indexes.sql
```

Run the SQL script with autocommit enabled; do not wrap concurrent index creation in a transaction. If a previous build left an invalid index, use the migration to repair it rather than the SQL script's `IF NOT EXISTS` shortcut. The changes do not create indexes on the external attachment view; that database remains read-only from the application.

## Query and cache behavior

- Filter dropdowns use indexed seeks to enumerate distinct values instead of scanning every repeated value.
- Acceptance status, before Avg. days, displays accepted, pending and rejected percentages from existing counts in one green/red/grey bar. When their sum exceeds 100%, segment widths are scaled proportionally while labels retain the actual percentages. Every hierarchy level and Grand Total uses its own counts; zero totals display 0.0%. The grey Rejected label and segment are omitted when the rejected count is zero. The bar is 4px high with compact 9px labels. This column adds no database queries.
- Stats deduplicate once per design and group. Status counts still count distinct designs independently; delivery averages still weight every matching snapshot row, including duplicates.
- Name sorting counts only group keys and computes detailed totals for the selected groups. Sorting by counts, accepted percentage or delivery days aggregates all matching groups before pagination; a window count avoids repeating that aggregate for the total. Cache keys include the sort column and direction. Expanding a row does not recalculate global stats.
- The table's Total designs, Accepted, Pending acceptance and Rejected counts open galleries scoped to the clicked row and status. The gallery selects 25 distinct design UIDs to return 24 and determine whether Next exists. It fetches metadata and attachments only for those 24 designs, without a full result count. The UI uses the clicked table count until the last page gives an exact total.
- Options, stats and row pages are cached for one hour; gallery pages for five minutes. Every key includes the snapshot's first primary-key row and update timestamp. The sync replaces the table and stamps every row identically, so a completed refresh changes the cache namespace. Empty snapshots bypass caching.
- Redis failures use database fallback. After a successful sync, PostgreSQL planner statistics are refreshed without rolling back the committed snapshot if maintenance fails.

## Sorting

Click a table header to sort; click it again to reverse direction. A newly selected count/metric column starts descending, and the hierarchy column starts ascending. The Acceptance status header sorts by the actual accepted percentage, with zero-total rows treated as 0%. Filters, pagination and subsequent hierarchy expansion retain the selected sort. A sort change returns to page one and collapses expanded rows. Grand Total remains fixed. Equal metrics are ordered by hierarchy keys for stable pagination.

## Validation

Regression tests compare the new aggregates with the original distinct-count calculations, including repeated designs, overlapping statuses, NULL grouping values, removed rows and row-weighted averages. Tests also cover the AJAX-only initial page, gallery query bounds, cache reuse/version changes/fallback and migration reruns.

An isolated PostgreSQL check with 200,000 generated rows measured approximately 305ms → 41ms for stats and 13ms → 1ms for party filter options. Counts and averages matched, and EXPLAIN confirmed gallery use of the new party/design index. These development timings do not establish latency on the production 8.4-million-row snapshot.
