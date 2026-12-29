# Supplier recommendations for DCrystal

## Buyer decision

When a buyer selects a design in Design Variant Supplier Mapping, show **Compare suppliers**. Answer two questions separately.

1. Which suppliers have an accepted mapping for this exact design and variant, and how do they perform for the requested make?
2. Which other suppliers have experience with similar designs and deserve a sourcing review?

Start with one make, one purchasing team and a read-only panel. Keep the existing approval and ordering process. An accepted mapping does not establish current purchasing authorization, availability or a delivery commitment.

## Buyer workflow

- Carry forward design UID, variant attributes, division, make and purity. Require disambiguation if one UID covers multiple variants. Let the buyer select location, order type, provision type and performance period. Default to the latest completed financial quarter with common coverage. Display the actual period and source timestamps.
- Show up to three ranked exact matches and a link to all permitted matches. Each row gives the reason for inclusion, performance index, ordered weight, cancellation rate, QC and hallmark sample counts and pass rates, historical average delivery days, and capacity context where permitted. Show unavailable values explicitly. Link to scoped source reports.
- Show a separate **Potential suppliers for review** section with up to three alternatives, matching attributes and examples of accepted related designs. Explain that the target mapping needs review. Never fill empty exact slots with alternatives.
- If no exact supplier qualifies, explain whether there is no visible accepted mapping or insufficient comparable evidence. Never disclose hidden parties. For example, if A is accepted, B is rejected on the target but strong on similar designs, and C is accepted only on related designs, show A in exact matches, omit B entirely and show C only for review.
- Capture optional buyer feedback on usefulness, missing candidates or incorrect mappings. Do not create orders, change mappings or send supplier communications.

## Data contracts and release blockers

| Source | Use | Verify before release |
| --- | --- | --- |
| [Design Variant Supplier Mapping](../server/app/dashboard/routes/design_variant_supplier_mapping.py) | Candidate eligibility | Confirm the authoritative variant key and status semantics. Accepted 100, pending 0, rejected 90, removed −10. Exclude unknowns and quarantine conflicting statuses for the same supplier and variant. |
| [Party Performance Matrix](../server/app/dashboard/routes/party_performance_matrix.py) | Comparable historical performance | Reuse metric definitions and owner filters. Validate period coverage and order maturity. Delivered weight divided by ordered weight measures fulfilment, not punctuality. |
| [Party Design Delivery Performance](../server/app/dashboard/routes/party_design_delivery_performance.py) | Context for lead times | Validate design UID against design ID and code. Prefer a scoped design average. Avoid averaging averages without counts. |
| [Party Make Capacity](../server/app/dashboard/routes/party_make_capacity.py) | Workload context | Confirm units, repeated totals, refresh cadence and meaning of current capacity. Do not infer free capacity or promise dates from this field. |

The [snapshot models](../server/app/models/snapshots.py) use party or supplier names in mapping and capacity, while some performance sources carry party IDs. The matrix currently normalizes case and whitespace. Build a verified crosswalk to canonical supplier IDs before combining reports. Audit collisions, aliases, missing IDs and duplicate rows. Never use vector similarity to merge supplier identities. Unresolved matches stay unranked without joined metrics.

Enforce each report's permissions and ownership rules server-side before retrieval or aggregation. Derive scope from the signed-in user. Test direct requests, restricted roles and cross-owner access. Suppress unauthorized metrics and exclude them from ranking. Confirm any separate purchasing blocklist or approval rules with procurement before exposing recommendations.

## Ranking policy for the pilot

