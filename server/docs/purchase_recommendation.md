# Purchase Recommendation

Read-only page `/purchase-recommendation` and GET API `/api/purchase-recommendation`.
No orders, reservations, saved scenarios, stock changes or new tables are created.

## Access and ABC integration

Both the page and API require the new report grant **and** the existing ABC and
Purchase Plan grants. ADMIN uses the existing authorization bypass. Showroom
manager branch restrictions follow the purchase plan, using current database
roles and branch authority rather than caller-supplied visibility.

ABC has a report-wide link and product-row links. They carry applied filters,
exclusions, dates, hierarchy and selected ancestor IDs. Existing ABC calculations,
API and purchase plan files are unchanged. Product filters can be changed through
the link back to ABC. Branches can be searched and selected directly in Planning
inputs, including multiple branches or All permitted branches. All permitted
branches is a separate choice: checking a named branch switches to an explicit
inclusion list containing that branch, and further checks add to that list. The
checked boxes and caption show that inclusion list. Selections are
applied to sales and stock and persisted in the URL; inherited all-except branch
selections are preserved until a named branch is chosen. Empty explicit selections are blocked rather than
silently broadening to all branches. The new page retains inherited filters when
changing dates or scenario inputs. Composition denominators use the overall
filtered scope; ABC categories retain their original sibling comparison scope.

## Sources and reconciliation

- Sales: the same read-only external transaction view and filter/return rules as
  ABC. Separate ABC and demand periods are supported. All calendar days count.
- Stock/provision: `provision_stock_raw_snapshot`, with in-shop pieces and gross
  weight, provision, transit, order-only and request-only measures. This supplies
  hierarchy IDs and physical pieces absent from the purchase plan summary.
- Purchase plan ratio and turn helpers are reused. The new view labels provision
  share separately from physical stock share. Its demand basis is invoice gross
  weight over an explicit period, not the summary's branch-projected FY measure.
  Consequently the reports' sales totals and annualisation need not match until
  periods, source semantics and filters are reconciled.

The stock sync atomically replaces the table. `snapshot_date` records per-row
source updates; do not filter to its maximum or claim it is a historical snapshot.
The oldest matching row update is shown; extract freshness remains unverified.
Sales and stock reads are not a cross-database point-in-time snapshot.

Product/branch IDs form the matching key; numeric integral IDs and weight range
are normalized so equivalent text scales (for example `12` and `12.000`) match.
Missing identifiers or an unmatched stock group never imply zero stock. Owner
visibility is enforced on sales; physical stock is withheld for owner-restricted
actors because that source has no enforceable employee-owner mapping. Unsupported
stock filter columns produce an explicit unavailable-stock warning. Invoice and
transaction type filters apply to sales only, with a warning.

## Calculations

Calculate at branch + full selected hierarchy + Type/Wide Range, then sum leaf
requirements. Do not offset one branch's shortage with another branch's surplus.

```
daily demand = invoice pieces / inclusive demand days
cover days = in-shop pieces / daily demand
target cover = lead days + review days + safety days
target pieces = max(minimum display, invoice pieces * target cover / demand days)
raw requirement = max(0, target pieces - in-shop pieces)
suggested pieces = ceil(raw requirement) at each branch/product leaf
estimated purchase weight = suggested pieces * invoice gross weight / invoice pieces
sales share = group demand gross weight / overall demand gross weight * 100
physical stock share = group in-shop weight / overall in-shop weight * 100
mix gap (percentage points) = sales share - physical stock share
provision share = group provision weight / overall provision weight * 100
provision shortfall pieces = max(0, provision pieces - in-shop pieces)
turn = (demand gross weight * 365 / demand days) / relevant stock weight
```

Weight is stored/calculated in source grams and displayed in kg, except average
weight per piece (g). ABC weight follows its existing API convention of kg.
Zero denominators yield unavailable cover/ratios, not infinity. No-demand groups
can have a display-only requirement when explicitly requested by the buyer.

