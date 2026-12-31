(() => {
  const $ = (id) => document.getElementById(id);
  const data = JSON.parse($("visits").textContent);
  const { start, end, snapshot } = $("wo").dataset;
  const until = end;
  const escape = (value) =>
    String(value).replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
  const form = $("sales-filters");
  function toggle(open) {
    $("sales-sidebar").classList.toggle("is-collapsed", !open);
    $("sales-filter-toggle").title = open ? "Hide filters" : "Show filters";
    $("sales-filter-toggle").setAttribute("aria-label", $("sales-filter-toggle").title);
    $("sales-sidebar").inert = !open;
    $("sales-filter-toggle").setAttribute("aria-expanded", String(open));
  }
  toggle(innerWidth > 900);
  $("sales-filter-close").onclick = () => toggle(false);
  $("sales-filter-toggle").onclick = () => toggle($("sales-sidebar").inert);

  const valid = (list, key) => list.filter((r) => Number.isFinite(r[key]));
  const weight = (list, kg = false) =>
    valid(list, "Weight").length
      ? (sum(list, "Weight") / (kg ? 1000 : 1)).toFixed(kg ? 2 : 1)
      : "—";
  const turnover = (list) =>
    valid(list, "Turnover").length ? money(sum(list, "Turnover")) : "—";
  const shift = (d, n) =>
    new Date(Date.parse(d) + 86400000 * n).toISOString().slice(0, 10);
  const fmt = (n) => n.toLocaleString("en-IN");
  const visitsLabel = n => fmt(n) + (n === 1 ? " visit" : " visits");
  const money = (n) =>
    "₹" +
    (n >= 1e7
      ? (n / 1e7).toFixed(2) + " Cr"
      : n >= 1e5
        ? (n / 1e5).toFixed(2) + " L"
        : fmt(Math.round(n)));
  const sum = (rows, key) => rows.reduce((s, r) => s + r[key], 0);
  const avg = (rows, key) =>
    valid(rows, key).length
      ? (sum(rows, key) / valid(rows, key).length).toFixed(2)
      : "—";
  const pct = (n, total) =>
    total ? ((100 * n) / total).toFixed(1) + "%" : "—";
  const groups = (rows, k) => {
    const map = new Map();
    for (const r of rows) {
      if (!map.has(r[k])) map.set(r[k], []);
      map.get(r[k]).push(r);
    }
    return [...map].sort((a, b) => b[1].length - a[1].length);
  };
  const fields = [
    "State",
    "Business head",
    "Shop",
    "Shop type",
    "Division",
    "Sales staff",
    "Floor hostess",
    "Purity",
    "Make",
    "Collection",
    "Section",
    "Design",
    "Reason",
    "Manager informed",
    "Month",
    "Date",
  ];
  const bands = ["≤ 0", "0–1", "1–2", "2–3", "3–5", "> 5"];
  data.forEach((r, id) => {
    for (const [k, v] of Object.entries(r))
      if (v === "") r[k] = "Unspecified";
    r.id = id;
    r.Month = r.Date.slice(0, 7);
    r["Gap band"] =
      r["MC gap"] == null
        ? "Unavailable"
        : bands[[0, 1, 2, 3, 5, Infinity].findIndex((v) => r["MC gap"] <= v)];
  });
  const options = (arr, v) =>
    arr
      .map((x) => `<option ${x === v ? "selected" : ""}>${x}</option>`)
      .join("");
  const select = (id, label, arr, v) =>
    `<label>${label}<select id="${id}">${options(arr, v)}</select></label>`;
  let filters = {},
    page = 0,
    gallery = false,
    rows = [],
    actions = [],
    expanded = new Set();
  const click = (fn, label, cls = "link", extra = "") =>
    `<button class="${cls}" data-act="${actions.push(fn) - 1}" ${extra}>${label}</button>`;
  $("wo").addEventListener("click", (e) => {
    const b = e.target.closest("[data-act]");
    if (b) actions[b.dataset.act]();
  });
  const apply = (obj) => {
    Object.assign(filters, obj);
    page = 0;
    render();
  };
  const drill = (obj, label) => click(() => apply(obj), label);
  const table = (head, body, foot = "") =>
    `<table><thead><tr>${head.map((h) => "<th>" + h + "</th>").join("")}</tr></thead><tbody>${body}</tbody>${foot ? "<tfoot>" + foot + "</tfoot>" : ""}</table>`;
  const cells = (arr) => arr.map((x) => "<td>" + x + "</td>").join("");
  const empty =
    '<p class="note">No matching visits. Adjust the dates or clear a filter.</p>';
  const groupedFields = {
    Location: ["State", "Business head", "Shop", "Shop type"],
    Staff: ["Sales staff", "Floor hostess"],
    Product: ["Division", "Purity", "Make", "Collection", "Section", "Design"],
    Visit: [
      "Reason",
      "Manager informed",
      "Turnover entry",
      "Weight entry",
      "Gap band",
    ],
  };
  const params = new URLSearchParams(location.search);
  const inputs = new Map();
  for (const [group, keys] of Object.entries(groupedFields)) {
    $("wo-fields").insertAdjacentHTML(
      "beforeend",
      `<h3 class="sales-filter-group">${group}</h3>`,
    );
    for (const k of keys) {
      const id = "wo-field-" + inputs.size;
      $("wo-fields").insertAdjacentHTML(
        "beforeend",
        `<div class="sales-filter-field" id="${id}"></div>`,
      );
      const chosen = params.getAll(id);
      if (chosen.length) filters[k] = chosen.map(escape);
      const widget = new CustomMultiSelect({
        containerId: id,
        label: k,
        defaultText: "All",
        options: [...new Set([...groups(data, k).map(([v]) => v), ...chosen])].sort(),
      });
      const boxes = widget.container.querySelectorAll('input[type="checkbox"]');
      for (const box of boxes) {
        box.name = id;
        box.checked = chosen.includes(box.value);
      }
      widget.updateTriggerText();
      inputs.set(k, {widget, boxes});
    }
  }
  // The shared control uses plain text. Escape values for the HTML report below.
  for (const row of data) {
    for (const [key, value] of Object.entries(row)) {
      if (typeof value === "string") row[key] = escape(value);
    }
  }
  form.onsubmit = (e) => {
    e.preventDefault();
    const from = form.elements.start.value,
      to = form.elements.end.value;
    if (
      from > to ||
      Date.parse(to) - Date.parse(from) >= 366 * 86400000 ||
      from < "1900-01-01"
    )
      return alert("Choose a valid date range of up to 366 days.");
    const query = new URLSearchParams(new FormData(form));
    if (start !== from || end !== to || !snapshot) {
      location.search = query;
      return;
    }

    for (const [k, {widget}] of inputs) {
      const values = widget.getValues().map(escape);
      if (values.length) filters[k] = values;
      else delete filters[k];
    }
    if (innerWidth <= 900) toggle(false);
    apply({});
  };
  function controls() {
    for (const [k, {widget, boxes}] of inputs) {
      const selected = new Set([filters[k]].flat());
      let changed = false;
      for (const box of boxes) {
        const choose = selected.has(escape(box.value));
        if (box.checked !== choose) {
          box.checked = choose;
          changed = true;
        }
      }
      if (changed) widget.updateTriggerText();
    }
    const active = new URLSearchParams(new FormData(form));
    active.set("start", start);
    active.set("end", end);
    history.replaceState(null, "", "?" + active);
    $("chips").innerHTML = Object.entries(filters)
      .map(([k, v]) =>
        click(
          () => {
            delete filters[k];
            apply({});
          },
          k + " · " + v + " ×",
          "",
        ),
      )
      .join("");
    if ($("search").value.trim()) {
      $("chips").innerHTML += click(
        () => {
          $("search").value = "";
          apply({});
        },
        "Clear search ×",
        "",
      );
    }
  }
  function matches(r) {
    const q = $("search").value.trim().toLowerCase();
    return (
      (!q || [r.Customer, r.Design, r.Contact, r.Remarks, ...fields.map(k => r[k])].some(value => value.toLowerCase().includes(escape(q)))) &&
      Object.entries(filters).every(([k, v]) =>
        k === "Period"
          ? r.Date >= v.slice(0, 10) && r.Date <= v.slice(-10)
          : k === "Max gap"
            ? r["MC gap"] > 0 && r["MC gap"] <= v
            : Array.isArray(v)
              ? v.includes(r[k])
              : r[k] === v,
      )
    );
  }
  function cards() {
    const days = (Date.parse(until) - Date.parse(start)) / 86400000 + 1;
    const prev = shift(start, -days);
    const before = data.filter(
      (r) => r.Date >= prev && r.Date < start && matches(r),
    );
    const turn = sum(rows, "Turnover"),
      n = rows.length;
    const delta = (v, p) =>
      p && !filters.Period && !filters.Date && !filters.Month
        ? (v >= p ? "+" : "") + pct(v - p, p) + " vs prior " + days + (days === 1 ? " day" : " days")
        : "No comparable period";
    const informed = rows.filter((r) => r["Manager informed"] === "Yes").length;
    const exact = valid(rows, "Turnover").length;
    const weighed = valid(rows, "Weight").length;
    const paired = valid(rows, "MC gap");
    const missed = rows.filter(r => r["Manager informed"] === "No").length;
    const coverage = count => count + " of " + visitsLabel(n);
    function entrySummary(key) {
      const entries = groups(rows.filter(r => r[key] !== "Unspecified"), key);
      if (!entries.length) return "No numeric entries";
      const [value, list] = entries[0];
      return drill({ [key]: value }, (entries.length > 1 ? "Most common · " : "") +
        value + (key === "Weight entry" && /^[0-9.]+ *- *[0-9.]+$/.test(value) ? " g" : "") +
        " · " + visitsLabel(list.length));
    }
    $("cards").innerHTML = [
      ["Walkouts", fmt(n), delta(n, before.length)],
      [
        "Potential turnover",
        turnover(rows),
        !exact ? entrySummary("Turnover entry")
          : exact < n || valid(before, "Turnover").length < before.length
            ? coverage(exact) : delta(turn, sum(before, "Turnover")),
      ],
      [
        "Gross weight",
        weighed ? weight(rows, true) + " kg" : "—",
        !weighed ? entrySummary("Weight entry")
          : weighed < n ? coverage(weighed) : avg(rows, "Weight") + " g per visit",
      ],
      [
        "Average ticket",
        exact ? money(turn / exact) : "—",
        exact ? "Based on " + visitsLabel(exact) : "No numeric turnover",
      ],
      [
        "Average MC gap",
        paired.length ? avg(paired, "MC gap") + " pp" : "—",
        paired.length ? avg(paired, "Final MC") + "% vs " + avg(paired, "Demanded MC") + "% · " + visitsLabel(paired.length)
          : "No paired MC values",
      ],
      [
        "Manager informed",
        pct(informed, n),
        missed ? drill({ "Manager informed": "No" }, missed + " not informed ↗")
          : informed < n ? (n - informed) + " unreported" : n ? "All informed" : "",
      ],
    ]
      .map(
        ([k, v, s]) => `<article>${k}<b>${v}</b><small>${s}</small></article>`,
      )
      .join("");
  }
  function trend() {
    const buckets = [];
    for (let d = start; d <= until; ) {
      const next =
        $("period").value === "Daily"
          ? shift(d, 1)
          : $("period").value === "Weekly"
            ? shift(d, 7)
            : shift(d, 32 - Number(d.slice(-2))).slice(0, 7) + "-01";
      const last = next > until ? until : shift(next, -1);
      buckets.push([
        d,
        last,
        rows.filter((r) => r.Date >= d && r.Date <= last).length,
      ]);
      d = next;
    }
    const max = Math.max(...buckets.map((b) => b[2]));
    $("trend").innerHTML = rows.length
      ? `<div class="plot" style="--bar-gap:${40 / buckets.length}%">` +
        buckets
          .map(([a, b, n]) => {
            const label =
              a + (a === b ? "" : " – " + b) + " · " + visitsLabel(n);
            return click(
              () => apply({ Period: a + " – " + b }),
              "",
              "",
              `style="height:${(100 * n) / max}%" title="${label}" aria-label="${label}" ${!n ? "disabled" : ""}`,
            );
          })
          .join("") +
        `</div><small class="row"><span>${start}</span><span>Peak · ${visitsLabel(max)}</span>${until}</small>`
      : empty;
  }
  function bar(key, v, n) {
    return click(
      () => apply({ [key]: v }),
      `${v}<span><i style="width:${pct(n, rows.length)}"></i></span><b>${fmt(n)} · ${pct(n, rows.length)}</b>`,
      "bar",
      n ? "" : "disabled",
    );
  }
  const metrics = ["Count", "Turnover", "Weight", "Share %"];
  $("pivot").innerHTML =
    select("group1", "Group by", fields, "Business head") +
    select("group2", "Then", ["None", ...fields], "Shop") +
    select("group3", "Then", ["None", ...fields], "None") +
    select("column", "Columns", fields, "Reason") +
    select("metric", "Values", metrics, "Count");
  $("product").innerHTML = options([
    "Collection",
    "Section",
    "Division",
    "Make",
    "Purity",
    "Design",
  ]);
  function matrix() {
    const used = new Set();
    for (const id of ["group1", "group2", "group3"]) {
      const select = $(id);
      if (used.has(select.value)) select.value = "None";
      for (const option of select.options) option.disabled = used.has(option.value);
      if (select.value !== "None") used.add(select.value);
    }
    const col = $("column").value,
      metric = $("metric").value;
    const keys = [
      ...new Set(
        [1, 2, 3].map((i) => $("group" + i).value).filter((k) => k !== "None"),
      ),
    ];
    const columns = groups(rows, col).map(([k]) => k);
    function line(list, label, obj) {
      const parts = new Map(groups(list, col));
      return (
        "<tr>" +
        cells([label, fmt(list.length), turnover(list), weight(list)]) +
        columns
          .map((c) => {
            const sub = parts.get(c);
            if (!sub) return "<td>—</td>";
            const value = [
              fmt(sub.length),
              turnover(sub),
              weight(sub),
              pct(sub.length, list.length),
            ][metrics.indexOf(metric)];
            return `<td style="background-color:rgba(26,141,217,${0.04 + (0.32 * sub.length) / list.length})">${drill({ ...obj, [col]: c }, value)}</td>`;
          })
          .join("") +
        cells([
          avg(list, "MC gap"),
          pct(
            list.filter((r) => r["Manager informed"] === "Yes").length,
            list.length,
          ),
        ]) +
        "</tr>"
      );
    }
    function level(list, i, obj) {
      const key = keys[i];
      return groups(list, key)
        .map(([v, sub]) => {
          const path = { ...obj, [key]: v },
            id = JSON.stringify(path),
            open = expanded.has(id);
          const toggle =
            i + 1 < keys.length
              ? click(
                  () => {
                    open ? expanded.delete(id) : expanded.add(id);
                    render();
                  },
                  open ? "▼" : "▶",
                  "link",
                  `aria-label="Expand ${v}" aria-expanded="${open}"`,
                )
              : "";
          return (
            line(
              sub,
              `<span style="padding-left:${16 * i}px">${toggle} ${drill(path, v)}</span>`,
              path,
            ) + (open && toggle ? level(sub, i + 1, path) : "")
          );
        })
        .join("");
    }
    $("matrix").innerHTML = rows.length
      ? table(
          [
            keys[0],
            "Visits",
            "Potential TO",
            "Wt (g)",
            ...columns,
            "Gap (pp)",
            "Mgr %",
          ],
          level(rows, 0, {}),
          line(rows, "Total", {}),
        )
      : empty;
  }
  let threshold = 1;
  function analysis() {
    $("reasons").innerHTML =
      groups(rows, "Reason")
        .map(([v, a]) => bar("Reason", v, a.length))
        .join("") || empty;
    const eligible = rows.filter(
      (r) => r["MC gap"] > 0 && r["MC gap"] <= threshold,
    );
    $("mc").innerHTML =
      '<div class="row">' +
      ["KJ MC", "Discount MC", "Final MC", "Demanded MC"]
        .map((k) => `<small>${k}<b>${valid(rows, k).length ? avg(rows, k) + "%" : "—"}</b></small>`)
        .join("") +
      "</div>" +
      [...bands, "Unavailable"]
        .map((v) =>
          bar("Gap band", v, rows.filter((r) => r["Gap band"] === v).length),
        )
        .join("") +
      '<div class="note row">' +
      select(
        "limit",
        "Positive gap up to (pp)",
        [0.5, 1, 1.5, 2, 3, 4, 5],
        threshold,
      ) +
      (eligible.length ? drill(
        { "Max gap": threshold },
        visitsLabel(eligible.length) + " · " + turnover(eligible) + " ↗",
      ) : "No qualifying visits") +
      "</div>";
    $("limit").onchange = (e) => {
      threshold = Number(e.target.value);
      if (filters["Max gap"]) apply({ "Max gap": threshold });
      else render();
    };
    const key = $("product").value;
    $("products").innerHTML = rows.length
      ? table(
          [key, "Visits", "Potential TO", "Wt (g)", "Share"],
          groups(rows, key)
            .map(
              ([v, a]) =>
                "<tr>" +
                cells([
                  drill({ [key]: v }, v),
                  a.length,
                  turnover(a),
                  weight(a),
                  pct(a.length, rows.length),
                ]) +
                "</tr>",
            )
            .join(""),
        )
      : empty;
  }
  function art(r) {
    return /^https:\/\/[^\s]+$/i.test(r.Photo)
      ? "<span>Photo link available</span><br>"
      : "<span>No photo</span><br>";
  }
  function detailValue(value) {
    return value == null || value === "Unspecified" ? "" : value;
  }
  function detailLine(...values) {
    return values.map(detailValue).filter(v => v !== "").join(" · ");
  }
  function detailLink(row, value) {
    return detailValue(value) === "" ? "" : click(() => show(row), value);
  }
  function show(r) {
    $("drawer").innerHTML =
      "<header><h2>" +
      detailValue(r.Customer) +
      '</h2><button id="dismiss">Close ×</button></header>' +
      (/^https:\/\/[^\s]+$/i.test(r.Photo)
        ? `<a href="${r.Photo}" target="_blank" rel="noopener noreferrer">Open design photo ↗</a>`
        : "") +
      Object.entries(r)
        .filter(([k]) => k !== "id")
        .map(
          ([k, v]) => `<div class="row">${k}<strong>${detailValue(v)}</strong></div>`,
        )
        .join("");
    $("dismiss").onclick = () => $("drawer").close();
    $("drawer").showModal();
  }
  function details() {
    const list = rows.slice(page * 20, page * 20 + 20);
    $("count").textContent = "Customer details · " + fmt(rows.length);
    $("view").textContent = gallery ? "List" : "Gallery";
    $("details").innerHTML = !rows.length
      ? empty
      : gallery
        ? '<div class="gallery">' +
          list
            .map((r) =>
              click(
                () => show(r),
                art(r) +
                  `<b>${detailLine(r.Section, r.Design)}</b><br>${detailLine(r.Shop, r.Turnover == null ? r["Turnover entry"] : money(r.Turnover))}<br>${detailLine(r["Weight entry"], r.Reason)}`,
                "",
              ),
            )
            .join("") +
          "</div>"
        : table(
            [
              "Customer ↗",
              "Date",
              "Shop",
              "Staff",
              "Collection",
              "Design ↗",
              "TO",
              "Wt (g)",
              "Final %",
              "Demand %",
              "Gap (pp)",
              "Reason",
              "Mgr",
            ],
            list
              .map(
                (r) =>
                  "<tr>" +
                  cells([
                    detailLink(r, r.Customer),
                    r.Date,
                    r.Shop,
                    r["Sales staff"],
                    r.Collection,
                    detailLink(r, r.Design),
                    r.Turnover == null
                      ? r["Turnover entry"]
                      : money(r.Turnover),
                    r["Weight entry"],
                    r["Final MC"],
                    r["Demanded MC"],
                    r["MC gap"],
                    r.Reason,
                    r["Manager informed"],
                  ].map(detailValue)) +
                  "</tr>",
              )
              .join(""),
          );
    $("pages").innerHTML = rows.length
      ? click(
          () => {
            page--;
            render();
          },
          "Previous",
          "",
          page ? "" : "disabled",
        ) +
        ` Page ${page + 1} of ${Math.ceil(rows.length / 20)} ` +
        click(
          () => {
            page++;
            render();
          },
          "Next",
          "",
          (page + 1) * 20 >= rows.length ? "disabled" : "",
        )
      : "";
    $("details").scrollTop = 0;
  }
  function render() {
    actions = [];
    rows = data.filter((r) => r.Date >= start && r.Date <= until && matches(r));
    controls();
    cards();
    trend();
    matrix();
    analysis();
    details();
    $("export").disabled = !rows.length;
  }
  $("pivot").onchange = () => {
    expanded.clear();
    render();
  };
  $("period").onchange = $("product").onchange = render;
  $("search").oninput = () => apply({});
  $("view").onclick = () => {
    gallery = !gallery;
    render();
  };
  form.onreset = (e) => {
    e.preventDefault();
    location.href = location.pathname;
  };
  let zoom = 100;
  function setZoom(value) {
    zoom = Math.min(150, Math.max(50, value));
    $("wo").style.zoom = zoom / 100;
    $("zoom-level").textContent = zoom + "%";
    $("wo-in").disabled = zoom === 150;
    $("wo-out").disabled = zoom === 50;
  }
  $("wo-in").onclick = () => setZoom(zoom + 10);
  $("wo-out").onclick = () => setZoom(zoom - 10);
  $("zoom-level").onclick = () => setZoom(100);
  $("export").onclick = async () => {
    try {
      const res = await fetch("/customer-walkout/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start,
          end,
          snapshot,
          ids: rows.map((r) => r.id),
        }),
      });
      if (res.status === 409)
        return alert("The source changed. Refresh before exporting.");
      if (!res.ok || res.redirected) throw Error();
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await res.blob());
      a.download = "customer-walkouts.xlsx";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    } catch {
      alert("Export failed. Refresh the report and try again.");
    }
  };
  if (snapshot) render();
})();
