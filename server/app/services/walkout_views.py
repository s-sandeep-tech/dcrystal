"""Presentation model shared by the walkout page and its partial refreshes."""

from collections import Counter, defaultdict
from datetime import date, timedelta
from math import ceil

FILTERS = {
    "Location": ["State", "Business head", "Shop", "Shop type"],
    "Staff": ["Sales staff", "Floor hostess"],
    "Product": ["Division", "Purity", "Make", "Collection", "Section", "Design"],
    "Visit": ["Reason", "Manager informed", "Turnover entry", "Weight entry", "Gap band"],
}
SIDEBAR = [key for fields in FILTERS.values() for key in fields]
FIELDS = SIDEBAR[:14] + ["Month", "Date"]
BANDS = ["≤ 0", "0–1", "1–2", "2–3", "3–5", "> 5", "Unavailable"]
PRODUCTS = ["Collection", "Section", "Division", "Make", "Purity", "Design"]
METRICS = ["Count", "Turnover", "Weight", "Share %"]
LIMITS = ["0.5", "1", "1.5", "2", "3", "4", "5"]
PAGE_SIZE = 20


def fmt(number):
    whole, _, fraction = f"{number:.3f}".rstrip("0").rstrip(".").partition(".")
    prefix, tail = whole[:-3], whole[-3:]
    while prefix:
        prefix, tail = prefix[:-2], prefix[-2:] + "," + tail
    return tail + ("." + fraction if fraction else "")


def money(n):
    if n >= 10_000_000:
        return f"₹{n / 10_000_000:.2f} Cr"
    if n >= 100_000:
        return f"₹{n / 100_000:.2f} L"
    return "₹" + fmt(int(n + 0.5))


def pct(n, total):
    return f"{100*n/total:.1f}%" if total else "—"


def visits(n):
    return f"{fmt(n)} visit" + ("s" if n != 1 else "")


def values(rows, key):
    return [r[key] for r in rows if r[key] is not None]


def average(rows, key, unit=""):
    nums = values(rows, key)
    return f"{sum(nums)/len(nums):.2f}{unit}" if nums else "—"


def totals(rows):
    amounts, weights = values(rows, "Turnover"), values(rows, "Weight")
    return (
        fmt(len(rows)),
        money(sum(amounts)) if amounts else "—",
        f"{sum(weights):.1f}" if weights else "—",
    )


def group(rows, key):
    result = defaultdict(list)
    for row in rows:
        result[row[key] or "Unspecified"].append(row)
    return sorted(result.items(), key=lambda pair: -len(pair[1]))


def band(gap):
    if gap is None:
        return BANDS[-1]
    return BANDS[sum(gap > limit for limit in (0, 1, 2, 3, 5))]


def cards(rows, prior, days, compare):
    n = len(rows)
    amounts, weights = values(rows, "Turnover"), values(rows, "Weight")
    paired = [r for r in rows if r["MC gap"] is not None]
    yes, no = (sum(r["Manager informed"] == choice for r in rows) for choice in ("Yes", "No"))

    def delta(now, old):
        if not old or not compare:
            return "No comparable period"
        return f"{(now-old)/old:+.1%} vs prior {days} day" + ("s" if days != 1 else "")

    def fallback(key):
        entries = group([r for r in rows if r[key]], key)
        if not entries:
            return "No numeric entries", {}
        label, subset = entries[0]
        prefix = "Most common · " if len(entries) > 1 else ""
        unit = (
            " g"
            if key == "Weight entry"
            and label.replace("-", "").replace(".", "").replace(" ", "").isdigit()
            else ""
        )
        return f"{prefix}{label}{unit} · {visits(len(subset))}", {key: label}

    previous = values(prior, "Turnover")
    turnover_note = (
        delta(sum(amounts), sum(previous))
        if len(amounts) == n and len(previous) == len(prior)
        else f"{len(amounts)} of {visits(n)}"
    )
    weight_note = (
        average(rows, "Weight", " g per visit")
        if len(weights) == n
        else f"{len(weights)} of {visits(n)}"
    )
    return [
        ("Walkouts", fmt(n), delta(n, len(prior)), {}),
        (
            "Potential turnover",
            money(sum(amounts)) if amounts else "—",
            *((turnover_note, {}) if amounts else fallback("Turnover entry")),
        ),
        (
            "Gross weight",
            f"{sum(weights)/1000:.2f} kg" if weights else "—",
            *((weight_note, {}) if weights else fallback("Weight entry")),
        ),
        (
            "Average ticket",
            money(sum(amounts) / len(amounts)) if amounts else "—",
            "Based on " + visits(len(amounts)) if amounts else "No numeric turnover",
            {},
        ),
        (
            "Average MC gap",
            average(paired, "MC gap", " pp"),
            (
                average(paired, "Final MC", "%")
                + " vs "
                + average(paired, "Demanded MC", "%")
                + " · "
                + visits(len(paired))
                if paired
                else "No paired MC values"
            ),
            {},
        ),
        (
            "Manager informed",
            pct(yes, n),
            (
                f"{no} not informed ↗"
                if no
                else f"{n-yes} unreported" if yes < n else "All informed" if n else ""
            ),
            {"Manager informed": "No"} if no else {},
        ),
    ]