Lead, review and safety days have no implicit defaults. All three are needed to
calculate a quantity. Minimum display defaults to zero, applied independently to
every branch/product combination. Missing stock, missing demand quantity or
negative physical stock blocks the affected calculation. An incomplete leaf
propagates unknown to its parent/overall purchase total; inspect branches to see
complete leaf calculations. Parent cover is an aggregate and can hide a shortage.

The API includes matched/unmatched counts and per-reason issue counts for missing
identifiers, unmatched rows, unavailable stock sources, missing stock quantities,
invalid stock, demand and planning policy. Groups with blocked purchase quantities
show Data review rather than a mixed replenishment action. KPI notes explain the
blocking input. Branch details identify missing matching dimensions by name.
When some source stock exists but full product matching is incomplete, the table
can show its reported in-shop total with an explicit matching-incomplete label.
This reported total is never substituted for missing leaf stock in stock cover,
purchase quantities, shares or overall totals. Missing source quantities remain
unknown; no zero fill or approximate product matching is applied.

All quantities remain **provisional**, including zero requirements. Reservations,
stock usability, expected receipt dates, supplier minimums/order multiples and
branch opening dates are unverified. Transit, orders and requests are visible but
never deducted. Confirmed incoming is unknown. Supplier delivery averages are not
automatically assigned without a verified supplier/product match; scenario lead
time is explicitly entered by the buyer. Urgency compares current cover with that
lead time; it is provisional and does not claim a dated receipt projection.

## Limits and failures

At most 500,000 branch/product groups per source and combined. Excess rows are
rejected with instructions to use the in-report branch filter, never truncated.
Only the requested hierarchy level is built in memory. Leaf calculations feed
running group and overall totals; all combinations contribute to totals and ABC.
At most 20,000 displayed sibling groups are supported, matching ABC's sibling
limit. Branch/product detail pages contain 50 combinations each; previous/next
requests use `branch_row` (JSON row ID) and `branch_page` (1-based). Pagination
does not change totals, shares or classifications, and every page is reachable.
Local stock queries have a 15-second PostgreSQL timeout;
external reads use the existing read-only source connection timeout. No result
cache is shared, and API success responses are `no-store`. Unavailable sales is
an error; unavailable stock yields sales with unknown stock/quantities. Refresh
aborts older requests and removes stale results. Search only filters displayed
groups and does not recalculate classifications or totals. No export is provided.

GET `/api/purchase-recommendation/branches` has the same three report grants as
the main API. Caller branch choices are cleared before server branch authority
is re-applied, so excluded branches cannot escape authorization through lookup.
The normal branch lookup uses filtered external sales data with owner visibility.
If sales is unreachable, branch names may fall back to synced stock within the
permitted branch scope, with a visible warning. This fallback is withheld for
owner-scoped actors because stock cannot enforce employee-owner visibility.
Local validation uses fixtures; production-network validation of live queries
and volume remains required.

## Registration and verification

From `server/`, in the deployment Python environment:

```sh
python scripts/add_purchase_recommendation_menu.py
```

This idempotently adds the menu and ADMIN grant without altering source reports'
menus or grants. Assign all three report grants to other roles through RBAC.
Restart application workers to register the new routes. This script has not been
run against the live application database during implementation.

From repository root:

```sh
PYTHONPATH=server venv/bin/python -m unittest discover -s server/tests -p 'test_purchase_recommendation.py' -v
PYTHONPATH=server venv/bin/python -m unittest discover -s server/tests -p 'test_sales_xyz*.py' -q
PYTHONPATH=server venv/bin/python -m unittest discover -s server/tests -p 'test_sales_stock_composition_analysis_for_purchase_plan.py' -q
node --test server/tests/test_sales_xyz_retry.cjs
DCRYSTAL_PLAYWRIGHT_MODULE=/path/to/playwright node --test server/tests/test_purchase_recommendation_browser.cjs
```

The browser test starts an isolated fixture server, uses Chrome (override with
`CHROME_PATH`), and never connects to a database. Live source schema, units,
completeness, matching, reconciliation and performance require verification from
the deployment network; the external hostname does not resolve here.