1. Resolve the authorized target and current mapping snapshot. Deduplicate by supplier and confirmed variant key. Only unambiguous accepted exact mappings enter the first list. Exclude suppliers with any target mapping from discovery, including suppressed and pending records. Verify that removed records are retained or obtain a separate exclusion source before enabling discovery.
2. Aggregate each performance source separately at the same authorized supplier, make, period and applicable order scope before joining. Never multiply order totals by the number of mapping rows. Label make-level performance clearly.
3. Reuse the matrix index. The existing weights are 30% delivered weight ratio, 20% acceptance, 20% inverse cancellation, 15% hallmark pass rate and 15% QC pass rate. The matrix redistributes missing weights. For this pilot rank only comparable full-coverage records with positive denominators and sufficient history. Agree minimum ordered weight and tested pieces per make with buyers after profiling. Display remaining exact matches under **Limited evidence** without a numeric rank.
4. Sort by descending index, then lower comparable historical delivery days when available for both, then stable supplier ID. For deterministic ordering across a tied group, skip the days tie-break if any member lacks comparable data. Show component values and freshness. Stale or incomplete sources suspend ranking while current accepted mappings remain browsable.
5. Keep capacity, price, delivery deadlines and vector similarity outside the performance score. Confirm commercial terms and workload with the buyer. No cost or on-time optimization is claimed.

## Where pgvector earns its place

First build a SQL discovery baseline using the same make, purity and division, then rank related designs by shared classification, section and collection. Require verified compatibility for any relaxed constraint.

In an isolated PostgreSQL 15 pilot, embed each distinct design variant once using meaningful design name, collection, classification, section and make. Exclude supplier names, opaque codes and performance numbers. Store the stable variant key, content hash, embedding model version and vector. Refresh changed records after successful mapping sync and reconcile deletions. Benchmark exact vector retrieval before adding an approximate index.

Apply permissions and compatibility filters before selecting similar designs. Combine keyword and vector ranks, fetch accepted mappings for the top 20 related designs, apply target exclusions and deduplicate suppliers. Rank alternatives by best matching design, using comparable performance only to break ties. Show the supporting designs. Treat accepted mappings as evidence of a relationship and claim prior delivery only when supported by verified delivery records. If vectors fail, use SQL discovery. If exclusions or access checks fail, hide discovery.

## Implementation sequence

| Stage | Deliverable | Exit check |
| --- | --- | --- |
| 1. Data audit | Profile one make, validate identifiers, status conflicts, source freshness, permissions and sample sizes | Buyer verifies sample matches and approves thresholds. Report the share of designs with at least two comparable suppliers. |
| 2. SQL pilot | Extract reusable scoped matrix calculations with parity tests. Add a read-only design recommendations endpoint and feature-flagged comparison panel. | Results reconcile with source reports. No unauthorized, duplicate or ineligible ranked suppliers. |
| 3. Discovery experiment | Compare attribute matching with hybrid retrieval on the same candidate universe | Blind buyer review shows incremental useful suppliers. Skip vector deployment if structured matching works as well. |
| 4. Limited rollout | Enable for pilot group, log feedback and latency, review exceptions weekly | Expand only after buyer sign-off. Disable flags independently to revert to the current dashboard. |

Proposed endpoint `GET /api/design-variant-supplier-mapping/recommendations` accepts the confirmed variant key and report filters. Return separate ranked, limited-evidence and review lists with reason codes, scope, period and source versions. Cache only by effective access scope, filters, target, source versions and ranking version. Avoid running the full matrix for every click.

## Pilot evaluation

- Sample at least 50 designs across common, sparse and unmapped cases where available. Have buyers judge the top three suggestions without knowing the retrieval method. Compare time to shortlist against today's manual report workflow.
- Proposed vector adoption gate is a 10 percentage point improvement over SQL in the share of discovery cases with at least one useful alternative in the top three. Report raw counts and repeat on a larger sample if inconclusive.
- Test pending, rejected, removed and conflicting mappings, duplicate names, missing QC, low volume, stale capacity, refreshed snapshots, cache isolation and vector outage. Require zero access or exclusion failures and target p95 under two seconds at pilot concurrency.
- Track subsequent cancellation, QC and delivery outcomes separately. Historical selection alone does not identify the best supplier. Use point-in-time records for retrospective testing or collect prospective evidence if snapshots are replaced.

This is a repository-based plan. Live data coverage, supplier identity quality, thresholds and business approval rules remain unverified.