def trend(rows, start, end, interval):
    counts = Counter(r["Date"] for r in rows)
    buckets = []
    day = start
    while day <= end:
        first = day
        count = 0
        while day <= end:
            count += counts[day.isoformat()]
            if day == end:
                break
            tomorrow = day + timedelta(days=1)
            if (
                interval == "Daily"
                or (interval == "Weekly" and (tomorrow - first).days == 7)
                or (interval == "Monthly" and tomorrow.month != first.month)
            ):
                break
            day = tomorrow
        buckets.append((str(first), str(day), count))
        if day == end:
            break
        day += timedelta(days=1)
    return buckets, max(b[2] for b in buckets)


def matrix(rows, keys, column, metric, expanded):
    columns = [name for name, _ in group(rows, column)]

    def line(subset, label, path, depth):
        cells = {}
        for name, part in group(subset, column):
            share = len(part) / len(subset)
            text = (
                pct(len(part), len(subset))
                if metric == "Share %"
                else totals(part)[METRICS.index(metric)]
            )
            cells[name] = (text, 0.04 + 0.32 * share, {**path, column: name})
        return dict(
            label=label,
            path=path,
            depth=depth,
            cells=cells,
            totals=totals(subset),
            gap=average(subset, "MC gap"),
            informed=pct(sum(r["Manager informed"] == "Yes" for r in subset), len(subset)),
        )

    def levels(subset, depth, parent):
        key = keys[depth]
        for label, part in group(subset, key):
            path = {**parent, key: label}
            item = line(part, label, path, depth)
            item["expandable"] = depth + 1 < len(keys)
            item["opened"] = path in expanded
            yield item
            if item["expandable"] and item["opened"]:
                yield from levels(part, depth + 1, path)

    return columns, levels(rows, 0, {}), line(rows, "Total", {}, 0)


def selection(source, start, end, params):
    records = [dict(row, Month=row["Date"][:7], **{"Gap band": band(row["MC gap"])}) for row in source]
    filters = {}
    for index, key in enumerate(SIDEBAR):
        selected = params.getlist(f"wo-field-{index}")
        if selected:
            filters[key] = selected

    for key in ("Month", "Date", "Period"):
        if params.get(key):
            filters[key] = [params[key]]
    limit = params.get("limit") if params.get("limit") in LIMITS else "1"
    if params.get("Max gap"):
        filters["Max gap"] = [limit]
    search = params.get("search", "").strip().casefold()
    accepted = {k: set(v) for k, v in filters.items() if k not in ("Period", "Max gap")}

    def matches(row):
        if any((row[k] or "Unspecified") not in allowed for k, allowed in accepted.items()):
            return False
        if "Period" in filters:
            period = filters["Period"][0]
            if not period[:10] <= row["Date"] <= period[-10:]:
                return False
        if "Max gap" in filters and not 0 < (row["MC gap"] or 0) <= float(limit):
            return False
        return not search or any(
            search in row[k].casefold() for k in ["Customer", "Contact", "Remarks", *FIELDS]
        )

    ids = [i for i, r in enumerate(records) if str(start) <= r["Date"] <= str(end) and matches(r)]
    return records, ids, filters, search, limit, matches


def report_context(source, start, end, params, expanded, *, partial):
    records, ids, filters, search, limit, matches = selection(source, start, end, params)
    options = {}
    if not partial:
        for key in SIDEBAR:
            options[key] = sorted(
                {row[key] or "Unspecified" for row in records}.union(filters.get(key, []))
            )
    rows = [records[i] for i in ids]
    prior = [row for row in records if row["Date"] < str(start) and matches(row)]
    days = (end - start).days + 1

    def choice(key, choices, default):
        value = params.get(key)
        return value if value in choices else default

    groups = []
    for index, default in enumerate(["Business head", "Shop", "None"], 1):
        key = choice(f"group{index}", FIELDS + (["None"] if index > 1 else []), default)
        groups.append("None" if key in groups else key)
    column = choice("column", FIELDS, "Reason")
    metric = choice("metric", METRICS, "Count")
    interval = choice("period", ["Daily", "Weekly", "Monthly"], "Daily")
    product = choice("product", PRODUCTS, "Collection")
    eligible = [r for r in rows if 0 < (r["MC gap"] or 0) <= float(limit)]
    pages = ceil(len(rows) / PAGE_SIZE)
    page = max(1, min(pages, params.get("page", 1, type=int)))
    return dict(
        filters=filters,
        sidebar=SIDEBAR,
        grouped_fields=FILTERS,
        options=options,
        fields=FIELDS,
        metrics=METRICS,
        products=PRODUCTS,
        limits=LIMITS,
        count=len(rows),
        page=page,
        pages=pages,
        gallery=params.get("gallery") == "1",
        details=rows[(page - 1) * PAGE_SIZE : page * PAGE_SIZE],
        search=search,
        cards=cards(rows, prior, days, not filters.keys() & {"Period", "Date", "Month"}),
        interval=interval,
        trend=trend(rows, start, end, interval),
        reasons=[(k, len(part)) for k, part in group(rows, "Reason")],
        groups=groups,
        column=column,
        metric=metric,
        matrix=matrix(rows, [k for k in groups if k != "None"], column, metric, expanded),
        product=product,
        demand=[(k, totals(part), pct(len(part), len(rows))) for k, part in group(rows, product)],
        rates=[(k, average(rows, k, "%")) for k in ("KJ MC", "Discount MC", "Final MC", "Demanded MC")],
        bands=[(k, sum(r["Gap band"] == k for r in rows)) for k in BANDS],
        limit=limit,
        eligible=visits(len(eligible)) + " · " + totals(eligible)[1] + " ↗" if eligible else "",
        visit_date=lambda d: date.fromisoformat(d).strftime("%d %b %Y"),
        fmt=fmt,
        money=money,
        pct=pct,
        visit_label=visits,
    )
