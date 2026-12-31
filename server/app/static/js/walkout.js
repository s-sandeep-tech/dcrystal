(() => {
  const $ = (id) => document.getElementById(id);
  const form = $("sales-filters");
  const report = $("wo-report");
  const modal = $("drawer");
  const params = new URLSearchParams(location.search);
  const options = JSON.parse($("wo-options").textContent);
  const widgets = new Map();
  const expanded = new Set();
  let pending,
    timer,
    zoom = 100;
  params.set("start", form.elements.start.value);
  params.set("end", form.elements.end.value);
  params.delete("expanded");
  $("search").value = params.get("search") || "";

  for (const field of $("wo-fields").querySelectorAll("[data-key]")) {
    const label = field.dataset.key;
    widgets.set(
      label,
      new CustomMultiSelect({
        containerId: field.id,
        label,
        defaultText: "All",
        options: options[label],
      }),
    );
  }
  function syncWidgets() {
    for (const widget of widgets.values()) {
      const selected = new Set(params.getAll(widget.containerId));
      for (const box of widget.container.querySelectorAll(
        'input[type="checkbox"]',
      ))
        box.checked = selected.has(box.value);
      widget.updateTriggerText();
    }
  }
  function toggle(open) {
    const button = $("sales-filter-toggle");
    button.title = open ? "Hide filters" : "Show filters";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-expanded", String(open));
    $("sales-sidebar").inert = !open;
    $("sales-sidebar").classList.toggle("is-collapsed", !open);
  }
  toggle(innerWidth > 900);
  $("sales-filter-close").onclick = () => toggle(false);
  $("sales-filter-toggle").onclick = () => toggle($("sales-sidebar").inert);
  form.onreset = (e) => {
    e.preventDefault();
    location.href = location.pathname;
  };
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
    for (const widget of widgets.values()) {
      params.delete(widget.containerId);
      for (const selected of widget.getValues())
        params.append(widget.containerId, selected);
    }
    if (
      from !== params.get("start") ||
      to !== params.get("end") ||
      !$("wo-result").dataset.snapshot
    ) {
      const query = new URLSearchParams({ start: from, end: to });
      for (const [k, v] of params)
        if (k.startsWith("wo-field-")) query.append(k, v);
      location.search = query;
      return;
    }
    if (innerWidth <= 900) toggle(false);
    refresh();
  };

  function updateStatus() {
    const { count, time, today } = $("wo-result").dataset;
    $("export").disabled = !Number(count);
    $("wo-time").textContent = time;
    const clock = $("sync-time-info").querySelector(
      ".material-symbols-outlined",
    );
    for (const cls of ["text-red-600", "dark:text-red-500"])
      clock.classList.toggle(cls, today !== "1");
    const query = new URLSearchParams();
    for (const [k, v] of params)
      if (k.startsWith("wo-field-") || k === "start" || k === "end")
        query.append(k, v);
    history.replaceState(null, "", "?" + query);
  }

  async function refresh(resetPage = true, debounce = false) {
    if (resetPage) params.delete("page");
    clearTimeout(timer);
    pending?.abort();
    $("export").disabled = true;
    report.setAttribute("aria-busy", "true");
    if (debounce) {
      timer = setTimeout(() => refresh(), 220);
      return;
    }
    const controller = new AbortController();
    pending = controller;
    const body = new URLSearchParams(params);
    for (const path of expanded) body.append("expanded", path);
    try {
      const response = await fetch("/customer-walkout/view", {
        method: "POST",
        body,
        signal: controller.signal,
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      if (response.redirected) return location.reload();
      const fragment = document.createElement("template");
      fragment.innerHTML = await response.text();
      if (controller.signal.aborted) return;
      if (!fragment.content.querySelector("#wo-result")) throw Error();
      const offsets = ["matrix", "products"].map((id) => [
        $(id)?.scrollTop,
        $(id)?.scrollLeft,
      ]);
      if (modal.open) modal.close();
      report.replaceChildren(fragment.content);
      ["matrix", "products"].forEach((id, i) =>
        $(id)?.scrollTo(offsets[i][1] || 0, offsets[i][0] || 0),
      );
      $("wo-message").hidden = true;
      updateStatus();
    } catch (err) {
      if (controller.signal.aborted) return;
      $("wo-message").textContent =
        "Refresh failed. Showing previous results. Reload to retry.";
      $("wo-message").hidden = false;
    } finally {
      if (pending === controller) report.removeAttribute("aria-busy");
    }
  }
  report.onchange = (e) => {
    const select = e.target;
    if (!select.matches("select")) return;
    params.set(select.id, select.value);
    if (select.closest("#pivot")) {
      expanded.clear();
      const used = new Set();
      for (const id of ["group1", "group2", "group3"]) {
        const key = $(id).value;
        params.set(id, used.has(key) ? "None" : key);
        used.add(key);
      }
    }
    if (select.id === "limit" && params.has("Max gap"))
      params.set("Max gap", select.value);
    refresh(false);
  };
  $("search").oninput = (e) => {
    if (e.target.value) params.set("search", e.target.value);
    else params.delete("search");
    refresh(true, true);
  };
  report.onclick = (e) => {
    const button = e.target.closest("button");
    if (!button) return;
    const { visit, page, filter, clear, expand } = button.dataset;
    if (visit) {
      modal.replaceChildren($("visit-" + visit).content.cloneNode(true));
      $("dismiss").onclick = () => modal.close();
      return modal.showModal();
    }
    if (page) params.set("page", page);
    else if (button.id === "view")
      params.set("gallery", params.get("gallery") === "1" ? "0" : "1");
    else if (expand)
      expanded.has(expand) ? expanded.delete(expand) : expanded.add(expand);
    else if (clear || filter) {
      if (clear) {
        params.delete(widgets.get(clear)?.containerId || clear);
        if (clear === "search") $("search").value = "";
      } else {
        for (const [key, value] of Object.entries(JSON.parse(filter)))
          params.set(widgets.get(key)?.containerId || key, value);
      }
      syncWidgets();
      return refresh();
    } else return;
    refresh(false);
  };
  modal.onclick = (e) => {
    if (e.target !== modal) return;
    const rect = modal.getBoundingClientRect();
    if (
      e.clientX < rect.left ||
      e.clientX > rect.right ||
      e.clientY < rect.top ||
      e.clientY > rect.bottom
    )
      modal.close();
  };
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
          start: params.get("start"),
          end: params.get("end"),
          snapshot: $("wo-result").dataset.snapshot,
          filters: params.toString(),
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
  syncWidgets();
  updateStatus();
})();
