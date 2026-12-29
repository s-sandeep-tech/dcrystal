# Vector search scope for DCrystal

**Decision proposed** — Pilot “Similar issues” on Crystal Issues. Test pgvector in an isolated PostgreSQL 15 environment first. Keep the existing database authoritative. Defer a standalone vector service until measured load, isolation requirements or database extension restrictions justify it.

## Where to apply it

| Priority | Workflow | What similarity adds | Dependency |
| --- | --- | --- | --- |
| 1 | Crystal Issues | Find prior cases described in different words and review their recorded remarks | Enough repeated issues with useful descriptions |
| 2 | Report discovery | Map “where are we short of stock?” to relevant authorized reports and metric definitions | Curated descriptions, synonyms and verified links. Compare with a simple alias list first |
| 3 | Design and supplier mapping | Find related designs by name, collection, make and classification, then retrieve eligible suppliers in SQL | Check descriptive quality and stable design IDs. Deduplicate designs across supplier rows. Visual matching requires a separate image dataset |
| Explore | Pending acceptance | Group recurring themes in action reasons for analyst review | Confirm sufficient free text and review labels manually |

Keep exact identifiers, stock availability, permissions, weights, totals, delivery metrics and forecast calculations in their current systems. Similarity alone cannot establish interchangeability, root cause or supplier suitability.

## Pilot experience

Add a feature-flagged action on a ticket in Crystal Issues. Show up to five other authorized cases with ticket number, issue excerpt, office, date, status and any permitted remarks. Link to the source record. Offer a completed-only filter. Never present a remark as a verified fix. Preserve current search, hierarchy, counts and exports.

For example, a ticket saying “receipt missing after transfer” might surface “inward entry absent at destination branch.” These are illustrative examples, not observed data.

## Delivery sequence

1. **Validate data and access.** Profile ticket volume, blank or boilerplate descriptions, languages, repeated problems, completion labels and remark quality. Trace route permissions and row visibility, including direct ticket lookup. Confirm snapshot refresh behavior. Stop if users rarely need historical cases or the text cannot distinguish them.
2. **Build an offline comparison.** Use a redacted sample and one approved local embedding model. Compare existing substring matching, a stronger keyword baseline and combined keyword/vector ranking. For historical queries use only earlier cases and the issue text available at reporting time. Keep resolution remarks out of the query.
3. **Prototype storage.** The current Compose image is postgres:15-alpine. Verify extension packaging in a disposable environment. Test migration and restore before changing any shared database. Add a separate ticket embedding table keyed by ticket number and model version with sanitized content hash, vector and indexing timestamp. Set dimension from the chosen model. Start with exact distance search and benchmark before adding an approximate index.
4. **Refresh after successful ticket sync.** Run an idempotent background job through the existing worker infrastructure. Embed sanitized descriptions only. Remove personal and transaction identifiers from free text. Skip unchanged hashes, retry failures and reconcile removed tickets after a complete refresh. Rebuild model versions separately before switching. Restrict vector access and avoid raw text logs.
5. **Serve and evaluate.** Add a read-only similar-ticket endpoint alongside Crystal Issues. Authorize the seed and constrain both keyword and vector candidates by server-side visibility and active filters before ranking. Exclude the seed and stale entries. Merge ranked lists using reciprocal rank fusion. Read display fields from current SQL rows. Fall back to keyword search on indexing gaps or timeouts. Disable the flag and stop the worker to roll back.

## Proposed release criteria

- Have support staff judge a blinded pool for at least 50 representative tickets, including cases with no useful precedent. Record the share with a useful result in the top five for each method. Target a 10 percentage point gain over the stronger keyword baseline on answerable cases. Review false matches separately.
- Require zero unauthorized results in cross-role and cross-office tests. Test deleted tickets, changed descriptions, missing vectors, worker failure and unchanged dashboard totals.
- Target p95 response time below one second at representative concurrency. Measure refresh lag, storage, indexing cost and impact on report queries. If quality gains are small, retain the simpler keyword approach.

## Repository starting points

- [Crystal Issues routes and existing filters](../server/app/dashboard/routes/crystal_issues.py)
- [TicketLogSnapshot, PendingAcceptanceAction and design mapping](../server/app/models/snapshots.py)
- [Design mapping refresh and cache behavior](../server/app/services/design_variant_supplier_cache.py)
- [Deployment configuration](../docker-compose.yml) and [intelligence worker overview](../intelligence-engine/README.md)

This proposal is based on repository inspection. Data quality, extension availability, response times and search gains remain unverified.
